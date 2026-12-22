"""Shared fixtures: build the sample corpus once per test session in a temp dir."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

from manualrag.config import Settings
from manualrag.ingest.pipeline import load_chunks, run_ingestion
from manualrag.retrieval.local_index import LocalHybridIndex
from manualrag.synth.generate_manuals import generate


@pytest.fixture(scope="session")
def settings(tmp_path_factory) -> Settings:
    data = tmp_path_factory.mktemp("data")
    s = replace(Settings(), data_dir=Path(data), search_backend="local", llm_provider="mock", min_confidence=0.35)
    generate(s.manuals_dir, include_legacy=True)
    os.environ["DATA_DIR"] = str(data)  # for code paths that call get_settings()
    return s


@pytest.fixture(scope="session")
def manifest(settings) -> dict:
    return run_ingestion(settings)


@pytest.fixture(scope="session")
def chunks(settings, manifest):
    return load_chunks(settings)


@pytest.fixture(scope="session")
def all_chunks(settings, manifest):
    return load_chunks(settings, include_superseded=True)


@pytest.fixture(scope="session")
def index(settings, chunks) -> LocalHybridIndex:
    idx = LocalHybridIndex(chunks)
    idx.save(settings.index_dir)
    return idx
