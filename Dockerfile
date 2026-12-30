FROM rust:1-bookworm AS native
RUN apt-get update && apt-get install -y --no-install-recommends python3 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY native/ native/
COPY app/catalog.json app/
RUN python3 native/build.py

FROM rust:1-bookworm AS audio
WORKDIR /src
ADD --checksum=sha256:8155bdaf6640bfcec206d543a152832d1737a225eb64edf7d9e4f912f0f04bac https://ffmpeg.org/releases/ffmpeg-8.1.4.tar.xz /ffmpeg.tar.xz
RUN tar -xf /ffmpeg.tar.xz --strip-components=1 && ./configure \
    --disable-autodetect --disable-network --disable-doc --disable-debug --disable-x86asm \
    --disable-everything --disable-ffprobe --disable-avdevice --disable-swscale --enable-small \
    --enable-ffmpeg --enable-protocol=file,pipe \
    --enable-demuxer=wav,mp3,flac,ogg,matroska,aac,mpegps,mov \
    --enable-parser=aac,aac_latm,mpegaudio,flac,opus,vorbis,ac3 \
    --enable-decoder='pcm_*,adpcm_*,aac,aac_latm,alac,flac,mp1,mp2,mp3,opus,vorbis,ac3,eac3,speex,amrnb,amrwb' \
    --enable-filter=aresample,aformat,anull --enable-encoder=pcm_f32le --enable-muxer=pcm_f32le \
    && make -j"$(nproc)" ffmpeg

FROM python:3.12-slim-bookworm
WORKDIR /srv
RUN useradd -m -u 10001 asr && install -d -o asr -g asr /models /data/tmp
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.15,source=/uv,target=/usr/local/bin/uv \
    --mount=source=pyproject.toml,target=/srv/pyproject.toml \
    --mount=source=uv.lock,target=/srv/uv.lock \
    uv sync --frozen --no-dev --no-cache
COPY --from=audio /src/ffmpeg /usr/local/bin/ffmpeg
COPY --from=audio /src/COPYING.LGPLv2.1 /usr/share/doc/ffmpeg/LICENSE
COPY app/ app/
COPY --from=native /src/app/libtinyasr.so app/
COPY --from=native /src/native/build/LICENSE /usr/share/doc/tinyasr/LICENSE
ENV MODEL_DIR=/models TEMP_DIR=/data/tmp PYTHONDONTWRITEBYTECODE=1
USER asr
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/ready',timeout=3)"
CMD ["/srv/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
