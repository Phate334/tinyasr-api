"""CPU inference for both process and thread workers."""

import ctypes as c
import json
import logging
import subprocess
import time
from contextlib import ExitStack, contextmanager, nullcontext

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
            if not ff.stdout.closed and ff.wait():
                raise BadAudio()
        finally:
            if ff.poll() is None:
                ff.kill()


@contextmanager
def transcription(lang, words, deadline):
    with native.lease(languages[lang], deadline) as model:
        err = c.create_string_buffer(512)
        handle = native.new(model, lang.encode(), cfg.beam_size, err, len(err))
        if not handle:
            raise RuntimeError("transcription initialization")
        try:
            if words:
                native.phrases(handle, "\n".join(words).encode(), 0.0)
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


def run(path, lang, words, stream):
    deadline = (
        time.monotonic() + cfg.inference_timeout
        if cfg.inference_timeout
        else float("inf")
    )
    try:
        with ExitStack() as stack:
            pcm = stack.enter_context(decode(path))
            detect = not lang and cfg.auto_detect_language
            window = BYTES_PER_SECOND * min(60, cfg.max_audio_seconds)
            first = pcm.read(window if detect else BYTES_PER_SECOND)
            if not first:
                raise BadAudio()
            if detect:
                block = first
                scanned = 0
                overlap = b""
                while block:
                    if time.monotonic() > deadline:
                        raise TimeoutError()
                    scanned += len(block)
                    if scanned > cfg.max_audio_seconds * BYTES_PER_SECOND:
                        raise TooLong()
                    lang = native.detect(overlap + block)
                    if lang:
                        break
                    overlap = block[-BYTES_PER_SECOND:]
                    block = pcm.read(window)
                # Replay only after lookahead consumed more than the first block.
                if scanned > len(first):
                    # The original decoder may still have a full output pipe.
                    pcm.close()
                    stack.close()
                    pcm = stack.enter_context(decode(path))
                    first = pcm.read(BYTES_PER_SECOND)
            lang = lang or cfg.default_language
            with (
                transcription(lang, words, deadline) as handle,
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
