from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from sapsf_shared import app_data_dir
from sapsf_shared.paths import app_data_dir as direct_app_data_dir


def test_app_data_dir_exported() -> None:
    assert app_data_dir is direct_app_data_dir


def test_app_data_dir_uses_base_dir_and_creates_private_dir(tmp_path: Path) -> None:
    target = app_data_dir("sf-example", base_dir=tmp_path)
    assert target == tmp_path / "sf-example"
    assert target.is_dir()
    if os.name == "posix":
        mode = stat.S_IMODE(target.stat().st_mode)
        assert mode == 0o700


def test_app_data_dir_respects_env_var_and_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    custom = tmp_path / "custom"
    monkeypatch.setenv("SAPSF_DATA_ROOT", str(root))
    assert app_data_dir("sf-alpha", create=False) == root / "sf-alpha"

    monkeypatch.setenv("ALPHA_DATA_DIR", str(custom))
    assert app_data_dir("sf-alpha", env_var="ALPHA_DATA_DIR", create=False) == custom


@pytest.mark.parametrize("bad_name", ["", "../escape", "a/b", ".hidden", "bad name", "a\\b"])
def test_app_data_dir_rejects_invalid_names(bad_name: str, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid app_name"):
        app_data_dir(bad_name, base_dir=tmp_path, create=False)
