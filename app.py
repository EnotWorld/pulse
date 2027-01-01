"""FastAPI-сервер «Пульта проектов»: API + отдача статики + планировщик."""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

import db
from sitebuild import render_index_html
from collectors.direct import collect_direct
from collectors.domains import collect_domains
from collectors.metrika import collect_metrika
from config import (
    DIRECT_INTERVAL,
    DOMAIN_INTERVAL,
    HOST,
    METRIKA_INTERVAL,
    PORT,
    PUBLISH_ENABLED,
    PUBLISH_INTERVAL,
    STATIC_DIR,
)
from overview import build_overview

_locks: dict[str, asyncio.Lock] = {}


def _lock(name: str) -> asyncio.Lock:
    if name not in _locks:
        _locks[name] = asyncio.Lock()
    return _locks[name]


async def run_collector(name: str, fn) -> None:
    lock = _lock(name)
    if lock.locked():
        return
    async with lock:
        await fn()


async def _scheduler(name: str, fn, interval: int, delay: float = 0.0) -> None:
    if delay:
        await asyncio.sleep(delay)
    while True:
        started = time.monotonic()
        try:
            await run_collector(name, fn)
        except Exception:  # noqa: BLE001
            pass
        elapsed = time.monotonic() - started
        await asyncio.sleep(max(1.0, interval - elapsed))


async def _publisher() -> None:
    from publisher import publish_static

    while True:
        try:
            await publish_static()
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(PUBLISH_INTERVAL)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    tasks = [
        asyncio.create_task(_scheduler("domains", collect_domains, DOMAIN_INTERVAL, 0.1)),
        asyncio.create_task(_scheduler("direct", collect_direct, DIRECT_INTERVAL, 0.4)),
        asyncio.create_task(_scheduler("metrika", collect_metrika, METRIKA_INTERVAL, 0.7)),
    ]
    if PUBLISH_ENABLED:
        tasks.append(asyncio.create_task(_publisher()))
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Пульт проектов", docs_url=None, redoc_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
async def index() -> HTMLResponse:
    # Ссылки на app.js/app.css версионируются, чтобы браузер не держал старый JS.
    return HTMLResponse(render_index_html(), headers={"Cache-Control": "no-cache"})


@app.get("/api/overview")
async def api_overview(days: int = Query(30, ge=1, le=90)) -> dict:
    return await asyncio.to_thread(build_overview, days)


@app.post("/api/refresh")
async def api_refresh(days: int = Query(30, ge=1, le=90)) -> dict:
    """Форсированный сбор всех данных и возврат свежего снимка."""
    await asyncio.gather(
        run_collector("domains", collect_domains),
        run_collector("direct", collect_direct),
        run_collector("metrika", collect_metrika),
        return_exceptions=True,
    )
    return await asyncio.to_thread(build_overview, days)


@app.get("/api/health")
async def api_health() -> dict:
    return {"ok": True, "time": int(time.time())}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host=HOST, port=PORT, log_level="info")
