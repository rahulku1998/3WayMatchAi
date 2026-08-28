"""Pytest fixtures built on :mod:`tests.helpers`."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sap_dpr_agent.config import AgentConfig

from helpers import base_config_dict, write_dpr_workbook, write_well_master


@pytest.fixture
def config(tmp_path: Path) -> AgentConfig:
    write_well_master(tmp_path / "well_master.csv")
    data = base_config_dict(tmp_path)
    return AgentConfig.from_dict(data, base_dir=tmp_path)


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    write_well_master(tmp_path / "well_master.csv")
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump(base_config_dict(tmp_path)), encoding="utf-8")
    return path


@pytest.fixture
def workbook(tmp_path: Path) -> Path:
    return write_dpr_workbook(tmp_path / "dpr.xlsx")
