import pytest


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    """Every test gets its own data folder, so nothing touches the real data/ (settings, activity, stats)."""
    monkeypatch.setenv("FRIDAY_DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
