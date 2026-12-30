import json
from pathlib import Path
from typing import Literal

from pydantic import Field, NonNegativeInt, PositiveInt, SecretStr
from pydantic_settings import BaseSettings

catalog = json.loads(Path(__file__).with_name("catalog.json").read_text())
languages = catalog["languages"]


class Settings(BaseSettings):
    model_dir: Path = Path("models")
    temp_dir: Path = Path("data/tmp")
    default_language: str = "en"
    auto_detect_language: bool = True
    max_loaded_models: PositiveInt = 2
    executor: Literal["thread", "process"] = "process"
    device: Literal["cpu"] = "cpu"
    max_concurrency: PositiveInt = 4
    max_queue_size: NonNegativeInt = 16
    inference_threads: PositiveInt = 2
    beam_size: int = Field(4, ge=1, le=32)
    hotwords_score: float = Field(1.5, gt=0, le=100, allow_inf_nan=False)
    api_key: SecretStr = SecretStr("")
    max_upload_mb: PositiveInt = 256
    max_audio_seconds: PositiveInt = 14400
    queue_timeout: NonNegativeInt = 0
    inference_timeout: NonNegativeInt = 0
    cancel_on_disconnect: bool = True


settings = Settings()
if settings.default_language not in languages:
    raise ValueError("Invalid DEFAULT_LANGUAGE")
