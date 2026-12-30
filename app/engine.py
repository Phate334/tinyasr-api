"""CPU inference for both process and thread workers."""

import ctypes as c
import json
import logging
import subprocess
import time
from contextlib import contextmanager, nullcontext

from . import models as native
from .config import languages
from .config import settings as cfg

logger = logging.getLogger(__name__)
BYTES_PER_SECOND = 16000 * 4


class BadAudio(Exception):
    pass


class TooLong(Exception):
    pass


@contextmanager
def decode(path):
    # Only open the server-generated path. Allow seekable MP4 without playlists.
    args = [
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-xerror",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "wav,mp3,flac,ogg,matroska,webm,aac,mpeg,mov,mp4,m4a,3gp,3g2,mj2",
        "-threads",
        "1",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-ar",
        "16000",
        "-ac",
        "1",
        "-f",
        "f32le",
        "pipe:1",
    ]
    with subprocess.Popen(
        args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as ff:
        try:
            yield ff.stdout
            if ff.wait():
                raise BadAudio()
        finally:
            if ff.poll() is None:
                ff.kill()


@contextmanager
def transcription(lang, beam, words, score, deadline):
    with native.lease(languages[lang], deadline) as model:
        err = c.create_string_buffer(512)
        handle = native.new(model, lang.encode(), beam, err, len(err))
        if not handle:
            raise RuntimeError("transcription initialization")
        try:
            if words:
                native.phrases(handle, "\n".join(words).encode(), score)
            yield handle
        finally:
            native.release(handle)


def recognize(handle, pcm, chunk, events, deadline):
    parts = []
    total = 0
    while True:
        if time.monotonic() > deadline:
            raise TimeoutError()
        total += len(chunk)
        if total > cfg.max_audio_seconds * BYTES_PER_SECOND:
            raise TooLong()
        if chunk:
            native.push(handle, chunk, len(chunk) // 4)
        else:
            native.finish(handle)
        while (raw := native.next_words(handle)) is not None:
            if time.monotonic() > deadline:
                raise TimeoutError()
            batch = json.loads(raw)
            if not batch:
                continue
            delta = "".join(
                ("" if w.get("join") or (not i and not parts) else " ") + w["text"]
                for i, w in enumerate(batch)
            )
            if events:
                print(json.dumps(delta), file=events, flush=True)
            parts.append((delta, batch))
        if not chunk:
            return total / BYTES_PER_SECOND, parts
        chunk = pcm.read(BYTES_PER_SECOND)


def run(path, lang, words, score, beam, stream):
    deadline = (
        time.monotonic() + cfg.inference_timeout
        if cfg.inference_timeout
        else float("inf")
    )
    try:
        with decode(path) as pcm:
            detect = not lang and cfg.auto_detect_language
            first = pcm.read(BYTES_PER_SECOND * (60 if detect else 1))
            if not first:
                raise BadAudio()
            lang = lang or (native.detect(first) if detect else cfg.default_language)
            with (
                transcription(lang, beam, words, score, deadline) as handle,
                (
                    path.with_suffix(".events").open("w") if stream else nullcontext()
                ) as events,
            ):
                duration, parts = recognize(handle, pcm, first, events, deadline)
        return 200, (lang, duration, parts)
    except BadAudio:
        return 400, "invalid_audio"
    except TooLong:
        return 413, "audio_too_long"
    except TimeoutError:
        return 504, "inference_timeout"
    except (OSError, ValueError, KeyError) as e:
        logger.error("Model or storage unavailable: %s", type(e).__name__)
        return 503, "model_unavailable"
