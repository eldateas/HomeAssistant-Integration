"""Pytest configuration for Easywave custom component tests."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from easywave.component import (  # noqa: E402
    ensure_homeassistant,
    ensure_import_stubs,
    ensure_packages,
)

ensure_homeassistant()
ensure_packages()
ensure_import_stubs()
