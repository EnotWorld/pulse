"""Проверка доступности доменов SiteForSVO."""
from __future__ import annotations

import asyncio
import socket
import ssl
import time

import httpx

from config import CONTENT_MARKER, DOMAIN_FAIL_THRESHOLD, RETENTION_DAYS, get_hosts
from db import add_event, kv_get, kv_set, record_run, tx
from notifier import notify

UA = "Mozilla/5.0 (compatible; ProjectPulse/1.0; +local)"


def _tls_expiry_days(host: str) -> int | None:
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((host, 443), timeout=8) as sock:
            with ctx.wrap_socket(sock, server_hostname=host) as tls:
                cert = tls.getpeercert()
        not_after = cert.get("notAfter")
        if not not_after:
            return None
        expires = ssl.cert_time_to_seconds(not_after)
        return int((expires - time.time()) // 86400)
    except Exception:
        return None


def _short_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "Таймаут"
    if isinstance(exc, httpx.ConnectError):
        text = str(exc)
        if "CERTIFICATE" in text.upper() or "SSL" in text.upper():
            return "Ошибка TLS-сертификата"
        return "Нет соединения"
    if isinstance(exc, httpx.TooManyRedirects):
        return "Слишком много редиректов"
    name = type(exc).__name__
    msg = str(exc).strip().splitlines()[0][:120] if str(exc).strip() else ""
    return f"{name}: {msg}" if msg else name


async def _check_host(client: httpx.AsyncClient, host: str) -> dict:
    for attempt in range(2):
        started = time.perf_counter()
        try:
            resp = await client.get(f"https://{host}/")
            latency_ms = int((time.perf_counter() - started) * 1000)
            status = resp.status_code
            final_url = str(resp.url)
            marker_ok = CONTENT_MARKER in resp.text.lower()
            if status != 200:
                error = f"HTTP {status}"
            elif not marker_ok:
                error = "Нет ожидаемого содержимого страницы"
            else:
                error = None
            ok = error is None
        except Exception as exc:  # noqa: BLE001
            status = None
            final_url = None
            marker_ok = False
            latency_ms = int((time.perf_counter() - started) * 1000)
            error = _short_error(exc)
            ok = False
        if ok:
            break
        # Повторная попытка: разовый сетевой таймаут — не повод считать сайт упавшим.
        if attempt == 0:
            await asyncio.sleep(0.8)

    tls_days = await asyncio.to_thread(_tls_expiry_days, host) if ok else None
    return {
        "host": host,
        "ok": ok,
        "status": status,
        "latency_ms": latency_ms,
        "tls_days": tls_days,
        "final_url": final_url,
        "error": error,
        "marker_ok": 1 if marker_ok else 0,
    }


async def collect_domains() -> None:
    started = time.perf_counter()
    now = int(time.time())
    hosts = [h["host"] for h in get_hosts()]
    old_state: dict = kv_get("domain_state:v1", {}) or {}
    new_state: dict = dict(old_state)
    ok = True
    error: str | None = None
    try:
        timeout = httpx.Timeout(18.0, connect=8.0, pool=10.0)
        headers = {"User-Agent": UA, "Accept": "text/html,*/*"}
        limits = httpx.Limits(max_connections=6, max_keepalive_connections=4)
        semaphore = asyncio.Semaphore(6)
        async with httpx.AsyncClient(
            timeout=timeout, headers=headers, follow_redirects=True, limits=limits
        ) as client:
            async def guarded(host: str) -> dict:
                async with semaphore:
                    return await _check_host(client, host)

            results = await asyncio.gather(*(guarded(h) for h in hosts))

        pending_down: list[tuple[str, str]] = []
        pending_up: list[tuple[str, str]] = []
        pending_tls: list[str] = []
        with tx() as conn:
            for r in results:
                conn.execute(
                    "INSERT INTO domain_checks(host, ts, ok, status, latency_ms, tls_days, "
                    "final_url, error, marker_ok) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r["host"],
                        now,
                        1 if r["ok"] else 0,
                        r["status"],
                        r["latency_ms"],
                        r["tls_days"],
                        r["final_url"],
                        r["error"],
                        r["marker_ok"],
                    ),
                )
                prev = old_state.get(r["host"])
                prev_ok = None if prev is None else bool(prev.get("ok"))
                detail_ok = (
                    f"HTTP {r['status']} · {r['latency_ms']} мс"
                    + (f" · TLS {r['tls_days']} дн." if r["tls_days"] is not None else "")
                )
                detail_bad = (
                    f"{r['error'] or 'ошибка'}"
                    + (f" · HTTP {r['status']}" if r["status"] else "")
                    + (f" · {r['latency_ms']} мс" if r["latency_ms"] is not None else "")
                )
                fail_streak = 0 if r["ok"] else int((prev or {}).get("fail_streak") or 0) + 1
                alerted = bool((prev or {}).get("alerted_down"))

                if prev is None:
                    if r["ok"]:
                        add_event(
                            conn, now, "ok", "domain",
                            f"Домен {r['host']} доступен", detail_ok,
                            dedup=f"domain:init:{r['host']}", dedup_ttl=7 * 86400,
                        )
                    else:
                        add_event(
                            conn, now, "crit", "domain",
                            f"Домен {r['host']} недоступен", detail_bad,
                        )
                        pending_down.append((r["host"], detail_bad))
                        alerted = True
                else:
                    if prev_ok and not r["ok"]:
                        add_event(
                            conn, now, "crit", "domain",
                            f"Домен {r['host']} недоступен", detail_bad,
                        )
                    elif prev_ok is False and r["ok"]:
                        add_event(
                            conn, now, "ok", "domain",
                            f"Домен {r['host']} снова доступен", detail_ok,
                        )
                    # Telegram-тревога: после N неудачных проверок подряд (без флаппинга).
                    if not r["ok"]:
                        if not alerted and fail_streak >= DOMAIN_FAIL_THRESHOLD:
                            pending_down.append((r["host"], detail_bad))
                            alerted = True
                    else:
                        if alerted:
                            pending_up.append((r["host"], detail_ok))
                        alerted = False

                prev_tls = (prev or {}).get("tls_days")
                if (
                    r["tls_days"] is not None
                    and r["tls_days"] < 14
                    and (prev_tls is None or prev_tls >= 14)
                ):
                    added = add_event(
                        conn, now, "warn", "domain",
                        f"Сертификат {r['host']} истекает через {r['tls_days']} дн.",
                        "Продлите сертификат в Amvera / у DNS-провайдера.",
                        dedup=f"tls:{r['host']}", dedup_ttl=7 * 86400,
                    )
                    if added and prev is not None:
                        pending_tls.append(
                            f"⚠️ Сертификат {r['host']} истекает через {r['tls_days']} дн.\n"
                            "Продлите сертификат в Amvera / у DNS-провайдера."
                        )
                new_state[r["host"]] = {
                    "ok": r["ok"],
                    "tls_days": r["tls_days"],
                    "fail_streak": fail_streak,
                    "alerted_down": alerted,
                }

            # Чистим старую историю проверок.
            conn.execute(
                "DELETE FROM domain_checks WHERE ts < ?",
                (now - RETENTION_DAYS * 86400,),
            )
            kv_set(conn, "domain_state:v1", new_state)

        # Уведомления отправляем после коммита БД, чтобы сеть не держала транзакцию.
        if pending_down:
            if len(pending_down) == 1:
                host, detail = pending_down[0]
                await notify(f"🔴 Домен {host} недоступен\n{detail}")
            else:
                lines = "\n".join(f"• {host} — {detail}" for host, detail in pending_down)
                await notify(f"🔴 Недоступны домены ({len(pending_down)}):\n{lines}")
        if pending_up:
            if len(pending_up) == 1:
                host, detail = pending_up[0]
                await notify(f"🟢 Домен {host} снова доступен\n{detail}")
            else:
                lines = "\n".join(f"• {host} — {detail}" for host, detail in pending_up)
                await notify(f"🟢 Домены снова доступны ({len(pending_up)}):\n{lines}")
        for message in pending_tls:
            await notify(message)
    except Exception as exc:  # noqa: BLE001
        ok = False
        error = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        record_run("domains", now, ok, int((time.perf_counter() - started) * 1000), error)
