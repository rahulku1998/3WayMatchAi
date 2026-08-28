"""Configuration validation -- mistakes must be caught before SAP is touched."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sap_dpr_agent.config import AgentConfig, load_config, resolve_secret
from sap_dpr_agent.errors import ConfigError, CredentialError

from helpers import base_config_dict, write_well_master


def build(tmp_path: Path, mutate=None) -> AgentConfig:
    write_well_master(tmp_path / "well_master.csv")
    data = base_config_dict(tmp_path)
    if mutate:
        mutate(data)
    return AgentConfig.from_dict(data, base_dir=tmp_path)


def test_a_complete_config_loads(tmp_path):
    cfg = build(tmp_path)
    assert cfg.sap.transaction.code == "JPRA_DPR"
    assert [m.name for m in cfg.excel.measures] == ["oil", "gas", "water", "hours"]
    assert cfg.sap.transaction.entry.columns["oil"].column_index == 1


def test_relative_paths_resolve_against_the_config_file(tmp_path, config_path):
    cfg = load_config(config_path)
    assert cfg.ledger.path.is_absolute()
    assert cfg.run.work_dir.is_absolute()


def test_a_measure_bound_in_sap_but_not_defined_in_excel_is_caught(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["entry"]["columns"]["condensate"] = {
            "element": "txtCOND",
            "column_index": 5,
        }

    with pytest.raises(ConfigError, match="excel.measures does not define"):
        build(tmp_path, mutate)


def test_a_required_measure_with_no_sap_column_is_caught(tmp_path):
    def mutate(data):
        del data["sap"]["transaction"]["entry"]["columns"]["gas"]

    with pytest.raises(ConfigError, match="no SAP column binding"):
        build(tmp_path, mutate)


def test_missing_success_patterns_is_refused(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["success_patterns"] = []

    with pytest.raises(ConfigError, match="success_patterns"):
        build(tmp_path, mutate)


def test_missing_save_steps_is_refused(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["save_steps"] = []

    with pytest.raises(ConfigError, match="save_steps"):
        build(tmp_path, mutate)


def test_a_table_control_needs_a_row_count(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["entry"]["rows_per_page"] = 0

    with pytest.raises(ConfigError, match="rows_per_page"):
        build(tmp_path, mutate)


def test_the_grid_must_say_where_the_well_goes(tmp_path):
    def mutate(data):
        del data["sap"]["transaction"]["entry"]["columns"]["well"]

    with pytest.raises(ConfigError, match="'well' binding"):
        build(tmp_path, mutate)


def test_an_unknown_step_action_is_refused(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["save_steps"] = [{"action": "click_around"}]

    with pytest.raises(ConfigError, match="not one of"):
        build(tmp_path, mutate)


def test_a_step_missing_its_id_is_refused(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["selection_steps"] = [{"action": "set_text", "value": "x"}]

    with pytest.raises(ConfigError, match="requires an 'id'"):
        build(tmp_path, mutate)


def test_a_bad_regex_names_the_setting(tmp_path):
    def mutate(data):
        data["mail"]["subject_patterns"] = ["dpr(unclosed"]

    with pytest.raises(ConfigError, match="mail.subject_patterns"):
        build(tmp_path, mutate)


def test_mail_needs_subject_patterns(tmp_path):
    def mutate(data):
        data["mail"]["subject_patterns"] = []

    with pytest.raises(ConfigError, match="subject_patterns"):
        build(tmp_path, mutate)


def test_folder_source_needs_a_watch_dir(tmp_path):
    def mutate(data):
        del data["mail"]["watch_dir"]

    with pytest.raises(ConfigError, match="watch_dir"):
        build(tmp_path, mutate)


def test_a_popup_rule_must_say_what_to_do(tmp_path):
    def mutate(data):
        data["sap"]["transaction"]["popups"] = [{"match_title": "Info"}]

    with pytest.raises(ConfigError, match="treat_as_error"):
        build(tmp_path, mutate)


def test_notify_needs_recipients_when_enabled(tmp_path):
    def mutate(data):
        data["notify"] = {"enabled": True, "to": []}

    with pytest.raises(ConfigError, match="notify.to"):
        build(tmp_path, mutate)


def test_an_external_field_map_file_is_loaded(tmp_path):
    write_well_master(tmp_path / "well_master.csv")
    data = base_config_dict(tmp_path)
    field_map = {"transaction": data["sap"].pop("transaction")}
    field_map["transaction"]["code"] = "ZDPR_ENTRY"
    (tmp_path / "field_map.yaml").write_text(yaml.safe_dump(field_map), encoding="utf-8")
    data["sap"]["field_map_file"] = "field_map.yaml"

    cfg = AgentConfig.from_dict(data, base_dir=tmp_path)
    assert cfg.sap.transaction.code == "ZDPR_ENTRY"


def test_a_missing_field_map_file_is_reported(tmp_path):
    def mutate(data):
        data["sap"].pop("transaction")
        data["sap"]["field_map_file"] = "nope.yaml"

    with pytest.raises(ConfigError, match="does not exist"):
        build(tmp_path, mutate)


def test_environment_variables_expand(tmp_path, monkeypatch):
    monkeypatch.setenv("DPR_TEST_USER", "DPRBOT")

    def mutate(data):
        data["sap"]["connection"] = {"mode": "attach", "user": "${DPR_TEST_USER}"}

    assert build(tmp_path, mutate).sap.connection.user == "DPRBOT"


def test_empty_config_file_is_reported(tmp_path):
    path = tmp_path / "empty.yaml"
    path.write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="file is empty"):
        load_config(path)


# -- secrets ---------------------------------------------------------------- #


def test_sso_means_no_password():
    assert resolve_secret("sso") == ""
    assert resolve_secret(None) == ""


def test_env_secret(monkeypatch):
    monkeypatch.setenv("DPR_TEST_PW", "hunter2")
    assert resolve_secret("env:DPR_TEST_PW") == "hunter2"


def test_missing_env_secret_is_reported(monkeypatch):
    monkeypatch.delenv("DPR_TEST_PW", raising=False)
    with pytest.raises(CredentialError, match="not set or empty"):
        resolve_secret("env:DPR_TEST_PW")


def test_a_literal_password_in_config_is_refused():
    # Anything that is not a recognised reference scheme must be rejected, so a
    # plaintext password can never be silently accepted from the YAML.
    with pytest.raises(CredentialError, match="unsupported secret reference"):
        resolve_secret("MyPassword123")


def test_sender_patterns_are_ignored_for_a_watched_folder(tmp_path, caplog):
    # A dropped file has no sender; enforcing an address allowlist would reject
    # every file and look exactly like "the DPR never arrived".
    def mutate(data):
        data["mail"]["sender_patterns"] = [r"@company\.com$"]

    with caplog.at_level("WARNING"):
        cfg = build(tmp_path, mutate)
    assert cfg.mail.sender_patterns == []
    assert "ignored when mail.source is 'folder'" in caplog.text


def test_sender_patterns_are_kept_for_outlook(tmp_path):
    def mutate(data):
        data["mail"]["source"] = "outlook"
        data["mail"].pop("watch_dir")
        data["mail"]["sender_patterns"] = [r"@company\.com$"]

    assert len(build(tmp_path, mutate).mail.sender_patterns) == 1
