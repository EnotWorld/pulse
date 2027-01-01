"""Сбор статистики Яндекс Директа (кампании, объявления, дневные отчёты)."""
from __future__ import annotations

import asyncio
import csv
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from config import DIRECT_API_BASE, STATS_DAYS, TOKEN
from db import add_event, kv_get, kv_set, record_run, tx
from notifier import notify

MSK = ZoneInfo("Europe/Moscow")


class DirectError(RuntimeError):
    pass


def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {TOKEN}",
        "Accept-Language": "ru",
        "Content-Type": "application/json",
    }


def _today() -> str:
    return datetime.now(MSK).date().isoformat()


def _num(value: str | None) -> float | None:
    if value is None:
        return None
    value = value.strip().replace(",", ".")
    if value in ("", "--", "-"):
        return None
    try:
        return float(value)
    except ValueError:
        return None


async def _service_get(client: httpx.AsyncClient, service: str, payload: dict) -> dict:
    resp = await client.post(f"{DIRECT_API_BASE}/{service}", headers=_headers(), json=payload)
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise DirectError(f"{service}: HTTP {resp.status_code}, не JSON") from exc
    if resp.status_code != 200 or "error" in data:
        err = data.get("error") or {}
        raise DirectError(
            f"{service}: {err.get('error_string') or resp.status_code} "
            f"({err.get('error_code', '')}) {err.get('error_detail', '')}".strip()
        )
    return data.get("result", {})


async def _fetch_report(
    client: httpx.AsyncClient,
    name: str,
    fields: list[str],
    date_from: str,
    date_to: str,
    report_type: str = "CUSTOM_REPORT",
) -> list[dict]:
    body = {
        "params": {
            "SelectionCriteria": {"DateFrom": date_from, "DateTo": date_to},
            "FieldNames": fields,
            "ReportName": f"pulse_{name}_{uuid.uuid4().hex[:10]}",
            "ReportType": report_type,
            "DateRangeType": "CUSTOM_DATE",
            "Format": "TSV",
            "IncludeVAT": "YES",
            "IncludeDiscount": "NO",
        }
    }
    for _ in range(30):
        resp = await client.post(
            f"{DIRECT_API_BASE}/reports", headers=_headers(), json=body, timeout=90.0
        )
        if resp.status_code == 200:
            return _parse_tsv(resp.text, fields[0])
        if resp.status_code in (201, 202):
            await asyncio.sleep(3)
            continue
        try:
            err = resp.json().get("error", {})
        except Exception:  # noqa: BLE001
            err = {}
        raise DirectError(
            f"reports {name}: HTTP {resp.status_code} {err.get('error_string', '')} "
            f"{err.get('error_detail', '')}".strip()
        )
    raise DirectError(f"reports {name}: отчёт не был готов за 90 секунд")


def _parse_tsv(text: str, first_field: str) -> list[dict]:
    lines = text.splitlines()
    header_idx = None
    for idx, line in enumerate(lines):
        cells = line.split("\t")
        if cells and cells[0].strip() == first_field:
            header_idx = idx
            break
    if header_idx is None:
        return []
    reader = csv.reader(lines[header_idx:], delimiter="\t")
    header = [h.strip() for h in next(reader)]
    rows: list[dict] = []
    for row in reader:
        if not row or len(row) != len(header):
            continue
        if row[0].startswith("Total rows"):
            break
        rows.append({k: v.strip() for k, v in zip(header, row)})
    return rows


def _stat_fields() -> list[str]:
    return ["Impressions", "Clicks", "Ctr", "Cost", "AvgCpc", "Conversions", "CostPerConversion"]


def _stat_tuple(row: dict) -> tuple:
    return (
        _num(row.get("Impressions")) or 0.0,
        _num(row.get("Clicks")) or 0.0,
        _num(row.get("Ctr")) or 0.0,
        _num(row.get("Cost")) or 0.0,
        _num(row.get("AvgCpc")),
        _num(row.get("Conversions")) or 0.0,
        _num(row.get("CostPerConversion")),
    )


async def _fetch_all(client: httpx.AsyncClient, today: str) -> dict:
    date_from = (datetime.fromisoformat(today) - timedelta(days=STATS_DAYS - 1)).date().isoformat()
    date_to = today

    camps_res = await _service_get(
        client,
        "campaigns",
        {
            "method": "get",
            "params": {
                "SelectionCriteria": {},
                "FieldNames": [
                    "Id", "Name", "State", "Status", "StatusPayment",
                    "StatusClarification", "Type", "StartDate",
                ],
                "Page": {"Limit": 200},
            },
        },
    )
    campaigns = camps_res.get("Campaigns", [])
    campaign_ids = [int(c["Id"]) for c in campaigns]

    ads: list[dict] = []
    if campaign_ids:
        result = await _service_get(
            client,
            "ads",
            {
                "method": "get",
                "params": {
                    "SelectionCriteria": {"CampaignIds": campaign_ids},
                    "FieldNames": [
                        "Id", "CampaignId", "AdGroupId", "State", "Status",
                        "StatusClarification", "Type",
                    ],
                    "TextAdFieldNames": ["Title", "Text", "Href"],
                    "Page": {"Limit": 500},
                },
            },
        )
        ads = result.get("Ads", [])

    camp_rows = await _fetch_report(
        client,
        "camp",
        ["CampaignId", "Date"] + _stat_fields(),
        date_from,
        date_to,
    )
    ad_rows = await _fetch_report(
        client,
        "ad",
        ["CampaignId", "AdGroupId", "AdId", "Date"] + _stat_fields(),
        date_from,
        date_to,
    )
    return {
        "campaigns": campaigns,
        "ads": ads,
        "camp_rows": camp_rows,
        "ad_rows": ad_rows,
    }


def _store(data: dict, now: int) -> list[str]:
    campaigns = data["campaigns"]
    ads = data["ads"]
    camp_rows = data["camp_rows"]
    ad_rows = data["ad_rows"]
    notifications: list[str] = []

    with tx() as conn:
        prev = kv_get("direct_state:v1", None)

        conn.execute("DELETE FROM direct_campaigns")
        conn.executemany(
            "INSERT INTO direct_campaigns(id, name, state, status, status_payment, "
            "clarification, type, start_date, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    int(c.get("Id") or 0),
                    c.get("Name"),
                    c.get("State"),
                    c.get("Status"),
                    c.get("StatusPayment"),
                    c.get("StatusClarification"),
                    c.get("Type"),
                    c.get("StartDate"),
                    now,
                )
                for c in campaigns
            ],
        )

        conn.execute("DELETE FROM direct_ads")
        ad_params = []
        for a in ads:
            text_ad = a.get("TextAd") or {}
            ad_params.append(
                (
                    int(a.get("Id") or 0),
                    int(a.get("CampaignId") or 0),
                    int(a.get("AdGroupId") or 0) if a.get("AdGroupId") else None,
                    text_ad.get("Title"),
                    text_ad.get("Text"),
                    text_ad.get("Href"),
                    a.get("State"),
                    a.get("Status"),
                    a.get("StatusClarification"),
                    a.get("Type"),
                    now,
                )
            )
        conn.executemany(
            "INSERT INTO direct_ads(id, campaign_id, ad_group_id, title, text, href, "
            "state, status, clarification, type, updated_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ad_params,
        )

        conn.execute("DELETE FROM direct_campaign_daily")
        for row in camp_rows:
            conn.execute(
                "INSERT OR REPLACE INTO direct_campaign_daily(campaign_id, date, impressions, "
                "clicks, ctr, cost, avg_cpc, conversions, cpa) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(row["CampaignId"]), row["Date"], *_stat_tuple(row)),
            )

        conn.execute("DELETE FROM direct_ad_daily")
        for row in ad_rows:
            conn.execute(
                "INSERT OR REPLACE INTO direct_ad_daily(ad_id, campaign_id, date, impressions, "
                "clicks, ctr, cost, avg_cpc, conversions, cpa) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (int(row["AdId"]), int(row["CampaignId"]), row["Date"], *_stat_tuple(row)),
            )

        # События: первые данные, смены статусов, отклонения, «ON без объявлений».
        camp_state = {
            str(c.get("Id")): {
                "state": c.get("State"),
                "status": c.get("Status"),
                "clarification": c.get("StatusClarification"),
                "name": c.get("Name"),
            }
            for c in campaigns
        }
        ad_state = {
            str(a.get("Id")): {
                "state": a.get("State"),
                "status": a.get("Status"),
                "clarification": a.get("StatusClarification"),
                "title": (a.get("TextAd") or {}).get("Title"),
                "campaign_id": str(a.get("CampaignId")),
            }
            for a in ads
        }

        if prev is None:
            active = [c for c in campaigns if c.get("State") == "ON"]
            names = ", ".join(f"«{c.get('Name')}»" for c in active) or "нет"
            add_event(
                conn, now, "info", "direct",
                f"Директ: кампаний — {len(campaigns)}, включено — {len(active)}",
                f"Активные: {names}. Объявлений в кабинете: {len(ads)}.",
                dedup="direct:init", dedup_ttl=7 * 86400,
            )
        else:
            camp_names = {str(c.get("Id")): c.get("Name") for c in campaigns}
            old_camps = prev.get("campaigns", {})
            for cid, cur in camp_state.items():
                old = old_camps.get(cid)
                if not old:
                    continue
                if old.get("state") != cur.get("state") or old.get("status") != cur.get("status"):
                    changed_to_rejected = cur.get("status") == "REJECTED"
                    sev = "crit" if changed_to_rejected else "info"
                    detail = cur.get("clarification") or ""
                    add_event(
                        conn, now, sev, "direct",
                        f"Кампания «{cur.get('name')}»: {old.get('status')}/{old.get('state')} → "
                        f"{cur.get('status')}/{cur.get('state')}",
                        detail,
                    )
                    if cur.get("status") == "ACCEPTED" and old.get("status") != "ACCEPTED":
                        notifications.append(
                            f"✅ Кампания прошла модерацию\n«{cur.get('name')}»\n"
                            f"Статус: {cur.get('status')} · {cur.get('state')}"
                        )
                    elif changed_to_rejected:
                        notifications.append(
                            f"❌ Кампания отклонена модерацией\n«{cur.get('name')}»"
                            + (f"\nПричина: {detail}" if detail else "")
                        )

            old_ads = prev.get("ads", {})
            for aid, cur in ad_state.items():
                old = old_ads.get(aid)
                status = cur.get("status")
                title = cur.get("title") or f"ID {aid}"
                camp_name = camp_names.get(cur.get("campaign_id"), "")
                if old is None:
                    # Объявление появилось между опросами (например, создано и сразу принято).
                    if status == "REJECTED":
                        clarification = cur.get("clarification") or ""
                        add_event(
                            conn, now, "crit", "direct",
                            f"Объявление отклонено: «{title}»",
                            f"Кампания: {camp_name}",
                            dedup=f"direct:ad-rejected:{aid}", dedup_ttl=7 * 86400,
                        )
                        notifications.append(
                            f"❌ Объявление отклонено модерацией\n«{title}»"
                            + (f"\nКампания: {camp_name}" if camp_name else "")
                            + (f"\nПричина: {clarification}" if clarification else "")
                        )
                    elif status == "ACCEPTED":
                        add_event(
                            conn, now, "ok", "direct",
                            f"Объявление принято: «{title}»",
                            f"Кампания: {camp_name}",
                        )
                        notifications.append(
                            f"✅ Объявление прошло модерацию\n«{title}»"
                            + (f"\nКампания: {camp_name}" if camp_name else "")
                        )
                    continue
                if old.get("status") == status:
                    continue
                if status == "REJECTED":
                    clarification = cur.get("clarification") or ""
                    add_event(
                        conn, now, "crit", "direct",
                        f"Объявление отклонено: «{title}»",
                        f"Кампания ID {cur.get('campaign_id')}",
                        dedup=f"direct:ad-rejected:{aid}", dedup_ttl=7 * 86400,
                    )
                    notifications.append(
                        f"❌ Объявление отклонено модерацией\n«{title}»"
                        + (f"\nКампания: {camp_name}" if camp_name else "")
                        + (f"\nПричина: {clarification}" if clarification else "")
                    )
                elif status == "ACCEPTED":
                    add_event(
                        conn, now, "ok", "direct",
                        f"Объявление принято: «{title}»",
                        f"Кампания ID {cur.get('campaign_id')}",
                    )
                    notifications.append(
                        f"✅ Объявление прошло модерацию\n«{title}»"
                        + (f"\nКампания: {camp_name}" if camp_name else "")
                    )

        # Активные/показывающиеся объявления: из API (State == ON) плюс объявления,
        # которые есть в отчёте (идут показы за последние 2 дня), но отсутствуют в Ads.get.
        api_ad_ids = {str(a.get("Id")) for a in ads}
        recent_cutoff = (datetime.now(MSK).date() - timedelta(days=1)).isoformat()
        serving_report_ids = {
            str(r.get("AdId"))
            for r in ad_rows
            if str(r.get("AdId")) not in api_ad_ids
            and r.get("Date", "") >= recent_cutoff
            and (_num(r.get("Impressions")) or 0) > 0
        }
        serving_report_campaigns = {
            str(r["CampaignId"])
            for r in ad_rows
            if str(r.get("AdId")) in serving_report_ids
        }
        active_ad_campaigns = {
            str(a.get("CampaignId")) for a in ads if a.get("State") == "ON"
        } | serving_report_campaigns
        for c in campaigns:
            cid = str(c.get("Id"))
            dedup = f"direct:no-ads:{cid}"
            if c.get("State") == "ON" and cid not in active_ad_campaigns:
                add_event(
                    conn, now, "warn", "direct",
                    f"Кампания «{c.get('Name')}» включена, но активных объявлений нет",
                    "Объявления в архиве — показы не идут. Проверьте кампанию в Директе.",
                    dedup=dedup, dedup_ttl=12 * 3600,
                )
            else:
                # Условие больше не выполняется — убираем устаревшее предупреждение.
                conn.execute("DELETE FROM events WHERE dedup = ?", (dedup,))

        if prev is not None:
            prev_report = set(prev.get("report_serving", []))
            camp_by_id = {str(c.get("Id")): c.get("Name") for c in campaigns}
            for aid in sorted(serving_report_ids - prev_report):
                campaign_id = next(
                    (str(r["CampaignId"]) for r in ad_rows if str(r.get("AdId")) == aid), ""
                )
                camp_name = camp_by_id.get(campaign_id, f"ID {campaign_id}")
                add_event(
                    conn, now, "ok", "direct",
                    f"Объявление из отчёта начало показываться (ID {aid})",
                    f"Кампания: {camp_name}. Похоже, нейрообъявление прошло модерацию.",
                )
                notifications.append(
                    f"🆕 Объявление из отчёта начало показываться (ID {aid})\n"
                    f"Кампания: «{camp_name}»\n"
                    "Похоже, нейрообъявление прошло модерацию и запущено."
                )

        kv_set(
            conn,
            "direct_state:v1",
            {
                "campaigns": camp_state,
                "ads": ad_state,
                "report_serving": sorted(serving_report_ids),
            },
        )
    return notifications


async def collect_direct() -> None:
    started = time.perf_counter()
    now = int(time.time())
    ok = True
    error: str | None = None
    try:
        if not TOKEN:
            raise DirectError("Не задан YD_OAUTH_TOKEN")
        timeout = httpx.Timeout(30.0, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            data = await _fetch_all(client, _today())
        notifications = _store(data, now)
        for message in notifications:
            await notify(message)
    except Exception as exc:  # noqa: BLE001
        ok = False
        error = str(exc)[:400]
        inserted = False
        with tx() as conn:
            inserted = add_event(
                conn, now, "warn", "direct",
                "Директ: не удалось обновить статистику",
                error,
                dedup="direct:collect-error", dedup_ttl=3600,
            )
        if inserted:
            await notify(f"⚠️ Директ: не удалось обновить статистику\n{error}")
    finally:
        record_run("direct", now, ok, int((time.perf_counter() - started) * 1000), error)
