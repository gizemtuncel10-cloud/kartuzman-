"""Arayüz duman testi: pencereler ekransız (offscreen) kurulur ve temel etkileşimler denenir."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from pcb_analyzer import keystore  # noqa: E402
from pcb_analyzer.config import AppConfig, load_config  # noqa: E402
from pcb_analyzer.ui.main_window import STEP_TITLES, MainWindow  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setenv("PCB_ANALYZER_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(keystore, "_keyring", lambda: (None, Exception))
    keystore._session_keys.clear()
    w = MainWindow(AppConfig())
    yield w
    w.close()


def test_navigation_through_all_steps(window):
    assert window.stack.count() == len(STEP_TITLES)
    assert not window.back_button.isEnabled()
    for i in range(1, len(STEP_TITLES)):
        window.next_button.click()
        assert window.stack.currentIndex() == i
    assert not window.next_button.isEnabled()
    window.go_to(0)
    assert window.stack.currentIndex() == 0


def test_settings_save_persists_and_stores_key_outside_file(window, tmp_path):
    page = window.settings_page
    form = page.model_forms["model2"]
    form.api_url.setText("https://ic-sunucu/v1")
    form.api_key.setText("cok-gizli-anahtar")
    page.model_forms["model3"].enabled.setChecked(False)
    page.rail_ic_count.setValue(4)
    assert page.save()

    text = (tmp_path / "settings.json").read_text(encoding="utf-8")
    assert "cok-gizli-anahtar" not in text
    assert form.api_key.text() == ""
    assert keystore.get_api_key("model2") == ("cok-gizli-anahtar", "session")

    saved = load_config()
    assert saved.model("model2").api_url == "https://ic-sunucu/v1"
    assert saved.thresholds.rail_ic_count == 4
    # Çalıştırma ekranı devre dışı modeli seçemez -> 2 model modu
    assert window.run_page.selected_models() == ["model1", "model2"]
    assert "2 model" in window.run_page.mode_label.text()


def test_settings_rejects_invalid_regex(window, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: None)
    page = window.settings_page
    page.pattern_edits["ground"].setPlainText("GND\nGND(")
    assert not page.save()
    assert "GND(" not in window.config.patterns.ground


def test_block_budget_uses_smallest_enabled_window(window):
    window.config.model("model1").context_window = 256_000
    window.config.model("model2").context_window = 64_000
    window.config.model("model2").input_budget_ratio = 0.5
    window.blocks_page.refresh_budget()
    assert window.blocks_page.block_budget.text() == "32.000 token"
