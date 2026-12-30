import asyncio
import hmac
import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from .config import languages
from .config import settings as cfg
from .output import render, stream
from .scheduler import Job, Scheduler

logging.basicConfig(level=logging.INFO)
model = {"id": "tinyasr", "object": "model", "created": 0, "owned_by": "telegram"}
requests = Counter("tinyasr_requests", "Transcription submissions")
limit = cfg.max_upload_mb * 1024**2


@asynccontextmanager
async def lifespan(app):
    for path in (cfg.model_dir, cfg.temp_dir):
        path.mkdir(parents=True, exist_ok=True)
    for suffix in ("upload", "events"):
        for path in cfg.temp_dir.glob(f"tinyasr-*.{suffix}"):
            path.unlink(missing_ok=True)
    app.state.scheduler = Scheduler()
    yield
    await app.state.scheduler.close()


app = FastAPI(title="TinyASR API", lifespan=lifespan)


def error(status, code, param=None):
    kind = (
        "rate_limit_error"
        if status == 429
        else "server_error"
        if status >= 500
        else "invalid_request_error"
    )
    return JSONResponse(
        {
            "error": {
                "message": code.replace("_", " "),
                "type": kind,
                "code": code,
                "param": param,
            }
        },
        status,
        headers={"Retry-After": "5"} if status == 429 else {},
    )


@app.exception_handler(HTTPException)
async def invalid(request, exc):
    return error(exc.status_code, "invalid_request")


@app.middleware("http")
async def guard(request: Request, call_next):
    key = cfg.api_key.get_secret_value()
    if (
        key
        and request.url.path not in ("/health", "/ready")
        and not hmac.compare_digest(
            request.headers.get("authorization", "").encode(), f"Bearer {key}".encode()
        )
    ):
        return error(401, "invalid_api_key")
    request.state.id = uuid.uuid4().hex
    res = await call_next(request)
    res.headers["x-request-id"] = request.state.id
    return res


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/ready")
def ready():
    if not app.state.scheduler.open:
        return error(503, "not_ready")
    return {"status": "ready"}


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/v1/models")
def models():
    return {"object": "list", "data": [model]}


@app.get("/v1/models/{name}")
def retrieve(name: str):
    return model if name == "tinyasr" else error(404, "model_not_found", "model")


class Options(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    model: str
    language: str | None = None
    response_format: Literal["json", "text", "srt", "vtt", "verbose_json"] = "json"
    timestamp_granularities: list[Literal["word", "segment"]] = ["segment"]
    keywords: list[str] = []
    hotwords: list[str] = []
    hotwords_score: float = Field(cfg.hotwords_score, gt=0, le=100)
    beam_size: int = Field(cfg.beam_size, ge=1, le=32)
    stream: bool = False
    temperature: Literal["0", "0.0"] = "0"


def options(form):
    data = {}
    for key, value in form.multi_items():
        if key == "file":
            continue
        name = key.removesuffix("[]")
        if name in ("hotwords", "keywords", "timestamp_granularities"):
            data.setdefault(name, []).append(value)
        else:
            data[key] = value
    return Options.model_validate(data)


schema = Options.model_json_schema()
schema["properties"]["file"] = {"type": "string", "format": "binary"}
schema["required"].append("file")


@app.post(
    "/v1/audio/transcriptions",
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {"multipart/form-data": {"schema": schema}},
        }
    },
)
async def transcribe(request: Request):
    requests.inc()
    queue = app.state.scheduler
    if not queue.open:
        return error(503, "not_ready")
    if int(request.headers.get("content-length", "0")) > limit + 1024**2:
        return error(413, "file_too_large", "file")
    path = cfg.temp_dir / f"tinyasr-{request.state.id}.upload"
    job = None
    handed_off = False
    try:
        async with request.form(
            max_files=1, max_fields=512, max_part_size=65536
        ) as form:
            try:
                opt = options(form)
            except ValidationError as e:
                problem = e.errors()[0]
                return error(
                    400,
                    "unsupported_parameter"
                    if problem["type"] == "extra_forbidden"
                    else "invalid_parameter",
                    str(problem["loc"][0]),
                )
            if opt.model != "tinyasr":
                return error(404, "model_not_found", "model")
            if opt.language is not None and opt.language not in languages:
                return error(400, "unsupported_language", "language")
            if opt.stream and opt.response_format != "json":
                return error(400, "unsupported_format", "stream")
            if (
                "timestamp_granularities" in opt.model_fields_set
                and opt.response_format != "verbose_json"
            ):
                return error(400, "requires_verbose_json", "timestamp_granularities")
            words = list(dict.fromkeys(s.strip() for s in opt.keywords + opt.hotwords))
            if any(
                not w or len(w) > 256 or any(ch in w for ch in "\0\n\r") for w in words
            ):
                return error(400, "invalid_phrase", "keywords")
            upload = form.get("file")
            if not isinstance(upload, UploadFile) or not upload.size:
                return error(400, "missing_audio", "file")
            if upload.size > limit:
                return error(413, "file_too_large", "file")
            with path.open("wb") as dest:
                await asyncio.to_thread(shutil.copyfileobj, upload.file, dest)
        job = Job(
            (path, opt.language, words, opt.hotwords_score, opt.beam_size, opt.stream)
        )
        if not queue.submit(job):
            job = None
            return error(429, "queue_full")
        while not job.future.done():
            if cfg.cancel_on_disconnect and await request.is_disconnected():
                return error(499, "disconnected")
            if opt.stream and path.with_suffix(".events").exists():
                break
            await asyncio.wait([job.future], timeout=0.05 if opt.stream else 0.25)
        if opt.stream and (not job.future.done() or job.future.result()[0] == 200):
            handed_off = True
            return StreamingResponse(stream(job), media_type="text/event-stream")
        status, result = job.future.result()
        if status != 200:
            return error(status, result)
        return render(result, opt.response_format, opt.timestamp_granularities)
    finally:
        if job is None:
            path.unlink(missing_ok=True)
        elif not handed_off:
            if cfg.cancel_on_disconnect:
                queue.cancel(job)
            job.future.add_done_callback(lambda _: job.clean())
