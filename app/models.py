import ctypes as c
import fcntl
import gzip
import hashlib
import os
import shutil
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from urllib.request import urlopen

from .config import catalog, languages
from .config import settings as cfg

lib = c.CDLL(str(Path(__file__).with_name("libtinyasr.so")))
P, S, N, U, F = c.c_void_p, c.c_char_p, c.c_size_t, c.c_uint32, c.c_float


def bind(name, result, *args):
    f = getattr(lib, name)
    f.argtypes = args
    f.restype = result
    return f


load = bind("tinyasr_load_file", P, S, S, S, N)
free = bind("tinyasr_free", None, P)
threads = bind("tinyasr_set_threads", None, P, U)
new = bind("tinyasr_file_new", P, P, S, U, S, N)
phrases = bind("api_set_phrases", None, P, S, F)
push = bind("tinyasr_file_push", None, P, P, N)
finish = bind("tinyasr_file_finish", None, P)
next_words = bind("tinyasr_file_next", S, P)
release = bind("tinyasr_file_free", None, P)
lid_load = bind("tinylid_load", P, P, N)
lid_vad = bind("tinylid_set_vad", c.c_int, P, P, N)
lid_free = bind("tinylid_free", None, P)
lid_detect = bind("tinylid_detect", c.c_int, P, P, N, S, S, N, P)
lid_threads = bind("tinylid_set_threads", None, P, U)


def valid(path, digest):
    if not path.is_file():
        return False
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == digest


def artifact(name):
    digest = catalog["sha256"][name]
    target = cfg.model_dir / name
    url = f"https://raw.githubusercontent.com/dkaraush/tinyasr/{catalog['revision']}/models/{name}.gz"
    with target.with_suffix(target.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if valid(target, digest):
            return target
        tmp = target.with_suffix(target.suffix + ".part")
        try:
            with (
                urlopen(url, timeout=120) as stream,
                gzip.GzipFile(fileobj=stream) as gz,
                tmp.open("wb") as out,
            ):
                shutil.copyfileobj(gz, out)
            if not valid(tmp, digest):
                raise ValueError("checksum mismatch")
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    return target


_lid = None
_lid_lock = threading.Lock()


def detect(pcm):
    global _lid
    with _lid_lock:
        if not _lid:
            data = artifact("tinylid.bin").read_bytes()
            vad = artifact("silero_vad.onnx").read_bytes()
            obj = lid_load(data, len(data))
            if not obj:
                raise ValueError("lid")
            if lid_vad(obj, vad, len(vad)):
                lid_free(obj)
                raise ValueError("vad")
            lid_threads(obj, cfg.inference_threads)
            _lid = obj
        out = c.create_string_buffer(128)
        result = lid_detect(
            _lid,
            pcm,
            len(pcm) // 4,
            ",".join(languages).encode(),
            out,
            len(out),
            c.byref(F()),
        )
        if result < 0:
            raise ValueError("lid")
        return out.value.decode() if result else cfg.default_language


# Per-process cache. A lease pins a model until its Transcription is freed.
cache = OrderedDict()
changed = threading.Condition()


@contextmanager
def lease(name, deadline):
    with changed:
        while name not in cache and len(cache) >= cfg.max_loaded_models:
            victim = next((k for k, (_, users) in cache.items() if not users), None)
            if victim:
                free(cache.pop(victim)[0])
                break
            if time.monotonic() > deadline:
                raise TimeoutError()
            changed.wait(0.5)
        if name not in cache:
            err = c.create_string_buffer(512)
            m = load(
                os.fsencode(artifact(name)),
                os.fsencode(artifact("silero_vad.onnx")),
                err,
                len(err),
            )
            if not m:
                raise ValueError("model load failed")
            threads(m, cfg.inference_threads)
            cache[name] = [m, 0]
        cache.move_to_end(name)
        cache[name][1] += 1
    try:
        yield cache[name][0]
    finally:
        with changed:
            cache[name][1] -= 1
            changed.notify_all()
