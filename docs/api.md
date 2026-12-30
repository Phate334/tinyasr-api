# HTTP API

Use the OpenAI client with a base URL ending in `/v1`. The SDK requires a key even when the server has authentication disabled.

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="local", timeout=900)
with open("speech.wav", "rb") as audio:
    result = client.audio.transcriptions.create(
        model="tinyasr",
        file=audio,
        language="zh-Hant",
        response_format="verbose_json",
        timestamp_granularities=["word", "segment"],
        keywords=["台積電", "中華電信"],
    )
print(result.text)
```

## Model selection

`GET /v1/models` lists only `tinyasr`. Retrieve it with `GET /v1/models/tinyasr`. The public ID stays the same across languages.

Use exact keys from the [language catalog](../app/catalog.json), derived from the pinned [upstream demo](https://github.com/dkaraush/tinyasr/blob/c2e03f26442ab2e4b9e14c3919a85eede2f86d84/web/index.html). The first entry for a duplicate code wins. For example, `zh-Hant` and `zh-Hans` share weights. Neither `zh` nor `zh-TW` is a catalog key.

Omit language to use TinyLID. It scans successive 60-second blocks with one second of overlap until the first detection or end of file. TinyLID uses up to 30 seconds of speech per attempt. One language applies to the entire recording and timestamps retain the original time origin. Equivalent scripts follow catalog order, so specify a script explicitly when it matters. Disabled detection or no result uses DEFAULT_LANGUAGE. A weak prediction can still select a language.

## POST /v1/audio/transcriptions

Send multipart form data. Repeat list fields with or without a trailing `[]`.

| Field | Behavior |
| --- | --- |
| model, file | Required. Send `tinyasr` and one audio file. |
| language | Optional exact code. Bypasses detection. |
| response_format | json (default), text, verbose_json, srt or vtt |
| timestamp_granularities | verbose_json only. Request word, segment (default), or both. Native chunks define segments. |
| stream | true enables JSON SSE events transcript.text.delta and transcript.text.done. The full file must be uploaded first. |
| keywords | Up to 64 distinct phrases including server defaults, after trimming and case-sensitive deduplication. Exceeding this limit returns HTTP 400 (`too_many_keywords`). Use a single line of 1–256 characters per phrase. |

Keywords use the native bias score. The engine only considers encodable variants of 2–12 BPE tokens. Keywords cannot add vocabulary or force a match. Greedy decoding rejects keyword requests.

Verbose segments contain id, start, end, text and compression_ratio (UTF-8 byte count divided by zlib-compressed byte count). The native interface does not report seek offsets, token IDs, sampling temperature, mean log probability or no-speech probability. Those fields are omitted. Strict clients requiring all Whisper fields may reject partial segments.

Use FLAC, MP3, MP4, MPEG, MPGA, M4A, OGG, WAV or WebM. Provide a matching filename extension or, for extensionless uploads, a supported media type. FFmpeg reads the first audio track. Raw AAC is rejected. AAC inside MP4 or M4A is supported. Timestamps are in seconds. Unsupported fields such as prompt, speaker references and logprobs return 400. Only zero is accepted for temperature. No synthetic confidence fields are returned.

Errors use `error.code`, `error.message`, `error.type` and `error.param`. Expect 400 for invalid input, 401 for authentication, 404 for unknown models, 413 for size or duration, 429 with Retry-After for a full queue, 503 for unavailable weights or workers and 504 for timeouts. After SSE headers are sent, failures emit an error event with the same nested error object. Only transcript.text.done indicates successful completion.
