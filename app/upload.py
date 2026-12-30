from contextlib import asynccontextmanager
from pathlib import Path

from starlette.formparsers import MultiPartException, MultiPartParser

from .config import settings

limit = settings.max_upload_mb * 1024**2
body_limit = limit + 1024**2  # Allow room for multipart headers and fields.


# Containers that share a demuxer still need a header check.
formats = {
    "flac": "flac",
    "mp3": "mp3",
    "mp4": "mov",
    "mpeg": "mpeg,mp3",
    "mpga": "mp3",
    "m4a": "mov",
    "ogg": "ogg",
    "wav": "wav",
    "webm": "webm",
}
mime_formats = {
    "audio/mpeg": "mpeg",
    "video/mpeg": "mpeg",
    "audio/mp4": "m4a",
    "video/mp4": "mp4",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/flac": "flac",
    "audio/ogg": "ogg",
    "audio/webm": "webm",
    "video/webm": "webm",
}


def demuxer(upload):
    ext = Path(upload.filename or "").suffix.lower().lstrip(".")
    if not ext:
        ext = mime_formats.get((upload.content_type or "").split(";")[0].lower())
    return formats.get(ext)


async def matches_container(upload, fmt):
    if fmt not in ("webm", "mov"):
        return True
    head = await upload.read(4096)
    await upload.seek(0)
    if fmt == "webm":
        return head.startswith(b"\x1aE\xdf\xa3") and b"\x42\x82\x84webm" in head
    return head[4:8] == b"ftyp" and head[8:12].lower().startswith(
        (b"iso", b"mp4", b"m4a", b"m4v", b"dash", b"avc", b"cmf", b"msnv")
    )


class UnsupportedFormat(MultiPartException):
    pass


class UploadTooLarge(MultiPartException):
    pass


class UploadParser(MultiPartParser):
    """Enforce the file limit before Starlette spools each chunk."""

    size = 0
    complete = False

    def on_headers_finished(self):
        super().on_headers_finished()
        upload = self._current_part.file
        if upload and not demuxer(upload):
            raise UnsupportedFormat("file")

    def on_part_data(self, data, start, end):
        if self._current_part.file is not None:
            self.size += end - start
            if self.size > limit:
                raise UploadTooLarge("file")
        super().on_part_data(data, start, end)

    def on_end(self):
        self.complete = True


async def body(request):
    received = 0
    async for chunk in request.stream():
        received += len(chunk)
        if received > body_limit:
            raise UploadTooLarge("request")
        yield chunk


@asynccontextmanager
async def multipart(request):
    parser = UploadParser(
        request.headers, body(request), max_files=1, max_fields=512, max_part_size=65536
    )
    form = await parser.parse()
    try:
        if not parser.complete:
            if parser._current_part.file is not None:
                await parser._current_part.file.close()
            raise MultiPartException("Incomplete upload")
        yield form
    finally:
        await form.close()
