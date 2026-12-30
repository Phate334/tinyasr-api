FROM rust:1-bookworm AS native
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY native/ native/
COPY app/catalog.json app/
RUN python3 native/build.py

FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
    && rm -rf /var/lib/apt/lists/* && useradd -m -u 10001 asr \
    && install -d -o asr -g asr /models /data/tmp
WORKDIR /srv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-cache
COPY app/ app/
COPY --from=native /src/app/libtinyasr.so app/
COPY --from=native /src/native/build/LICENSE /usr/share/doc/tinyasr/LICENSE
ENV MODEL_DIR=/models TEMP_DIR=/data/tmp PYTHONDONTWRITEBYTECODE=1
USER asr
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready',timeout=3)"
CMD ["/srv/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
