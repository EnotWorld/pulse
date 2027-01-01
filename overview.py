"""Сборка JSON для дашборда."""
from __future__ import annotations

import json
import math
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config import (
    BASE_DIR,
    DIRECT_INTERVAL,
    DOMAIN,
    DOMAIN_INTERVAL,
    FUNNEL_KEYS,
    GOALS,
    METRIKA_COUNTER_ID,
    METRIKA_INTERVAL,
    RETENTION_DAYS,
    get_hosts,
)
from db import ro

MSK = ZoneInfo("Europe/Moscow")


def _load_ad_overrides() -> dict:
    """Ручные подписи для объявлений, которых нет в Ads.get (например, нейрообъявления)."""
    path = BASE_DIR / "ad_overrides.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _today():
    return datetime.now(MSK).date()


def _empty_stats() -> dict:
    return {
        "impressions": 0.0,
        "clicks": 0.0,
        "ctr": None,
        "cost": 0.0,
        "avg_cpc": None,
        "conversions": 0.0,
        "cpa": None,
    }


def _finalize_stats(impressions: float, clicks: float, cost: float, conversions: float) -> dict:
    return {
        "impressions": round(impressions, 1),
        "clicks": round(clicks, 1),
        "ctr": round(clicks / impressions * 100, 2) if impressions else None,
        "cost": round(cost, 2),
        "avg_cpc": round(cost / clicks, 2) if clicks else None,
        "conversions": round(conversions, 1),
        "cpa": round(cost / conversions, 2) if conversions and cost > 0 else None,
    }


# --------------------------------------------------------------------------- domains


def _domains_overview(now: int) -> list[dict]:
    result: list[dict] = []
    cutoff_24 = now - 86400
    cutoff_7 = now - 7 * 86400

    with ro() as conn:
        for h in get_hosts():
            host = h["host"]
            latest = conn.execute(
                "SELECT * FROM domain_checks WHERE host = ? ORDER BY ts DESC LIMIT 1",
                (host,),
            ).fetchone()
            rows_24 = conn.execute(
                "SELECT ts, ok, latency_ms FROM domain_checks WHERE host = ? AND ts >= ? "
                "ORDER BY ts ASC",
                (host, cutoff_24),
            ).fetchall()
            row_7 = conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(ok), 0) AS ok_count "
                "FROM domain_checks WHERE host = ? AND ts >= ?",
                (host, cutoff_7),
            ).fetchone()

            # Спарклайн: до 60 точек; первые проверки видны сразу поштучно,
            # длинная история укрупняется в равные корзины.
            if len(rows_24) <= 60:
                spark = [
                    {"t": r["ts"], "ok": r["ok"], "ms": r["latency_ms"]}
                    for r in rows_24
                ]
            else:
                span = rows_24[-1]["ts"] - rows_24[0]["ts"] + 1
                bucket_sec = max(60, math.ceil(span / 60 / 60) * 60)  # ≤ 60 корзин, кратно минуте
                buckets: dict[int, dict] = {}
                for r in rows_24:
                    key = int(r["ts"] // bucket_sec) * bucket_sec
                    b = buckets.setdefault(key, {"t": key, "ok": 1, "ms_sum": 0, "ms_n": 0})
                    if not r["ok"]:
                        b["ok"] = 0
                    if r["latency_ms"] is not None:
                        b["ms_sum"] += r["latency_ms"]
                        b["ms_n"] += 1
                spark = [
                    {
                        "t": b["t"],
                        "ok": b["ok"],
                        "ms": int(b["ms_sum"] / b["ms_n"]) if b["ms_n"] else None,
                    }
                    for b in sorted(buckets.values(), key=lambda x: x["t"])
                ]

            uptime_24 = (
                round(sum(1 for r in rows_24 if r["ok"]) / len(rows_24) * 100, 1)
                if rows_24
                else None
            )
            uptime_7 = (
                round(row_7["ok_count"] / row_7["total"] * 100, 1)
                if row_7["total"]
                else None
            )

            tls_days = latest["tls_days"] if latest else None
            if tls_days is None:
                # Не теряем последний известный срок сертификата из-за разового сбоя TLS-проверки.
                tls_row = conn.execute(
                    "SELECT tls_days FROM domain_checks WHERE host = ? AND tls_days IS NOT NULL "
                    "ORDER BY ts DESC LIMIT 1",
                    (host,),
                ).fetchone()
                tls_days = tls_row["tls_days"] if tls_row else None

            item = {
                "host": host,
                "label": h["label"],
                "group": h["group"],
                "ok": bool(latest["ok"]) if latest else None,
                "status": latest["status"] if latest else None,
                "latency_ms": latest["latency_ms"] if latest else None,
                "tls_days": tls_days,
                "checked_at": latest["ts"] if latest else None,
                "error": latest["error"] if latest else None,
                "final_url": latest["final_url"] if latest else None,
                "uptime_24h": uptime_24,
                "uptime_7d": uptime_7,
                "spark": spark,
            }
            result.append(item)
    return result


# --------------------------------------------------------------------------- direct


def _sum_direct_rows(rows) -> dict:
    impressions = sum(r["impressions"] or 0 for r in rows)
    clicks = sum(r["clicks"] or 0 for r in rows)
    cost = sum(r["cost"] or 0 for r in rows)
    conversions = sum(r["conversions"] or 0 for r in rows)
    return _finalize_stats(impressions, clicks, cost, conversions)


def _direct_overview(days: int, now: int) -> dict:
    today = _today()
    cur_start = today - timedelta(days=days - 1)
    prev_end = cur_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    cur_from, cur_to = cur_start.isoformat(), today.isoformat()
    prev_from, prev_to = prev_start.isoformat(), prev_end.isoformat()

    with ro() as conn:
        camp_daily = conn.execute(
            "SELECT * FROM direct_campaign_daily WHERE date BETWEEN ? AND ?",
            (cur_from, cur_to),
        ).fetchall()
        prev_daily = conn.execute(
            "SELECT * FROM direct_campaign_daily WHERE date BETWEEN ? AND ?",
            (prev_from, prev_to),
        ).fetchall()
        campaigns = conn.execute("SELECT * FROM direct_campaigns ORDER BY id").fetchall()
        ads = conn.execute("SELECT * FROM direct_ads ORDER BY id").fetchall()
        ad_daily = conn.execute(
            "SELECT * FROM direct_ad_daily WHERE date BETWEEN ? AND ?",
            (cur_from, cur_to),
        ).fetchall()

    totals = _sum_direct_rows(camp_daily)
    prev_totals = _sum_direct_rows(prev_daily)

    daily_map: dict[str, dict] = {}
    for i in range(days):
        d = (cur_start + timedelta(days=i)).isoformat()
        daily_map[d] = {"date": d, "impressions": 0.0, "clicks": 0.0, "cost": 0.0, "conversions": 0.0}
    for r in camp_daily:
        d = daily_map.get(r["date"])
        if d is None:
            continue
        d["impressions"] += r["impressions"] or 0
        d["clicks"] += r["clicks"] or 0
        d["cost"] += r["cost"] or 0
        d["conversions"] += r["conversions"] or 0
    daily = []
    for d in daily_map.values():
        d["cost"] = round(d["cost"], 2)
        d["ctr"] = round(d["clicks"] / d["impressions"] * 100, 2) if d["impressions"] else None
        daily.append(d)

    # Статистика по кампаниям за период.
    camp_stats: dict[int, dict] = {}
    for r in camp_daily:
        s = camp_stats.setdefault(
            int(r["campaign_id"]), {"impressions": 0.0, "clicks": 0.0, "cost": 0.0, "conversions": 0.0}
        )
        s["impressions"] += r["impressions"] or 0
        s["clicks"] += r["clicks"] or 0
        s["cost"] += r["cost"] or 0
        s["conversions"] += r["conversions"] or 0

    api_ad_ids = {int(a["id"]) for a in ads}

    ads_by_campaign: dict[int, dict] = {}
    for a in ads:
        cid = int(a["campaign_id"] or 0)
        agg = ads_by_campaign.setdefault(cid, {"total": 0, "active": 0})
        agg["total"] += 1
        if a["state"] == "ON":
            agg["active"] += 1

    # Статистика по объявлениям за период.
    ad_stats: dict[int, dict] = {}
    for r in ad_daily:
        s = ad_stats.setdefault(
            int(r["ad_id"]), {"impressions": 0.0, "clicks": 0.0, "cost": 0.0, "conversions": 0.0}
        )
        s["impressions"] += r["impressions"] or 0
        s["clicks"] += r["clicks"] or 0
        s["cost"] += r["cost"] or 0
        s["conversions"] += r["conversions"] or 0

    # Объявления, которые есть в отчёте, но отсутствуют в Ads.get (например,
    # активное объявление, которое API не отдаёт в списке). Считаем их по отчёту.
    report_only: dict[int, dict] = {}
    for r in ad_daily:
        aid = int(r["ad_id"])
        if aid in api_ad_ids:
            continue
        info = report_only.setdefault(
            aid,
            {
                "campaign_id": int(r["campaign_id"]),
                "last_date": "",
                "impressions": 0.0,
                "clicks": 0.0,
                "cost": 0.0,
                "conversions": 0.0,
            },
        )
        info["last_date"] = max(info["last_date"], r["date"])
        info["impressions"] += r["impressions"] or 0
        info["clicks"] += r["clicks"] or 0
        info["cost"] += r["cost"] or 0
        info["conversions"] += r["conversions"] or 0
    serving_cutoff = (today - timedelta(days=1)).isoformat()
    for info in report_only.values():
        info["serving"] = info["last_date"] >= serving_cutoff and info["impressions"] > 0
        agg = ads_by_campaign.setdefault(info["campaign_id"], {"total": 0, "active": 0})
        agg["total"] += 1
        if info["serving"]:
            agg["active"] += 1

    campaigns_out = []
    for c in campaigns:
        cid = int(c["id"])
        s = camp_stats.get(cid, {"impressions": 0.0, "clicks": 0.0, "cost": 0.0, "conversions": 0.0})
        agg = ads_by_campaign.get(cid, {"total": 0, "active": 0})
        campaigns_out.append(
            {
                "id": cid,
                "name": c["name"],
                "state": c["state"],
                "status": c["status"],
                "status_payment": c["status_payment"],
                "clarification": c["clarification"],
                "type": c["type"],
                "start_date": c["start_date"],
                "ads_total": agg["total"],
                "ads_active": agg["active"],
                "stats": _finalize_stats(s["impressions"], s["clicks"], s["cost"], s["conversions"]),
            }
        )

    camp_names = {int(c["id"]): c["name"] for c in campaigns}
    ads_out = []
    for a in ads:
        aid = int(a["id"])
        s = ad_stats.get(aid, {"impressions": 0.0, "clicks": 0.0, "cost": 0.0, "conversions": 0.0})
        cid = int(a["campaign_id"] or 0)
        ads_out.append(
            {
                "id": aid,
                "campaign_id": cid,
                "campaign_name": camp_names.get(cid, ""),
                "title": a["title"],
                "text": a["text"],
                "href": a["href"],
                "state": a["state"],
                "status": a["status"],
                "clarification": a["clarification"],
                "in_api": True,
                "stats": _finalize_stats(s["impressions"], s["clicks"], s["cost"], s["conversions"]),
            }
        )
    overrides = _load_ad_overrides()
    for aid, info in report_only.items():
        cid = info["campaign_id"]
        ov = overrides.get(str(aid), {})
        ads_out.append(
            {
                "id": aid,
                "campaign_id": cid,
                "campaign_name": camp_names.get(cid, ""),
                # Похоже на нейрообъявление: API такие объявления не отдаёт в Ads.get,
                # но они видны в отчёте по показам.
                "title": ov.get("title") or "Нейрообъявление",
                "text": ov.get("text")
                or f"ID {aid} · есть в отчёте Директа, но отсутствует в списке объявлений API",
                "href": ov.get("href"),
                "kind": ov.get("kind") or "neuro",
                "state": "REPORT" if info["serving"] else "REPORT_OLD",
                "status": "UNKNOWN",
                "clarification": "Объявление есть в отчёте Директа, но отсутствует в списке объявлений API",
                "in_api": False,
                "stats": _finalize_stats(
                    info["impressions"], info["clicks"], info["cost"], info["conversions"]
                ),
            }
        )

    warnings: list[dict] = []
    active_campaigns = [c for c in campaigns_out if c["state"] == "ON"]
    for c in campaigns_out:
        if c["status"] == "REJECTED":
            warnings.append(
                {"level": "crit", "text": f"Кампания «{c['name']}» отклонена модерацией"}
            )
        if c["state"] == "ON" and c["ads_active"] == 0:
            warnings.append(
                {
                    "level": "warn",
                    "text": f"Кампания «{c['name']}» включена, но активных объявлений нет",
                }
            )
    for a in ads_out:
        if a["status"] == "REJECTED" and a["state"] not in ("ARCHIVED",):
            warnings.append(
                {"level": "crit", "text": f"Объявление отклонено: «{a['title'] or a['id']}»"}
            )
    if not active_campaigns and campaigns_out:
        warnings.append({"level": "warn", "text": "Нет включённых кампаний в Директе"})

    return {
        "totals": totals,
        "prev": prev_totals,
        "daily": daily,
        "campaigns": campaigns_out,
        "ads": ads_out,
        "warnings": warnings,
        "active_campaigns": len(active_campaigns),
        "total_campaigns": len(campaigns_out),
    }


# --------------------------------------------------------------------------- metrika


def _rows_to_dim_summary(rows) -> list[dict]:
    grouped: dict[str, dict] = {}
    for r in rows:
        g = grouped.setdefault(
            r["dim"],
            {
                "dim": r["dim"],
                "label": r["label"],
                "visits": 0.0,
                "users": 0.0,
                "bounce_weighted": 0.0,
                "depth_weighted": 0.0,
                "goals": {goal["key"]: 0.0 for goal in GOALS},
            },
        )
        g["label"] = r["label"] or g["label"]
        visits = r["visits"] or 0
        g["visits"] += visits
        g["users"] += r["users"] or 0
        g["bounce_weighted"] += (r["bounce_rate"] or 0) * visits
        g["depth_weighted"] += (r["page_depth"] or 0) * visits
        goals = json.loads(r["goals"] or "{}")
        for key in g["goals"]:
            g["goals"][key] += float(goals.get(key) or 0)

    total_visits = sum(g["visits"] for g in grouped.values())
    result = []
    for g in grouped.values():
        visits = g["visits"]
        goals = {k: round(v, 1) for k, v in g["goals"].items()}
        leads = goals.get("form_submit", 0.0)
        result.append(
            {
                "dim": g["dim"],
                "label": g["label"],
                "visits": round(visits, 1),
                "users": round(g["users"], 1),
                "bounce_rate": round(g["bounce_weighted"] / visits, 1) if visits else None,
                "page_depth": round(g["depth_weighted"] / visits, 2) if visits else None,
                "goals": goals,
                "leads": leads,
                "qualified": goals.get("qualified_lead", 0.0),
                "conversion": round(leads / visits * 100, 2) if visits else None,
                "share": round(visits / total_visits * 100, 1) if total_visits else None,
            }
        )
    result.sort(key=lambda x: (-x["visits"], x["label"]))
    return result


def _metrika_overview(days: int, now: int) -> dict:
    today = _today()
    cur_start = today - timedelta(days=days - 1)
    prev_end = cur_start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    cur_from, cur_to = cur_start.isoformat(), today.isoformat()
    prev_from, prev_to = prev_start.isoformat(), prev_end.isoformat()

    with ro() as conn:
        cur_rows = conn.execute(
            "SELECT * FROM metrika_daily WHERE date BETWEEN ? AND ?", (cur_from, cur_to)
        ).fetchall()
        prev_rows = conn.execute(
            "SELECT * FROM metrika_daily WHERE date BETWEEN ? AND ?", (prev_from, prev_to)
        ).fetchall()

    cur_sources = [r for r in cur_rows if r["kind"] == "utm_source"]
    cur_channels = [r for r in cur_rows if r["kind"] == "channel"]
    prev_channels = [r for r in prev_rows if r["kind"] == "channel"]

    sources = _rows_to_dim_summary(cur_sources)
    channels = _rows_to_dim_summary(cur_channels)
    prev_summary = _rows_to_dim_summary(prev_channels)

    def _aggregate(summary: list[dict]) -> dict:
        visits = sum(s["visits"] for s in summary)
        users = sum(s["users"] for s in summary)
        bounce = (
            sum((s["bounce_rate"] or 0) * s["visits"] for s in summary) / visits if visits else None
        )
        depth = (
            sum((s["page_depth"] or 0) * s["visits"] for s in summary) / visits if visits else None
        )
        goals = {goal["key"]: round(sum(s["goals"].get(goal["key"], 0) for s in summary), 1) for goal in GOALS}
        leads = goals.get("form_submit", 0.0)
        return {
            "visits": round(visits, 1),
            "users": round(users, 1),
            "bounce_rate": round(bounce, 1) if bounce is not None else None,
            "page_depth": round(depth, 2) if depth is not None else None,
            "goals": goals,
            "leads": leads,
            "conversion": round(leads / visits * 100, 2) if visits else None,
        }

    totals = _aggregate(channels) if channels else _aggregate(sources)
    prev_totals = _aggregate(prev_summary)

    daily_sources = [
        {
            "date": r["date"],
            "dim": r["dim"],
            "label": r["label"],
            "visits": round(r["visits"] or 0, 1),
            "leads": round(float(json.loads(r["goals"] or "{}").get("form_submit", 0) or 0), 1),
        }
        for r in cur_sources
    ]
    daily_sources.sort(key=lambda x: (x["date"], x["label"]))
    daily_channels = [
        {
            "date": r["date"],
            "dim": r["dim"],
            "label": r["label"],
            "visits": round(r["visits"] or 0, 1),
            "leads": round(float(json.loads(r["goals"] or "{}").get("form_submit", 0) or 0), 1),
        }
        for r in cur_channels
    ]
    daily_channels.sort(key=lambda x: (x["date"], x["label"]))

    funnel = [
        {
            "key": goal["key"],
            "title": goal["title"],
            "count": totals["goals"].get(goal["key"], 0.0),
        }
        for goal in GOALS
        if goal["key"] in FUNNEL_KEYS
    ]

    return {
        "totals": totals,
        "prev": prev_totals,
        "sources": sources,
        "channels": channels,
        "daily_sources": daily_sources,
        "daily_channels": daily_channels,
        "funnel": funnel,
        "goals_meta": [
            {"key": g["key"], "title": g["title"], "id": g["id"], "funnel": g["key"] in FUNNEL_KEYS}
            for g in GOALS
        ],
    }


# --------------------------------------------------------------------------- общее


def build_overview(days: int = 30) -> dict:
    now = int(time.time())
    domains = _domains_overview(now)
    direct = _direct_overview(days, now)
    metrika = _metrika_overview(days, now)

    with ro() as conn:
        event_rows = conn.execute(
            "SELECT id, ts, severity, category, title, detail FROM events "
            "ORDER BY ts DESC, id DESC LIMIT 40"
        ).fetchall()
        run_rows = conn.execute("SELECT * FROM collector_runs").fetchall()

    events = [dict(r) for r in event_rows]
    runs = {r["name"]: dict(r) for r in run_rows}
    collectors = []
    for name, interval, label in (
        ("domains", DOMAIN_INTERVAL, "Проверка доменов"),
        ("direct", DIRECT_INTERVAL, "Яндекс Директ"),
        ("metrika", METRIKA_INTERVAL, "Яндекс Метрика"),
    ):
        r = runs.get(name)
        stale = bool(r and (now - r["ts"]) > max(interval * 4, 600))
        collectors.append(
            {
                "name": name,
                "label": label,
                "ok": bool(r["ok"]) if r else None,
                "ts": r["ts"] if r else None,
                "duration_ms": r["duration_ms"] if r else None,
                "error": r["error"] if r else None,
                "stale": stale,
                "interval": interval,
            }
        )

    domains_total = len(domains)
    domains_online = sum(1 for d in domains if d["ok"])
    failing = [d["host"] for d in domains if d["ok"] is False]
    tls_min = min((d["tls_days"] for d in domains if d["tls_days"] is not None), default=None)

    direct_crits = [w for w in direct["warnings"] if w["level"] == "crit"]
    direct_warns = [w for w in direct["warnings"] if w["level"] == "warn"]
    collector_problems = [c for c in collectors if c["ok"] is False or c["stale"]]

    label_by_host = {d["host"]: d["label"] for d in domains}
    if failing or direct_crits:
        health_status = "crit"
    elif direct_warns or collector_problems or (tls_min is not None and tls_min < 14):
        health_status = "warn"
    else:
        health_status = "ok"

    parts: list[str] = []
    if failing:
        parts.append("недоступны: " + ", ".join(label_by_host.get(h, h) for h in failing))
    else:
        parts.append(f"все {domains_total} доменов доступны")
    if direct_crits:
        parts.append(direct_crits[0]["text"])
    if direct_warns:
        parts.append(f"предупреждений Директа: {len(direct_warns)}")
    if collector_problems:
        parts.append("сбои сборщиков: " + ", ".join(c["label"] for c in collector_problems))
    health_summary = " · ".join(parts)

    return {
        "generated_at": now,
        "period_days": days,
        "health": {
            "status": health_status,
            "summary": health_summary,
            "domains_online": domains_online,
            "domains_total": domains_total,
            "failing": failing,
            "tls_min_days": tls_min,
            "warnings_total": len(direct_warns) + (1 if failing else 0) + len(collector_problems),
        },
        "meta": {
            "domain": DOMAIN,
            "counter_id": METRIKA_COUNTER_ID,
            "retention_days": RETENTION_DAYS,
            "title": "Пульт проектов",
        },
        "domains": domains,
        "direct": direct,
        "metrika": metrika,
        "events": events,
        "collectors": collectors,
    }
