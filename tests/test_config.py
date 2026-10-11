import json

import pytest

from pcb_analyzer import keystore
from pcb_analyzer.config import (
    AppConfig, Patterns, compile_rail_pattern, load_config, save_config, validate_patterns,
)


def _matches(fragments, name, suffix):
    return any(compile_rail_pattern(f, suffix).match(name) for f in fragments)


def test_roundtrip_and_no_api_key_in_file(tmp_path):
    cfg = AppConfig()
    cfg.model("model2").api_url = "https://ic-sunucu/v1"
    cfg.model("model3").enabled = False
    cfg.thresholds.rail_ic_count = 5
    cfg.patterns.positive_supply.append("PWR_3P3")
    path = save_config(cfg, tmp_path / "settings.json")

    loaded = load_config(path)
    assert loaded.model("model2").api_url == "https://ic-sunucu/v1"
    assert loaded.model("model3").enabled is False
    assert loaded.thresholds.rail_ic_count == 5
    assert "PWR_3P3" in loaded.patterns.positive_supply
    assert "key" not in path.read_text(encoding="utf-8").lower()


def test_load_tolerates_bad_file(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text("{bozuk", encoding="utf-8")
    assert load_config(path).thresholds.rail_ic_count == 3
    path.write_text(json.dumps({"thresholds": {"rail_ic_count": "çok"}, "models": [{"model_id": "x"}]}), encoding="utf-8")
    cfg = load_config(path)
    assert cfg.thresholds.rail_ic_count == 3
    assert [m.model_id for m in cfg.models] == ["model1", "model2", "model3"]


@pytest.mark.parametrize("name", ["VCC", "vdd", "+5V", "5V", "3V3", "1V8", "+3.3V", "12V", "V+", "AVDD_A", "VCC_FILT"])
def test_default_positive_patterns(name):
    p = Patterns()
    assert _matches(p.positive_supply, name, p.rail_suffix)


@pytest.mark.parametrize("name", ["-5V", "-12V", "VEE", "V-"])
def test_default_negative_patterns(name):
    p = Patterns()
    assert _matches(p.negative_supply, name, p.rail_suffix)
    assert not _matches(p.positive_supply, name, p.rail_suffix)


@pytest.mark.parametrize("name", ["GND", "GROUND", "agnd", "VSS", "0V", "CHASSIS"])
def test_default_ground_patterns(name):
    p = Patterns()
    assert _matches(p.ground, name, p.rail_suffix)


@pytest.mark.parametrize("name", ["TIA_GAIN_SELECT_IN", "N$13935", "VINX", "VCC_EN"])
def test_signal_names_are_not_rails(name):
    p = Patterns()
    for group in (p.positive_supply, p.negative_supply, p.ground):
        assert not _matches(group, name, p.rail_suffix)


def test_validate_patterns_reports_bad_regex():
    p = Patterns()
    assert validate_patterns(p) == []
    p.ground.append("GND(")
    errors = validate_patterns(p)
    assert len(errors) == 1 and "Ground" in errors[0]


def test_keystore_env_and_session_fallback(monkeypatch):
    monkeypatch.setattr(keystore, "_keyring", lambda: (None, Exception))
    monkeypatch.delenv("PCB_ANALYZER_API_KEY_MODEL1", raising=False)
    assert keystore.get_api_key("model1") == (None, "none")

    monkeypatch.setenv("PCB_ANALYZER_API_KEY_MODEL1", "env-anahtar")
    assert keystore.get_api_key("model1") == ("env-anahtar", "env")

    monkeypatch.delenv("PCB_ANALYZER_API_KEY_MODEL1")
    assert keystore.set_api_key("model1", "oturum") == "session"
    assert keystore.get_api_key("model1") == ("oturum", "session")
    keystore.delete_api_key("model1")
    assert keystore.get_api_key("model1") == (None, "none")
