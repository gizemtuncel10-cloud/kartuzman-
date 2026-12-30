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


@pytest.mark.parametrize("name,kind", [
    ("P3V3", "positive_supply"), ("VCC_3V3_IO", "positive_supply"), ("+1V8_PLL", "positive_supply"),
    ("VDDIO", "positive_supply"), ("VCC5", "positive_supply"), ("5V0", "positive_supply"),
    ("+3V3_A", "positive_supply"), ("VDD_CORE", "positive_supply"), ("V_BAT", "positive_supply"),
    ("VCCINT", "positive_supply"), ("24V_IN", "positive_supply"), ("VIN_RAW", "positive_supply"),
    ("VBUS_USB", "positive_supply"), ("-15V", "negative_supply"), ("N5V", "negative_supply"),
    ("GND_ISO", "ground"), ("GNDA", "ground"), ("AGND1", "ground"), ("DGND_2", "ground"),
    ("GND_CHASSIS", "ground"), ("VSSA", "ground"), ("0V_ISO", "ground"), ("PE", "ground"), ("SHIELD", "ground"),
])
def test_real_world_rail_names(name, kind):
    from pcb_analyzer.rails import RailMatcher
    assert RailMatcher.from_patterns(Patterns()).net_kind(name) == (kind, False)


@pytest.mark.parametrize("name", ["TIA_GAIN_SELECT_IN", "N$13935", "VINX", "VCC_EN", "VDD_PG", "VIN_SENSE",
                                  "+5V_EN", "VINP", "ADC_VIN", "GND_SENSE", "PE_DET", "VIN_SW", "SW_OUT", "VREF"])
def test_signal_names_are_not_rails(name):
    from pcb_analyzer.rails import RailMatcher
    assert RailMatcher.from_patterns(Patterns()).net_kind(name)[0] is None


def test_saved_old_default_patterns_are_upgraded_but_edited_ones_kept(tmp_path):
    from pcb_analyzer.config import _LEGACY_PATTERN_DEFAULTS
    old = {name: lists[0] for name, lists in _LEGACY_PATTERN_DEFAULTS.items()}
    edited = old["ground"] + ["MY_GND"]
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"patterns": {**old, "ground": edited}}), encoding="utf-8")
    cfg = load_config(path)
    assert cfg.patterns.positive_supply == Patterns().positive_supply      # eski varsayılan -> yeni
    assert cfg.patterns.ground == edited                                   # kullanıcının listesi korunur
    assert cfg.patterns.discrete_prefixes == Patterns().discrete_prefixes  # yeni alan varsayılanla gelir


def test_validate_patterns_reports_bad_regex():
    p = Patterns()
    assert validate_patterns(p) == []
    p.ground.append("GND(")
    errors = validate_patterns(p)
    assert len(errors) == 1 and "Ground" in errors[0]


def test_keystore_env_and_session_fallback(monkeypatch):
    monkeypatch.setattr(keystore, "_keyring", lambda: None)
    monkeypatch.delenv("PCB_ANALYZER_API_KEY_MODEL1", raising=False)
    assert keystore.get_api_key("model1") == (None, "none")

    monkeypatch.setenv("PCB_ANALYZER_API_KEY_MODEL1", "env-anahtar")
    assert keystore.get_api_key("model1") == ("env-anahtar", "env")

    monkeypatch.delenv("PCB_ANALYZER_API_KEY_MODEL1")
    assert keystore.set_api_key("model1", "oturum") == "session"
    assert keystore.get_api_key("model1") == ("oturum", "session")
    keystore.delete_api_key("model1")
    assert keystore.get_api_key("model1") == (None, "none")


def test_keystore_backend_error_does_not_crash(monkeypatch):
    """Kullanıcı bildirimi 2026-11-10: başka bilgisayarda Windows CredRead 1312 (logon session yok) açılışta
    çökertti; hata keyring'in kendi hata sınıfı değildi."""
    class WinError(Exception):
        pass

    class Broken:
        calls = 0

        def get_password(self, *a):
            Broken.calls += 1
            raise WinError(1312, "CredRead", "A specified logon session does not exist.")

        set_password = delete_password = get_password

    monkeypatch.setattr(keystore, "_unavailable", None)
    real = keystore._keyring
    monkeypatch.setattr(keystore, "_keyring", lambda: None if keystore._unavailable else Broken())
    monkeypatch.delenv("PCB_ANALYZER_API_KEY_MODEL2", raising=False)
    assert keystore.get_api_key("model2") == (None, "none")
    assert "1312" in keystore.keyring_unavailable()
    assert keystore.set_api_key("model2", "oturum") == "session"      # depo bir daha denenmez
    assert keystore.get_api_key("model2") == ("oturum", "session")
    assert Broken.calls == 1
    keystore.delete_api_key("model2")
    monkeypatch.setattr(keystore, "_keyring", real)


def test_user_board_prefixes_and_saved_default_upgrade(tmp_path, monkeypatch):
    """Kullanıcının kartları (2026-11-15): T101/T11 test noktası, FP fiducial, IND bobin, ZD zener diyot.
    Kayıtlı ayardaki önek listesi eski varsayılanla aynıysa yeni varsayılana yükseltilir."""
    from types import SimpleNamespace as N
    from pcb_analyzer.config import Patterns, _upgrade_default_patterns
    from pcb_analyzer.netlist.classify import classify_component

    def cat(ref, typ=None):
        comp = N(refdes=ref, type=typ, description=None, mpn=None, category_hint=None, populated=True,
                 pins=[N(pin="1", net="A"), N(pin="2", net="B")])
        return classify_component(comp, Patterns(), False).category
    assert [cat(r) for r in ("T101", "T11", "FP1", "IND4", "ZD2", "D9")] == \
        ["test_point", "test_point", "discrete", "passive", "passive", "passive"]
    assert cat("T3", "Transformer") == "passive"          # türü olan T parçası türünden sınıflanır
    old = Patterns()
    old.passive_prefixes = ["R", "C", "L", "FB", "D", "TP", "J"]
    old.test_point_prefixes = ["TP"]
    _upgrade_default_patterns(old)
    assert "ZD" in old.passive_prefixes and "T" in old.test_point_prefixes
    edited = Patterns()
    edited.test_point_prefixes = ["TP", "TST"]                 # kullanıcının değiştirdiği listeye dokunulmaz
    _upgrade_default_patterns(edited)
    assert edited.test_point_prefixes == ["TP", "TST"]


def test_k_and_kn_prefixes_are_connectors():
    """Kullanıcının kartları (2026-11-15): K ve KN konnektördür; türü "Relay" yazan K parçası röledir.
    Eski varsayılan konnektör/ayrık önek listeleri yeni varsayılana yükseltilir."""
    from types import SimpleNamespace as N
    from pcb_analyzer.config import Patterns, _upgrade_default_patterns
    from pcb_analyzer.netlist.classify import classify_component

    def cat(ref, typ=None):
        comp = N(refdes=ref, type=typ, description=None, mpn=None, category_hint=None, populated=True,
                 pins=[N(pin="1", net="A"), N(pin="2", net="B")])
        return classify_component(comp, Patterns(), False).category
    assert [cat(r) for r in ("K1", "KN12", "RLY1")] == ["connector", "connector", "discrete"]
    assert cat("K5", "Relay") == "discrete"
    old = Patterns()
    old.connector_prefixes = ["J", "P", "CN"]
    old.discrete_prefixes = ["Q", "Y", "F", "K", "LED", "RN", "RA", "SW", "S", "JP", "BT", "MH", "H", "FID", "FP",
                             "RV"]
    _upgrade_default_patterns(old)
    assert {"K", "KN"} <= set(old.connector_prefixes) and "K" not in old.discrete_prefixes


def test_keystore_encrypted_file_when_keyring_missing(monkeypatch, tmp_path):
    """Anahtar deposu yoksa anahtar DPAPI ile şifreli dosyaya yazılır ve sonraki açılışta okunur (2026-12-22);
    dosyada düz metin yoktur."""
    monkeypatch.setenv("PCB_ANALYZER_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(keystore, "_keyring", lambda: None)
    monkeypatch.delenv(keystore.env_var_name("model1"), raising=False)
    monkeypatch.setattr(keystore, "_protect", lambda b: b"ENC" + b[::-1])
    monkeypatch.setattr(keystore, "_unprotect", lambda b: b[3:][::-1] if b.startswith(b"ENC") else None)
    assert keystore.set_api_key("model1", "gizli-anahtar") == "file"
    keystore._session_keys.clear()                                   # uygulama yeniden açıldı
    assert keystore.get_api_key("model1") == ("gizli-anahtar", "file")
    assert "gizli-anahtar" not in (tmp_path / keystore.KEY_FILE_NAME).read_text()
    keystore.delete_api_key("model1")
    assert keystore.get_api_key("model1") == (None, "none")
    assert not (tmp_path / keystore.KEY_FILE_NAME).exists()
    monkeypatch.setattr(keystore, "_protect", lambda b: None)        # DPAPI yoksa oturum belleği
    assert keystore.set_api_key("model1", "x") == "session"
    keystore.delete_api_key("model1")


def test_key_survives_forgetful_keyring(monkeypatch, tmp_path):
    """Kullanıcı bildirimi, 2026-12-30: depo anahtarı kabul edip sonra unutuyordu; şifreli dosyadaki kopya kalır."""
    class Forgetful(dict):
        def set_password(self, s, u, p):
            self[u] = p

        def get_password(self, s, u):
            return self.get(u)

        def delete_password(self, s, u):
            self.pop(u, None)

    kr = Forgetful()
    monkeypatch.setenv("PCB_ANALYZER_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv(keystore.env_var_name("model1"), raising=False)
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    assert keystore.set_api_key("model1", "eski") == "keyring"          # DPAPI yoksa yalnız depo
    monkeypatch.setattr(keystore, "_protect", lambda b: b"ENC" + b[::-1])
    monkeypatch.setattr(keystore, "_unprotect", lambda b: b[3:][::-1])
    assert keystore.set_api_key("model1", "yeni") == "file" and kr["model1"] == "yeni"
    kr.clear()
    assert keystore.get_api_key("model1") == ("yeni", "file")
    monkeypatch.setattr(keystore, "_unprotect", lambda b: None)         # başka bilgisayar
    assert keystore.get_api_key("model1") == (None, "none") and keystore.saved_key_unreadable("model1")
    keystore.delete_api_key("model1")
    assert not keystore.saved_key_unreadable("model1")
