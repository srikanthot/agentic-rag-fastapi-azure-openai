"""Runtime settings, read from environment variables (and `.env` if present).

The defaults run fully offline: local hybrid search and an extractive answerer.
Set the Azure variables to switch to Azure AI Search and Azure OpenAI.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    # "local" (BM25 + TF-IDF hybrid, no cloud) or "azure" (Azure AI Search)
    search_backend: str = field(default_factory=lambda: _env("SEARCH_BACKEND", "local"))
    # "mock" (extractive, deterministic) or "azure" (Azure OpenAI chat)
    llm_provider: str = field(default_factory=lambda: _env("LLM_PROVIDER", "mock"))
    # Describe figures with a vision model: "off" or "azure"
    vision_provider: str = field(default_factory=lambda: _env("VISION_PROVIDER", "off"))

    azure_openai_endpoint: str = field(default_factory=lambda: _env("AZURE_OPENAI_ENDPOINT"))
    azure_openai_api_key: str = field(default_factory=lambda: _env("AZURE_OPENAI_API_KEY"))  # blank = use Entra ID
    azure_openai_api_version: str = field(default_factory=lambda: _env("AZURE_OPENAI_API_VERSION", "2024-10-21"))
    azure_openai_chat_deployment: str = field(
        default_factory=lambda: _env("AZURE_OPENAI_CHAT_DEPLOYMENT", "gpt-4o-mini")
    )
    azure_openai_embed_deployment: str = field(
        default_factory=lambda: _env("AZURE_OPENAI_EMBED_DEPLOYMENT", "text-embedding-3-small")
    )

    azure_search_endpoint: str = field(default_factory=lambda: _env("AZURE_SEARCH_ENDPOINT"))
    azure_search_api_key: str = field(default_factory=lambda: _env("AZURE_SEARCH_API_KEY"))  # blank = use Entra ID
    azure_search_index: str = field(default_factory=lambda: _env("AZURE_SEARCH_INDEX", "technical-manuals"))

    top_k: int = field(default_factory=lambda: int(_env("TOP_K", "6")))
    # Abstain when the best fused retrieval score is below this (0..1 after normalisation)
    min_confidence: float = field(default_factory=lambda: float(_env("MIN_CONFIDENCE", "0.35")))
    ocr_dpi: int = field(default_factory=lambda: int(_env("OCR_DPI", "300")))

    @property
    def manuals_dir(self) -> Path:
        return self.data_dir / "manuals"

    @property
    def chunks_path(self) -> Path:
        return self.data_dir / "processed" / "chunks.jsonl"

    @property
    def figures_dir(self) -> Path:
        return self.data_dir / "processed" / "figures"

    @property
    def index_dir(self) -> Path:
        return self.data_dir / "index"


def get_settings() -> Settings:
    return Settings()
