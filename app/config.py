from dataclasses import dataclass
from pathlib import Path
import os

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"


@dataclass(frozen=True)
class Settings:
    api_key: str = ""
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    timeout: float = 16.0
    json_mode: bool = True

    @classmethod
    def load(cls):
        load_dotenv(ROOT / ".env", override=False)
        return cls(
            api_key=os.getenv("LLM_API_KEY", "").strip(),
            base_url=os.getenv("LLM_BASE_URL", cls.base_url).strip().rstrip("/"),
            model=os.getenv("LLM_MODEL", cls.model).strip(),
            json_mode=os.getenv("LLM_JSON_MODE", "1").strip().lower() not in {"0", "false", "no"},
        )
