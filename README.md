# TinyASR API

Self-host file transcription on CPU with Telegram's Rust TinyASR engine and an OpenAI-compatible FastAPI endpoint. The only model ID is `tinyasr`.

## Run with Docker Compose

Use Docker Compose 2.24 or later. The same v0.1.1 image supports AMD64 and ARM64, including Docker Desktop on Intel and Apple Silicon Macs. From the repository root, run

```sh
docker compose pull
docker compose up -d --wait
curl http://127.0.0.1:8000/v1/audio/transcriptions \
  -F model=tinyasr -F file=@speech.wav
```

The first request downloads the required weights to a persistent volume. Add `-F language=zh-Hant` to select Traditional Chinese explicitly.

Copy [.env.example](.env.example) to `.env` to customize the defaults. Optional settings in `.env` include `MAX_CONCURRENCY=4`, `MAX_LOADED_MODELS=2` per process and `AUTO_DETECT_LANGUAGE=true`. Set `API_KEY` before exposing the service beyond localhost and send `Authorization: Bearer <key>`.

[API and language selection](docs/api.md) · [Deployment and configuration](docs/deployment.md)
