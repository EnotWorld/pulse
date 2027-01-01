"""Сбор статистики Яндекс Метрики по источникам и каналам."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from config import CHANNEL_LABELS, GOALS, METRIKA_API_BASE, METRIKA_COUNTER_ID, STATS_DAYS, TOKEN
from db import add_event, record_run, tx
from notifier import notify

MSK = ZoneInfo("Europe/Moscow")

UNNAMED_SOURCES = {"", "(not set)", "undefined", "не определено", "none"}


class MetrikaError(RuntimeError):
    pass


def _metric_names() -> list[str]:
    return [
        "ym:s:visits",
        "ym:s:users",
        "ym:s:bounceRate",
        "ym:s:pageDepth",
        *[f"ym:s:goal{g['id']}reaches" for g in GOALS],
    ]


def _parse_rows(
    raw: list[dict],
    kind: str,
) -> list[tuple]:
    result: list[tuple] = []
    for row in raw:
        dims = row.get("dimensions", [])
        metrics = row.get("metrics", [])
        if len(dims) < 2 or len(metrics) < 4 + len(GOALS):
            continue
        first, second = dims[0], dims[1]
        date = str(second.get("id") or second.get("name") or "")
        if kind == "utm_source":
            name = str(first.get("name") or "").strip()
            dim = "none" if name.lower() in UNNAMED_SOURCES else name
            label = "Без UTM" if dim == "none" else name
        else:
            dim = str(first.get("id") or first.get("name") or "undefined")
            label = CHANNEL_LABELS.get(dim, str(first.get("name") or dim))
        goals = {g["key"]: float(metrics[4 + i] or 0) for i, g in enumerate(GOALS)}
        result.append(
            (
                kind,
                dim,
                label,
                date,
                float(metrics[0] or 0),
                float(metrics[1] or 0),
                float(metrics[2] or 0),
                float(metrics[3] or 0),
                json.dumps(goals, ensure_ascii=False),
            )
        )
    return result


async def _fetch(client: httpx.AsyncClient, dimensions: str, date1: str, date2: str) -> list[dict]:
    params = {
        "ids": METRIKA_COUNTER_ID,
        "metrics": ",".join(_metric_names()),
        "dimensions": dimensions,
        "date1": date1,
        "date2": date2,
        "limit": 1000,
    }
    resp = await client.get(
        f"{METRIKA_API_BASE}/stat/v1/data",
        params=params,
        headers={"Authorization": f"OAuth {TOKEN}"},
        timeout=60.0,
    )
    if resp.status_code != 200:
        try:
            detail = resp.json().get("message") or resp.text[:200]
        except Exception:  # noqa: BLE001
            detail = resp.text[:200]
        raise MetrikaError(f"Метрика: HTTP {resp.status_code} — {detail}")
    return resp.json().get("data", [])


async def collect_metrika() -> None:
    started = time.perf_counter()
    now = int(time.time())
    ok = True
    error: str | None = None
    try:
        if not TOKEN:
            raise MetrikaError("Не задан YD_OAUTH_TOKEN")
        if not METRIKA_COUNTER_ID:
            raise MetrikaError("Не задан METRIKA_COUNTER_ID")
        today = datetime.now(MSK).date()
        date1 = (today - timedelta(days=STATS_DAYS - 1)).isoformat()
        date2 = today.isoformat()

        timeout = httpx.Timeout(30.0, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            utm_raw, channel_raw = await _fetch(client, "ym:s:lastsignUTMSource,ym:s:date", date1, date2), await _fetch(
                client, "ym:s:lastsignTrafficSource,ym:s:date", date1, date2
            )

        utm_rows = _parse_rows(utm_raw, "utm_source")
        channel_rows = _parse_rows(channel_raw, "channel")

        with tx() as conn:
            conn.execute("DELETE FROM metrika_daily")
            conn.executemany(
                "INSERT OR REPLACE INTO metrika_daily(kind, dim, label, date, visits, users, "
                "bounce_rate, page_depth, goals) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                utm_rows + channel_rows,
            )
            total_visits = sum(r[4] for r in utm_rows)
            total_submits = sum(json.loads(r[8]).get("form_submit", 0) for r in utm_rows)
            add_event(
                conn, now, "info", "metrika",
                f"Метрика за {STATS_DAYS} дн.: {int(total_visits)} визитов, {int(total_submits)} заявок",
                "Источники: "
                + (", ".join(sorted({r[2] for r in utm_rows})) or "нет данных UTM"),
                dedup="metrika:initial", dedup_ttl=7 * 86400,
            )
    except Exception as exc:  # noqa: BLE001
        ok = False
        error = str(exc)[:400]
        inserted = False
        with tx() as conn:
            inserted = add_event(
                conn, now, "warn", "metrika",
                "Метрика: не удалось обновить статистику",
                error,
                dedup="metrika:collect-error", dedup_ttl=3600,
            )
        if inserted:
            await notify(f"⚠️ Метрика: не удалось обновить статистику\n{error}")
    finally:
        record_run("metrika", now, ok, int((time.perf_counter() - started) * 1000), error)
