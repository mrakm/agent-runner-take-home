from __future__ import annotations

from fastapi import FastAPI

from app.api import router

app = FastAPI(title="Agent Runner (reference)")
app.include_router(router, prefix="/api/v1")


@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}
