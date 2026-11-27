"""Single-origin FastAPI service for the Pitch SQL interface."""
from base64 import b64encode
from hashlib import sha256
import re
from threading import BoundedSemaphore

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from typing import Literal

from .config import ROOT, Settings
from .llm import Planner
from .pipeline import respond

MAX_BODY = 8192


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=2, max_length=700)
    lang: Literal["fa", "en"] = "fa"


def _static_page():
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    scripts, styles = [], []
    for tag, hashes in (("script", scripts), ("style", styles)):
        for body in re.findall(rf"<{tag}>(.*?)</{tag}>", page, re.S):
            hashes.append("'sha256-" + b64encode(sha256(body.encode()).digest()).decode() + "'")
    csp = "; ".join((
        "default-src 'none'", "connect-src 'self'", "img-src 'self' data:",
        "style-src https://cdn.jsdelivr.net " + " ".join(styles),
        "font-src https://cdn.jsdelivr.net", "script-src " + " ".join(scripts),
        "frame-ancestors 'none'", "base-uri 'none'", "form-action 'self'",
    ))
    return page, csp


def create_app(planner=None):
    if planner is None:
        planner = Planner(Settings.load())
    web = FastAPI(title="Pitch SQL", docs_url=None, redoc_url=None, openapi_url=None)
    page, csp = _static_page()
    slots = BoundedSemaphore(4)

    @web.middleware("http")
    async def headers(request, call_next):
        response = await call_next(request)
        response.headers.update({"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})
        return response

    @web.get("/", response_class=HTMLResponse)
    def home():
        return HTMLResponse(page, headers={"Content-Security-Policy": csp})

    @web.get("/healthz")
    def health():
        return {"status": "ok", "model_configured": bool(planner.ready)}

    @web.post("/api/ask")
    async def ask(request: Request):
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Expected application/json.")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_BODY:
                raise HTTPException(413, "Question body is too large.")
            raw.extend(chunk)
        try:
            query = Question.model_validate_json(raw)
        except ValidationError:
            raise HTTPException(422, "Provide a question of 2 to 700 characters and lang fa or en.") from None

        def handle():
            if not slots.acquire(blocking=False):
                return None
            try:
                return respond(query.question, query.lang, planner)
            finally:
                slots.release()

        result = await run_in_threadpool(handle)
        if result is None:
            raise HTTPException(503, "All query slots are busy; retry shortly.", headers={"Retry-After": "3"})
        return result

    return web


app = create_app()
