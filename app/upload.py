from contextlib import asynccontextmanager

from starlette.formparsers import MultiPartException, MultiPartParser

from .config import settings

limit = settings.max_upload_mb * 1024**2
body_limit = limit + 1024**2  # Allow room for multipart headers and fields.


class UploadTooLarge(MultiPartException):
    pass


class UploadParser(MultiPartParser):
    """Enforce the file limit before Starlette spools each chunk."""

    size = 0
    complete = False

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
