"""Проверка доступности доменов SiteForSVO."""
from __future__ import annotations

import asyncio
import socket
import ssl
import time

import httpx

from config import CONTENT_MARKER, RETENTION_DAYS, get_hosts
from db import add_event, kv_get, kv_set, record_run, tx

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
    started = time.perf_counter()
    status: int | None = None
    latency_ms: int | None = None
    final_url: str | None = None
    marker_ok = False
    error: str | None = None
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
    except Exception as exc:  # noqa: BLE001
        latency_ms = int((time.perf_counter() - started) * 1000)
        error = _short_error(exc)

    ok = bool(status == 200 and marker_ok and error is None)
    tls_days = await asyncio.to_thread(_tls_expiry_days, host)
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
        timeout = httpx.Timeout(12.0, connect=6.0)
        headers = {"User-Agent": UA, "Accept": "text/html,*/*"}
        async with httpx.AsyncClient(
            timeout=timeout, headers=headers, follow_redirects=True
        ) as client:
            results = await asyncio.gather(*(_check_host(client, h) for h in hosts))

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
                detail_ok = (
                    f"HTTP {r['status']} · {r['latency_ms']} мс"
                    + (f" · TLS {r['tls_days']} дн." if r["tls_days"] is not None else "")
                )
                detail_bad = (
                    f"{r['error'] or 'ошибка'}"
                    + (f" · HTTP {r['status']}" if r["status"] else "")
                    + (f" · {r['latency_ms']} мс" if r["latency_ms"] is not None else "")
                )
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
                else:
                    was_ok = bool(prev.get("ok"))
                    if was_ok and not r["ok"]:
                        add_event(
                            conn, now, "crit", "domain",
                            f"Домен {r['host']} недоступен", detail_bad,
                        )
                    elif not was_ok and r["ok"]:
                        add_event(
                            conn, now, "ok", "domain",
                            f"Домен {r['host']} снова доступен", detail_ok,
                        )
                    prev_tls = prev.get("tls_days")
                    if (
                        r["tls_days"] is not None
                        and r["tls_days"] < 14
                        and (prev_tls is None or prev_tls >= 14)
                    ):
                        add_event(
                            conn, now, "warn", "domain",
                            f"Сертификат {r['host']} истекает через {r['tls_days']} дн.",
                            "Продлите сертификат в Amvera / у DNS-провайдера.",
                            dedup=f"tls:{r['host']}", dedup_ttl=7 * 86400,
                        )
                new_state[r["host"]] = {"ok": r["ok"], "tls_days": r["tls_days"]}

            # Чистим старую историю проверок.
            conn.execute(
                "DELETE FROM domain_checks WHERE ts < ?",
                (now - RETENTION_DAYS * 86400,),
            )
            kv_set(conn, "domain_state:v1", new_state)
    except Exception as exc:  # noqa: BLE001
        ok = False
        error = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        record_run("domains", now, ok, int((time.perf_counter() - started) * 1000), error)
