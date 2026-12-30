# Deployment

## Container

Compose binds to 127.0.0.1:8000 and pulls `ghcr.io/phate334/tinyasr-api:v0.1.1`. Docker selects linux/amd64 or linux/arm64 automatically. The image includes an audio-only FFmpeg build. See [accepted upload formats](api.md#post-v1audiotranscriptions) before upgrading, especially if you send raw AAC.

To upgrade an existing deployment, replace compose.yaml in the same Compose project directory, keep your .env file and run the following commands.

```sh
docker compose pull
docker compose up -d --wait
curl -fsS http://127.0.0.1:8000/ready
```

Recreating the container preserves the named model volume. Avoid `docker compose down -v` if you want to retain downloaded weights.

## Settings

Compose passes the optional `.env` file to the container. Recreate the service after changing settings.

| Variable | Default | Meaning |
| --- | --- | --- |
| API_KEY | empty | Optional Bearer token for all routes except health and readiness |
| AUTO_DETECT_LANGUAGE | true | Use TinyLID when language is omitted |
| DEFAULT_LANGUAGE | en | Exact fallback code |
| MAX_LOADED_MODELS | 2 | Resident ASR weight sets per process, excluding TinyLID and VAD |
| MODEL_DIR | /models | Writable cache shared by workers |
| TEMP_DIR | /data/tmp | Private scratch directory for one service instance |
| EXECUTOR | process | process for isolation or thread for shared models |
| MAX_CONCURRENCY | 4 | Concurrent jobs including decoding and cold starts |
| INFERENCE_THREADS | 2 | Rust compute threads per model |
| MAX_QUEUE_SIZE | 16 | Pending jobs. Zero rejects work when all slots are busy. |
| QUEUE_TIMEOUT | 0 | Maximum wait in seconds, zero disables |
| INFERENCE_TIMEOUT | 0 | Cooperative worker deadline in seconds, zero disables. Checked between operations, cannot interrupt blocking native calls or downloads. |
| CANCEL_ON_DISCONNECT | true | Remove a disconnected client's queued work |
| MAX_UPLOAD_MB | 256 | File size limit in MiB |
| MAX_AUDIO_SECONDS | 14400 | Decoded audio duration limit |
| BEAM_SIZE | 4 | Server-side search width. Set above 1 for keywords |
| KEYWORDS_FILE | empty | Optional path to a UTF-8 keyword file inside the container |

## Global keywords

Global keywords require v0.1.2 or later.

Create `keywords.txt` next to `compose.yaml` with one phrase per line. Uncomment the read-only mount in `compose.yaml`, set `KEYWORDS_FILE=/keywords.txt` in `.env` and run `docker compose up -d --force-recreate` after changes.

The server reads the file once at startup, trims whitespace and ignores blank lines. An unreadable file, invalid phrase, more than 64 distinct phrases or nonempty defaults with `BEAM_SIZE=1` prevent startup. Each request adds its own keywords to the defaults. Exact duplicates count once, so 10 distinct defaults leave room for 54 new phrases. See [keyword limits](api.md#post-v1audiotranscriptions).

## Request lifecycle

Run one Uvicorn worker per instance. FastAPI validates uploads and submits temporary files to one FIFO. Full queues reject requests before parsing and capacity is rechecked at submission. The parser enforces the file limit while receiving data, including chunked transfers. The whole request has 1 MiB extra for fields and framing. Set ingress body limits, connection limits, timeouts and scratch disk quotas separately. Allow time for queueing and cold downloads. Active work retains its slot until it finishes even if the client disconnects. Temporary files are cleaned after use and stale files on startup.

Each CPU worker decodes mono 16 kHz float samples with FFmpeg. A fresh Rust Transcription isolates each request's terms. Model files are fetched from pinned upstream URLs under file locks, verified by SHA-256 and renamed atomically. The least recently used idle model is evicted when the cache fills. If all models are busy, new weights wait. Disk weights persist. Process mode can hold up to MAX_CONCURRENCY × MAX_LOADED_MODELS ASR instances. Threads share a cache and each model's internal compute pool.

Check `/health` for liveness and `/ready` for scheduler availability. Readiness does not preload weights. Prometheus metrics are at `/metrics`. See `/docs` for the OpenAPI UI.

## Local build

Use Linux, Python 3.12, uv, FFmpeg and stable Rust with edition 2024 support.

```sh
uv sync --locked
uv run python native/build.py
uv run uvicorn app.main:app --workers 1
```

The build verifies pinned [TinyASR](https://github.com/dkaraush/tinyasr) sources, builds a shared library and adds one C entry point for native phrase biasing. The image includes the upstream Apache 2.0 license. Local defaults use `./models` and `./data/tmp`.
