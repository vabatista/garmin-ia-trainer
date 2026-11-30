from __future__ import annotations

from pathlib import Path
import pytest

from app.config import settings
from app.database import init_db


@pytest.fixture(autouse=True)
def isolated_test_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests never read or modify the user's real ./data/coach.db or tokens."""
    test_data = tmp_path / "data"
    test_data.mkdir(parents=True, exist_ok=True)
    (test_data / "garmin_tokens").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "data_dir", test_data)
    init_db()
