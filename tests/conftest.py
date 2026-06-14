"""Shared pytest fixtures and path helpers."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC = REPO_ROOT / "src"
CONFIG_DIR = REPO_ROOT / "config"

# Make the package importable without an editable install (keeps the harness
# usable in an air-gapped checkout where `pip install -e .` may not have run).
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def config_dir() -> Path:
    return CONFIG_DIR
