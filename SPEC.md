# TinyASR API 規格

## 第一階段 · 單機 CPU
- Linux、uv、FastAPI、單一 Uvicorn 程序。直接使用官方 Rust crate 的檔案轉錄與 TinyLID，經自有 FFI 整合。原文轉錄，不做書寫轉換或語意後製。
- 唯一公開模型 tinyasr。GET /v1/models、GET /v1/models/tinyasr、POST /v1/audio/transcriptions。錯誤包含 error.message、type、param、code。無別名、無自訂 Jobs。
- 嚴格依固定版官方 Web Demo 語言表。明示 language 優先，省略時 AUTO_DETECT_LANGUAGE 預設 true，以官方 TinyLID + VAD 在候選中選一次。相同書寫變體採官方清單順序。停用偵測或無結果採 DEFAULT_LANGUAGE（en）。每次只選一個語言。
- 初次需要時才下載指定 ASR、VAD、必要時 TinyLID。固定來源版本、檔案鎖、完整性校驗及原子替換。快取依權重共用，MAX_LOADED_MODELS 預設每程序 2，LRU 不淘汰使用中模型，滿載時等待。不限制磁碟模型份數。
- multipart 檔案經 FFmpeg 分段解碼為 16 kHz 單聲道 float32。支援 keywords、hotwords、hotwords_score、beam_size，逐請求設定原生 phrase biasing。支援 json、text、verbose_json、srt、vtt、word/segment 時間戳及 JSON SSE。無法支援的參數回 400，不偽造模型資訊。
- 單一 FIFO，process 預設、thread 可選。MAX_CONCURRENCY=4、INFERENCE_THREADS=2、MAX_QUEUE_SIZE=16。等待滿回 429 與 Retry-After。預設不設排隊與推論期限，斷線取消等待，執行中安全結束後釋放容量。限制上傳及解碼，清理請求暫存。支援關機排空及程序異常恢復。
- 選用 Bearer 驗證、/health、/ready、/metrics、OpenAPI。記錄耗時及請求 ID，不記錄逐字稿、音訊、密鑰或詞表。
- Docker、Compose、uv.lock。僅推送 Git tag 時建置並發布對應版本到 GHCR。一般 main 更新不發布。
- 驗收涵蓋官方 SDK、錯誤與格式、實際語音、權重快取、兩種併行模式及排隊。效能數據須區分原生與 HTTP。

## 第二階段 · Files 與 Batch
沿用 OpenAI Files 與 Batch 介面，採用前確認當時官方支援的轉錄提交格式。同步與批次共用容量，批次低優先權並避免飢餓。持久保存任務、上傳與結果。FastAPI lifespan 管理排程，啟動補清及定期清理。上傳檔自上傳完成、結果檔自處理完成各保留七天，使用中檔案延後清理。無自訂非同步端點。

## 後續
獨立評估 NVIDIA GPU backend、模型批次推論、Realtime、發音映射及缺字。第一階段不宣稱支援 CUDA。
