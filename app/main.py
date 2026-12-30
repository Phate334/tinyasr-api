import asyncio
import hmac
import logging
import shutil
import uuid
from contextlib import asynccontextmanager
from itertools import chain
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException
from starlette.requests import ClientDisconnect

from .config import languages
from .config import settings as cfg
from .output import error_body, render, stream
from .scheduler import Job, Scheduler
from .upload import (
    UnsupportedFormat,
    UploadTooLarge,
    body_limit,
    demuxer,
    matches_container,
    multipart,
)

logging.basicConfig(level=logging.INFO)
model = {"id": "tinyasr", "object": "model", "created": 0, "owned_by": "telegram"}
requests = Counter("tinyasr_requests", "Transcription submissions")


def keywords(phrases):
    words = list(dict.fromkeys(s.strip() for s in phrases))
    if len(words) > 64:
        raise ValueError("too_many_keywords")
    if words and cfg.beam_size == 1:
        raise ValueError("keywords_require_beam_search")
    if any(not w or len(w) > 256 or any(ch in w for ch in "\0\n\r") for w in words):
        raise ValueError("invalid_phrase")
    return words


def load_keywords():
    if not cfg.keywords_file:
        return ()
    with open(cfg.keywords_file, encoding="utf-8-sig") as f:
        return tuple(keywords(line for line in f if line.strip()))


@asynccontextmanager
async def lifespan(app):
    app.state.keywords = load_keywords()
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
    return JSONResponse(
        error_body(status, code, param),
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
    stream: bool = False
    temperature: Literal["0", "0.0"] = "0"


def options(form):
    data = {}
    for key, value in form.multi_items():
        if key == "file":
            continue
        name = key.removesuffix("[]")
        if name in ("keywords", "timestamp_granularities"):
            data.setdefault(name, []).append(value)
        else:
            data[key] = value
    return Options.model_validate(data)


async def disconnected(request):
    while (await request.receive())["type"] != "http.disconnect":
        pass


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
    if (
        request.headers.get("content-type", "").split(";")[0].strip().lower()
        != "multipart/form-data"
    ):
        return error(400, "expected_multipart")
    if queue.full():
        return error(429, "queue_full")
    if int(request.headers.get("content-length", "0")) > body_limit:
        return error(413, "file_too_large", "file")
    path = cfg.temp_dir / f"tinyasr-{request.state.id}.upload"
    job = None
    handed_off = False
    watcher = None
    try:
        async with multipart(request) as form:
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
            try:
                words = keywords(chain(app.state.keywords, opt.keywords))
            except ValueError as exc:
                return error(400, str(exc), "keywords")
            upload = form.get("file")
            if not isinstance(upload, UploadFile) or not upload.size:
                return error(400, "missing_audio", "file")
            fmt = demuxer(upload)
            if not fmt or not await matches_container(upload, fmt):
                raise UnsupportedFormat("file")
            if queue.full():
                return error(429, "queue_full")
            with path.open("wb") as dest:
                await asyncio.to_thread(shutil.copyfileobj, upload.file, dest)
        job = Job((path, fmt, opt.language, words, opt.stream))
        if not queue.submit(job):
            job = None
            return error(429, "queue_full")
        pending = [job.future]
        if cfg.cancel_on_disconnect:
            watcher = asyncio.create_task(disconnected(request))
            pending.append(watcher)
        while not job.future.done():
            if watcher and watcher.done():
                return error(499, "disconnected")
            if opt.stream and path.with_suffix(".events").exists():
                break
            await asyncio.wait(
                pending,
                return_when=asyncio.FIRST_COMPLETED,
                timeout=0.05 if opt.stream else None,
            )
        if opt.stream and (not job.future.done() or job.future.result()[0] == 200):
            handed_off = True
            return StreamingResponse(stream(job), media_type="text/event-stream")
        status, result = job.future.result()
        if status != 200:
            return error(status, result)
        return render(result, opt.response_format, opt.timestamp_granularities)
    except UnsupportedFormat:
        return error(400, "unsupported_format", "file")
    except UploadTooLarge:
        return error(413, "file_too_large", "file")
    except MultiPartException:
        return error(400, "invalid_multipart")
    except ClientDisconnect:
        return error(499, "disconnected")
    except OSError:
        return error(503, "storage_unavailable")
    finally:
        if watcher:
            watcher.cancel()
        if job is None:
            path.unlink(missing_ok=True)
        elif not handed_off:
            if cfg.cancel_on_disconnect:
                queue.cancel(job)
            job.future.add_done_callback(lambda _: job.clean())
