"""映射文件路径只来自环境变量，且限制在仓库根内。"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.mapping import MappingError, load_mapping


def test_mapping_file_path_loaded_from_env(monkeypatch):
    """默认路径加载成功，来源记录为实际文件路径。"""
    monkeypatch.setenv("SAI_MAPPING_FILE", "sai_minutes_mapping.yaml")
    spec = load_mapping("sai_minutes_mapping.yaml")
    assert spec.path.endswith("sai_minutes_mapping.yaml")
    assert spec.version


def test_mapping_path_outside_repo_is_rejected():
    """仓库根之外的路径直接拒绝，避免被改成任意文件读取。"""
    with pytest.raises(MappingError):
        load_mapping(Path("/etc/passwd"))
