import asyncio
import json
import zlib

from fastapi.responses import PlainTextResponse


def stamp(t, sep):
    minutes, ms = divmod(round(t * 1000), 60000)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{ms // 1000:02}{sep}{ms % 1000:03}"


def render(result, fmt, gran):
    lang, duration, parts = result
    text = "".join(x for x, _ in parts)
    if fmt == "json":
        return {"text": text}
    if fmt == "text":
        return PlainTextResponse(text)
    segments = [
        {"id": i, "start": b[0]["start"], "end": b[-1]["end"], "text": t.strip()}
        for i, (t, b) in enumerate(parts)
    ]
    if fmt == "verbose_json":
        response = {
            "task": "transcribe",
            "text": text,
            "duration": duration,
            "language": lang,
        }
        if "segment" in gran:
            for segment in segments:
                data = segment["text"].encode("utf-8")
                segment["compression_ratio"] = len(data) / len(zlib.compress(data))
            response["segments"] = segments
        if "word" in gran:
            response["words"] = [
                {"word": w["text"], "start": w["start"], "end": w["end"]}
                for _, batch in parts
                for w in batch
            ]
        return response
    vtt = fmt == "vtt"
    sep = "." if vtt else ","
    out = "WEBVTT\n\n" if vtt else ""
    for s in segments:
        if not vtt:
            out += f"{s['id'] + 1}\n"
        out += f"{stamp(s['start'], sep)} --> {stamp(s['end'], sep)}\n{s['text']}\n\n"
    return PlainTextResponse(
        out, media_type="text/vtt" if vtt else "application/x-subrip"
    )


def error_body(status, code, param=None):
    kind = (
        "rate_limit_error"
        if status == 429
        else "server_error"
        if status >= 500
        else "invalid_request_error"
    )
    return {
        "error": {
            "message": code.replace("_", " "),
            "type": kind,
            "code": code,
            "param": param,
        }
    }


def event(data):
    return "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"


async def stream(job):
    path = job.path.with_suffix(".events")
    cursor = 0
    try:
        while True:
            done = job.future.done()
            if path.exists():
                with path.open("rb") as f:
                    f.seek(cursor)
                    for line in f:
                        if not line.endswith(b"\n"):
                            break
                        cursor += len(line)
                        yield event(
                            {"type": "transcript.text.delta", "delta": json.loads(line)}
                        )
            if done:
                break
            await asyncio.sleep(0.05)
        status, result = job.future.result()
        if status == 200:
            yield event(
                {
                    "type": "transcript.text.done",
                    "text": "".join(x for x, _ in result[2]),
                }
            )
        else:
            yield "event: error\n" + event(error_body(status, result))
    finally:
        job.future.add_done_callback(lambda _: job.clean())
