"""Arayüz duman testi: pencereler ekransız (offscreen) kurulur ve temel etkileşimler denenir."""
import os
from outfiles import merged as merged_path, model_json, named  # noqa: F401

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
    monkeypatch.setattr(keystore, "_keyring", lambda: None)
    keystore._session_keys.clear()
    cfg = AppConfig()
    cfg.thresholds.make_test_plan = True        # sonuç ekranının plan sekmesi de sınanır
    cfg.thresholds.local_rail_max = 0         # eski blok yapısını sınayan testler (yerel ray ayrı testte)
    cfg.thresholds.dnp_without_part_number = False   # sentetik kartlarda part_number yok
    from pcb_analyzer.question_sheet import template_rows
    cfg.design_review.question_list = template_rows()   # tasarım kontrolü Excel listesiyle (2026-12-08)
    cfg.netlist_source = "file"           # mevcut testler hazır netlist.json ile (üretim ayrı testte)
    w = MainWindow(cfg)
    yield w
    w.run_page.unschedule(None)        # başarısız testte açık kalan zamanlama kapanışta onay penceresi açmasın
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
    form.model_name.setText("m2")
    form.user_name.setText("ad.soyad")
    page.model_forms["model1"].api_url.setText("https://ic-sunucu/v1")
    page.model_forms["model1"].model_name.setText("m1")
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
    assert saved.model("model2").user_name == "ad.soyad"                 # yalnız saklanır (2026-12-22)
    from PySide6.QtWidgets import QFormLayout
    lay = form.api_url.parentWidget().layout()
    labels = [lay.itemAt(r, QFormLayout.ItemRole.LabelRole).widget().text() for r in range(lay.rowCount())
              if lay.itemAt(r, QFormLayout.ItemRole.LabelRole) is not None and lay.itemAt(r, QFormLayout.ItemRole.LabelRole).widget()]
    order = [lb for lb in labels if lb in ("API URL", "Model adı", "Kullanıcı adı", "API anahtarı")]
    assert order == ["API URL", "Model adı", "Kullanıcı adı", "API anahtarı"]
    assert saved.thresholds.rail_ic_count == 4
    # Çalıştırma ekranı devre dışı veya adresi olmayan modeli seçemez -> 2 model modu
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
    assert window.blocks_page.block_budget.text().startswith("29.000 token girdi; cevap ≤ ")   # 32.000 - istem payı


def _wait_for_tasks(app):
    import time
    from PySide6.QtCore import QThreadPool
    from pcb_analyzer.ui.workers import _RUNNING
    QThreadPool.globalInstance().waitForDone(10_000)
    for _ in range(5):
        app.processEvents()
    deadline = time.monotonic() + 10      # bitiş bildirimleri (kuyruklu sinyaller) de işlensin
    while _RUNNING and time.monotonic() < deadline:
        QThreadPool.globalInstance().waitForDone(100)
        app.processEvents()


def test_input_page_loads_small_board_in_background(window, app):
    from pathlib import Path
    small = Path(__file__).parent / "fixtures" / "small_board"
    page = window.input_page
    page.netlist_path.setText(str(small / "synthetic_board.json"))
    page.datasheet_dir.setText(str(small / "datasheets"))
    page.start_load()
    _wait_for_tasks(app)

    assert window.state.board is not None
    assert page.component_count.text() == "44"
    assert page.missing_count.text() == "1"
    assert page.missing_table.rowCount() == 3                 # datasheet'siz U6 + türü eksik J1, J2
    assert page.missing_table.item(0, 1).text() == "U6"      # entegreler önce
    assert page.parts_table.rowCount() == 44
    assert page.untyped_count.text().startswith("3")          # U6, J1, J2
    sources = {page.parts_table.item(r, 0).text(): page.parts_table.item(r, 3).text() for r in range(44)}
    assert sources["U1"] == "datasheet" and sources["C1"] == "netlist" and sources["U6"] == "bilinmiyor"
    assert page.load_button.isEnabled()
    # Önek eşleşmesi listenin başında, "kontrol edin" notuyla.
    assert page.match_table.item(0, 0).text() == "U4"
    assert "kontrol" in page.match_table.item(0, 3).text()


def test_input_page_reports_bad_file(window, app, tmp_path):
    bad = tmp_path / "bozuk.json"
    bad.write_text("{", encoding="utf-8")
    page = window.input_page
    page.netlist_path.setText(str(bad))
    page.datasheet_dir.setText("")
    page.start_load()
    _wait_for_tasks(app)
    assert window.state.board is None
    assert "Yüklenemedi" in page.load_status.text()


def _load_small(window, app):
    from pathlib import Path
    small = Path(__file__).parent / "fixtures" / "small_board"
    page = window.input_page
    page.netlist_path.setText(str(small / "synthetic_board.json"))
    page.datasheet_dir.setText(str(small / "datasheets"))
    page.start_load()
    _wait_for_tasks(app)


def test_rails_page_detects_edits_and_confirms(window, app):
    page = window.rails_page
    assert not page.confirm.isEnabled()          # netlist yokken
    _load_small(window, app)
    assert page.confirm.isEnabled()
    nets = [c.net for c in page.table.candidates()]
    assert set(nets) >= {"GND", "+5V", "-5V", "VREF"}
    assert "uyarı" in page.info.text()

    page.table.set_checked("VREF", True)
    page.table.set_kind("VREF", "positive_supply")
    page.table.set_voltage_text("VREF", "2,5")
    assert window.state.verified_rails is None
    assert page.confirm_rails()

    rails = {r["net"]: r for r in window.state.verified_rails}
    assert rails["VREF"]["nominal_voltage"] == 2.5 and rails["VREF"]["user_changed"]
    assert rails["GND"]["type"] == "ground"
    assert any("VREF" in e.describe() for e in window.state.rail_edits)
    assert "onaylandı" in page.status.text()

    # Onaydan sonra değişiklik onayı düşürür.
    page.table.set_checked("+5V", False)
    assert window.state.verified_rails is None


def test_rails_page_model_suggestions(window, app):
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    page = window.rails_page
    assert not page.ai_button.isEnabled()                          # netlist yok
    _load_small(window, app)
    page.table.set_checked("+5V", False)                           # kullanıcı değişikliği korunmalı
    with MockLLMServer(responder=responder) as srv:
        m = window.config.models[0]
        m.api_url, m.model_name, m.max_retries = srv.url, "good", 0
        page.refresh_models()
        assert page.ai_button.isEnabled() and page.ask_model()
        assert not page.ai_button.isEnabled()
        _wait_for_tasks(app)
    rows = {c.net: c for c in page.table.candidates()}
    assert not rows["CTRL_B"].checked and rows["CTRL_B"].kind == "negative_supply" and rows["CTRL_B"].detected_by == ["model"]
    assert "model" in rows["VREF"].detected_by and not rows["+5V"].checked
    assert "2 net önerdi (1 yeni, 1 listede vardı)" in page.ai_status.text()
    assert "N$2" not in rows and "Otomatik adlı" in page.ai_status.text()
    row = [c.net for c in page.table.candidates()].index("CTRL_B")
    from pcb_analyzer.ui.pages.rails_page import COL_WARN
    assert "şarj pompası" in page.table.item(row, COL_WARN).text()
    page.table.set_checked("CTRL_B", True)
    assert page.confirm_rails()
    rails = {r["net"]: r for r in window.state.verified_rails}
    assert rails["CTRL_B"]["detected_by"] == ["model"] and "model_note" in rails["CTRL_B"]
    assert {e.describe() for e in window.state.rail_edits} >= {"CTRL_B: onay işaretsiz -> işaretli"}
    assert page.ai_button.isEnabled()


def test_rails_page_rejects_bad_voltage(window, app, monkeypatch):
    monkeypatch.setattr(QtWidgets.QMessageBox, "warning", lambda *a, **k: None)
    _load_small(window, app)
    page = window.rails_page
    page.table.set_voltage_text("+5V", "beş")
    assert not page.confirm_rails()
    assert window.state.verified_rails is None


def test_blocks_page_after_rail_confirmation(window, app):
    page = window.blocks_page
    _load_small(window, app)
    assert "rayları onaylayın" in page.info.text()
    assert page.tree.topLevelItemCount() == 0
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    assert page.tree.topLevelItemCount() == 3
    assert window.state.blocks is not None
    first = page.tree.topLevelItem(0)
    assert first.text(0).startswith("B01") and first.text(1) == "Güç"
    assert "bütçe içinde" in page.info.text()
    page.tree.setCurrentItem(page.tree.topLevelItem(1))
    assert "U3" in page.detail.toPlainText()
    # Ray onayı düşünce bloklar temizlenir.
    window.rails_page.table.set_checked("+5V", False)
    _wait_for_tasks(app)
    assert page.tree.topLevelItemCount() == 0 and window.state.blocks is None


def test_blocks_page_lists_discrepancies(window, app):
    page = window.blocks_page
    _load_small(window, app)
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    assert len(window.state.discrepancies) == 6
    assert page.tabs.tabText(1) == "Uyumsuzluklar (6)"
    assert page.disc_table.rowCount() == 6
    assert page.disc_table.item(0, 0).text() == "D001"
    refs = {page.disc_table.item(r, 2).text() for r in range(6)}
    assert refs == {"U4", "U6"}
    analog = next(i for i in range(page.tree.topLevelItemCount()) if "U3" in page.tree.topLevelItem(i).text(0))
    assert page.tree.topLevelItem(analog).text(5) == "5"
    page.tree.setCurrentItem(page.tree.topLevelItem(analog))
    assert "Besleme polaritesi" in page.detail.toPlainText()


def test_connection_test_button_success_and_failure(window, app):
    from mock_llm_server import MockLLMServer
    form = window.settings_page.model_forms["model1"]
    with MockLLMServer(required_key="dogru") as srv:
        form.api_url.setText(srv.url)
        form.model_name.setText("good")
        form.api_key.setText("dogru")
        form.run_connection_test()
        _wait_for_tasks(app)
        assert "Bağlantı başarılı" in form.test_result.text()
        assert "120 girdi" in form.test_result.text()
        assert form.api_key.text() == "" and keystore.get_api_key("model1")[0] == "dogru"   # Kaydet beklenmeden
        form.api_key.setText("yanlis")
        form.run_connection_test()
        _wait_for_tasks(app)
        assert "Bağlantı başarısız" in form.test_result.text() and "Yetki" in form.test_result.text()
        assert keystore.get_api_key("model1")[0] == "dogru"          # çalışmayan anahtar saklanmaz
    assert form.test_button.isEnabled()


def test_type_inference_button(window, app):
    """Yapay zekâ önerileri hemen uygulanmaz; kullanıcı işaretler, yazar ve 'Seçilenleri uygula' der."""
    import json
    from mock_llm_server import MockLLMServer
    from PySide6.QtCore import Qt
    from pcb_analyzer.ui.pages.input_page import TC_APPLY, TC_SUGGEST, TC_TYPE

    def responder(messages, model):
        parts = json.loads(messages[1]["content"])["parts"]
        return {"types": [{"refdes": p["refdes"], "type": "Connector" if p["refdes"].startswith("J") else "Unknown",
                           "confidence": "high", "reason": "açıklamada HEADER"} for p in parts]}

    with MockLLMServer(responder=responder) as srv:
        m = window.config.model("model2")
        m.api_url, m.model_name = srv.url, "good"
        window.input_page.refresh_models()
        _load_small(window, app)
        page = window.input_page
        assert page.infer_types.isEnabled() and "(3)" in page.infer_types.text()
        page.infer_model.setCurrentIndex(page.infer_model.findData("model2"))
        page.start_type_inference()
        _wait_for_tasks(app)
        sent = json.loads(srv.requests[-1]["body"]["messages"][1]["content"])
        assert sent["reference_field"] == "description" and "description" in srv.requests[-1]["body"]["messages"][0]["content"]
    assert "2 parça için tür önerildi" in page.load_status.text()
    board = window.state.board
    assert board.netlist.components["J1"].type_source is None          # henüz uygulanmadı
    rows = page._type_rows
    assert set(rows) == {"U6", "J1", "J2"}
    j1 = rows.index("J1")
    assert page.missing_table.item(j1, TC_SUGGEST).text().startswith("Connector [konnektör] (yüksek)")
    assert not page.apply_types_button.isEnabled()
    assert page.select_all_type_rows() == 2   # yalnız öneri gelenler
    j2 = rows.index("J2")
    page.missing_table.item(j2, TC_APPLY).setCheckState(Qt.Unchecked)    # beğenmediğini çıkarır
    page._update_type_buttons()
    assert "(1)" in page.apply_types_button.text()
    page.clear_type_rows()
    assert not page.apply_types_button.isEnabled()
    page.mark_suggestions()                                             # J1, J2 işaretlenir
    u6 = rows.index("U6")
    page.missing_table.cellWidget(u6, TC_TYPE).setCurrentText("kondansatör")   # kullanıcı yazar
    assert page.missing_table.item(u6, TC_APPLY).checkState() == Qt.Checked
    assert "(3)" in page.apply_types_button.text()
    assert page.apply_selected_types() == 3
    comps = board.netlist.components
    assert comps["J1"].type == "Connector" and comps["J1"].type_source in ("model", "description")
    assert (comps["U6"].type, comps["U6"].type_source) == ("Capacitor", "user")
    assert board.category("U6") == "passive" and "U6" not in board.missing_ics()
    assert page.untyped_count.text().startswith("0") and page.missing_table.rowCount() == 0
    assert "3 parçanın türü uygulandı" in page.type_status.text()
    # Uygulamadan sonra kalan satırlar elle işaretlenince düğme yeniden etkin olur.
    board.netlist.components["J1"].type = None
    board.netlist.components["J1"].type_source = None
    page.show_board(board)
    assert page.missing_table.rowCount() == 1 and not page.apply_types_button.isEnabled()
    page.missing_table.item(0, TC_APPLY).setCheckState(Qt.Checked)        # kullanıcı tıklar
    assert page.apply_types_button.isEnabled() and "(1)" in page.apply_types_button.text()


def test_parts_table_class_and_type_edit(window, app):
    """Tüm parçalar tablosunda sınıf ve tür değiştirilir; değişiklik 'Değişiklikleri uygula' ile uygulanır."""
    from PySide6.QtCore import Qt
    from pcb_analyzer.ui.pages.input_page import AUTO_CLASS, PC_CLASS, PC_REF, PC_TYPE
    _load_small(window, app)
    page, board = window.input_page, window.state.board
    assert not page.apply_parts_button.isEnabled()
    res = next(r for r in board.netlist.components if board.category(r) == "passive" and r.startswith("R"))
    page.set_part_edit("U6", category="passive")
    page.set_part_edit(res, type_name="kondansatör")
    assert "(2)" in page.apply_parts_button.text()
    assert board.category("U6") == "ic"                                   # henüz uygulanmadı
    page.parts_filter.setText("U6")
    visible = [page.parts_table.item(r, PC_REF).text() for r in range(page.parts_table.rowCount())
               if not page.parts_table.isRowHidden(r)]
    assert visible == ["U6"]
    assert page.apply_part_edits() == 2
    comps = board.netlist.components
    assert board.category("U6") == "passive" and comps["U6"].category_user == "passive"
    assert "U6" not in board.missing_ics() and board.classes["U6"].reason == "kullanıcı seçti"
    assert (comps[res].type, comps[res].type_source) == ("Capacitor", "user")
    assert not page.apply_parts_button.isEnabled() and "2 parça güncellendi" in page.parts_status.text()
    row = next(r for r in range(page.parts_table.rowCount()) if page.parts_table.item(r, PC_REF).text() == "U6")
    assert page.parts_table.item(row, PC_CLASS).text() == "Pasif (elle)"
    assert page.parts_table.item(row, PC_TYPE).flags() & Qt.ItemIsEditable
    page.set_part_edit("U6", category="auto")                              # otomatiğe dön
    page.parts_table.item(row, PC_CLASS).setText(AUTO_CLASS)
    page.apply_part_edits()
    assert board.category("U6") == "ic" and comps["U6"].category_user is None
    page.set_part_edit("U6", category="connector")
    page.discard_part_edits()
    assert board.category("U6") == "ic" and not page.apply_parts_button.isEnabled()


def test_run_page_runs_production_with_mock(window, app, tmp_path):
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    with MockLLMServer(responder=responder) as srv:
        for m in window.config.models:
            m.api_url, m.model_name, m.max_retries = srv.url, "good", 0
        window.input_page.output_dir.setText(str(tmp_path))
        page = window.run_page
        page.refresh_models()
        assert not page.start_button.isEnabled()
        _load_small(window, app)
        window.rails_page.confirm_rails()
        _wait_for_tasks(app)
        page.refresh_models()
        page.model_checks["model3"].setChecked(False)
        assert page.start_button.isEnabled() and "3 blok × 2 model" in page.plan_label.text()
        finished = []
        window.state.production_finished.connect(lambda: finished.append(1))
        assert page.start()
        _wait_for_tasks(app)
    assert finished and window.state.production["model_ids"] == ["model1", "model2"]
    assert model_json(tmp_path, "model1").exists() and not model_json(tmp_path, "model3").exists()
    assert page.model_bars["model1"].value() == 3 and page.model_bars["model1"].format() == "hakem %v / %m"
    assert page.token_table.item(0, 4).text() == "7"          # 3 blok + özet + 3 hakem çağrısı
    log_text = page.log_view.toPlainText()
    assert model_json(tmp_path, "model1").name in log_text and named(tmp_path, "scoring_log.md").name in log_text
    assert named(tmp_path, "scoring_log.json").exists()
    assert window.state.production["score"].mode == "2_models"
    results = window.results_page
    assert results.score_table.rowCount() == 3
    assert results.overall_winner.text().startswith("model1")
    assert "Karar" in results.log_browser.toPlainText()
    assert merged_path(tmp_path).exists()
    assert "Yönetici özeti" in results.summary_browser.toPlainText()
    assert results.plan_table.rowCount() > 5 and results.plan_table.item(0, 1).text() == "Besleme"
    assert named(tmp_path, "test_plan.xlsx").exists() and named(tmp_path, "test_plan.csv").exists()
    assert "Tamamlandı" in page.stage_label.text()
    # Özeti başka modele yeniden yazdır.
    with MockLLMServer(responder=responder) as srv2:
        for m in window.config.models:
            m.api_url = srv2.url
        results.writer_combo.setCurrentIndex(results.writer_combo.findData("model2"))
        results.rewrite_summary()
        _wait_for_tasks(app)
    assert window.state.production["final"]["writer"] == "model2"
    assert "Yazan:** model2" in results.summary_browser.toMarkdown() or "model2" in results.summary_browser.toPlainText()
    # Dışa aktarma (bloklara bölerek) ve çalışma kayıtlarını silme.
    copied = results.export(target=str(tmp_path / "paylas"), split=True)
    assert (tmp_path / "paylas" / "merged_blocks" / "index.json") in copied
    assert "dışa aktarıldı" in results.action_status.text()
    assert results.export(target=str(tmp_path), split=False) == []          # kaynakla aynı klasör
    assert "Dışa aktarılamadı" in results.action_status.text()
    assert results.clear_run_cache(confirm=False) > 0
    assert not (tmp_path / ".pcb_run").exists() and merged_path(tmp_path).exists()
    # Soru-cevap: analiz bitince kendiliğinden yüklenir.
    chat = window.chat_page
    assert chat.session is not None and "datasheet'ler dahil" in chat.source_label.text()
    with MockLLMServer(responder=responder) as srv3:
        for m in window.config.models:
            m.api_url = srv3.url
        assert chat.ask("U4 nereye bağlı?")
        assert not chat.ask_button.isEnabled()                    # cevap beklenirken
        _wait_for_tasks(app)
        assert chat.ask("Peki görevi ne?")
        _wait_for_tasks(app)
    text = chat.view.toPlainText()
    assert "U4.4 -> -5V" in text and "önceki sorudan devam" in text
    assert "Cevaplandı" in chat.status.text() and chat.ask_button.isEnabled()
    saved = chat.save_transcript(str(tmp_path / "sohbet.md"))
    assert saved.read_text(encoding="utf-8").count("**Soru:**") == 2
    chat.clear()
    assert chat.session.turns == [] and not chat.save_button.isEnabled()
    assert chat.open_file(str(named(tmp_path, "scoring_log.json"))) is False and "Açılamadı" in chat.status.text()
    assert chat.open_file(str(model_json(tmp_path, "model2"))) and model_json(tmp_path, "model2").name in chat.source_label.text()
    # Tasarım kontrolü (7. ekran): analiz bitince yüklenir; bütün sorular modelle (Kod + model kaldırıldı).
    review = window.review_page
    assert review.doc is not None and merged_path(tmp_path).name in review.source_label.text()
    assert not review.save_button.isEnabled()
    assert not hasattr(review, "mode_combo") and review.model_combo.findData("__kod__") < 0
    with MockLLMServer(responder=responder) as srv4:
        for m in window.config.models:
            m.api_url = srv4.url
        review.refresh_models()
        assert review.start_button.isEnabled()
        assert review.start()
        assert review.stop_button.isEnabled() and not review.start_button.isEnabled()
        _wait_for_tasks(app)
    assert "Tamamlandı" in review.status.text(), review.status.text()
    assert review.result.calls > 0 and not any(a.status == "model_bekliyor" for a in review.result.answers)
    assert review.table.rowCount() == len(review.result.answers) + len(review.result.issues)
    for name in ("design_control.json", "design_control.md", "design_control.xlsx", "design_control.pdf"):
        assert named(tmp_path, name).name == merged_path(tmp_path).name.replace("merged_analiz.json", name)                     # PDF raporu kontrol bitince kendiliğinden
    assert "PDF raporu yazıldı" in review.status.text()
    assert all(a.source == "model" for a in review.result.answers) and review.result.issues
    q22 = next(a for a in review.result.answers if a.qid == "Q22")
    assert q22.status == "kismen" and any(f.source == "model" for f in q22.findings)
    review.filter_combo.setCurrentIndex(review.filter_combo.findData("kismen"))
    assert all(a.status == "kismen" for a in review._shown) and review.table.rowCount() == len(review._shown)
    review.table.setCurrentCell(0, 0)
    assert review._shown[0].qid in review.detail.toPlainText()
    assert review.save(str(tmp_path / "kontrol")) and named(tmp_path / "kontrol", "design_control.xlsx").exists()
    copied = results.export(target=str(tmp_path / "paylas2"), split=False)
    assert named(tmp_path / "paylas2", "design_control.md") in copied
    assert named(tmp_path / "paylas2", "design_control.pdf") in copied
    review.model_combo.clear()                                     # model yok: başlatılamaz
    assert not review.start_button.isEnabled()
    assert not review.start() and "Model yok" in review.status.text()
    review.refresh_models()


def test_review_starts_after_analysis(window, app, tmp_path):
    """Kullanıcı isteği (2026-12-28): Çalıştırma ekranındaki kutu işaretliyse şematik analiz bitince tam tasarım
    kontrolü kendiliğinden başlar; datasheet klasörü eşleştiriliyorsa eşleştirme bitince."""
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    from pcb_analyzer.question_sheet import template_rows
    from test_design_review import AllReviewer
    window.config.design_review.question_list = template_rows()
    review, page = window.review_page, window.run_page
    orig = review.start
    review.start = lambda client=None, **kw: orig(client=AllReviewer(), **kw)
    assert not page.auto_review_check.isChecked()
    page.auto_review_check.setChecked(True)
    assert window.config.design_review.start_after_analysis
    with MockLLMServer(responder=responder) as srv:
        for m in window.config.models:
            m.api_url, m.model_name, m.max_retries = srv.url, "good", 0
        window.input_page.output_dir.setText(str(tmp_path))
        _load_small(window, app)
        review.choose_datasheet_dir(window.input_page.datasheet_dir.text())
        window.rails_page.confirm_rails()
        _wait_for_tasks(app)
        page.refresh_models()
        page.model_checks["model3"].setChecked(False)
        assert page.start()
        _wait_for_tasks(app)
        _wait_for_tasks(app)
    assert "Tasarım kontrolü" in page.log_view.toPlainText()
    assert review.result is not None and review.result.answers
    assert not any(a.status == "model_bekliyor" for a in review.result.answers)
    assert named(tmp_path, "design_control.json").exists()
    # kutu kapalıyken başlamaz
    page.auto_review_check.setChecked(False)
    assert not window.config.design_review.start_after_analysis


def test_review_page_analysis_file_and_datasheets(window, app, tmp_path):
    """Kullanıcı kararı (2026-12-17): tasarım kontrolü yalnız analiz dosyasıyla, sonradan da çalışır; netlist
    seçilmez, datasheet klasörü analiz dosyasının MPN'leriyle eşleştirilir."""
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    from pcb_analyzer import cli
    from synthetic import small_board
    from test_end_to_end import config_for, write_board
    nl, ds = write_board(tmp_path / "in", small_board)
    with MockLLMServer(responder=responder) as srv:
        cli.run_all(nl, ds, tmp_path / "out", config_for(srv.url, ("good", "good", "good")), ["model1", "model2"],
                    log=lambda *_: None)
    review = window.review_page
    assert not hasattr(review, "netlist_button") and not hasattr(review, "choose_netlist")
    assert window.state.board is None and "Önce analiz dosyası" in review.board_label.text()
    assert not review.start_button.isEnabled()
    assert review.choose_datasheet_dir(str(ds)) and "analiz dosyası açılınca" in review.status.text()
    assert review.open_file(str(merged_path(tmp_path / "out")))
    assert not review.start_button.isEnabled()          # yüklenirken başlatılamaz
    _wait_for_tasks(app)
    assert review.active_board() is review.board and window.state.board is None   # uygulamanın kartı değişmez
    assert "eşleşti" in review.board_label.text() and review.board.matches
    from test_design_review import AllReviewer
    assert review.start(client=AllReviewer(), issues_only=True)      # yalnız uyumsuzluk (kullanıcı, 2026-12-16)
    _wait_for_tasks(app)
    assert review.result.answers == [] and any(i.source == "model" for i in review.result.issues)
    assert review.start(client=AllReviewer())
    _wait_for_tasks(app)
    assert review.result.answers and not any(a.status == "model_bekliyor" for a in review.result.answers)


def test_chat_page_without_analysis(window, app):
    chat = window.chat_page
    assert chat.session is None and not chat.ask_button.isEnabled()
    assert "Analiz dosyası aç" in chat.view.toPlainText()
    assert chat.ask("U1?") is False


def test_chat_page_reports_failure_and_keeps_question(window, app, tmp_path):
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    from pathlib import Path
    from pcb_analyzer import cli
    from synthetic import small_board
    from test_end_to_end import config_for, write_board
    nl, ds = write_board(tmp_path / "in", small_board)
    with MockLLMServer(responder=responder) as srv:
        cli.run_all(nl, ds, tmp_path / "out", config_for(srv.url), ["model1", "model2"], log=lambda *_: None)
    m = window.config.models[0]
    m.api_url, m.model_name, m.max_retries, m.timeout_s = "http://127.0.0.1:9", "x", 0, 10
    chat = window.chat_page
    chat.refresh_models()
    assert chat.open_file(str(merged_path(tmp_path / "out")))
    assert "datasheet'siz" in chat.source_label.text()           # netlist yüklenmedi
    assert chat.ask("U4 nedir?")
    _wait_for_tasks(app)
    assert "Cevap alınamadı" in chat.status.text() and chat.input.text() == "U4 nedir?"
    assert chat.session.turns == []
    # "Sor" düğmesi: Qt clicked(False) gönderir, soru sanılmamalı (kullanıcı bildirimi 2026-11-10:
    # "'bool' object has no attribute 'strip'").
    chat.status.setText("")
    assert chat.ask_button.isEnabled()
    chat.ask_button.click()
    assert chat.status.text() == "Model cevaplıyor…"
    _wait_for_tasks(app)
    assert "Cevap alınamadı" in chat.status.text() and chat.input.text() == "U4 nedir?"
    chat.input.returnPressed.emit()
    _wait_for_tasks(app)
    assert "Cevap alınamadı" in chat.status.text() and chat.input.text() == "U4 nedir?"


def test_run_page_finish_with_one_completed_model(window, app, tmp_path):
    """Bitenlerle bitir: model1 bittiğinde model2 (yavaş) durdurulur; model1.json ve test planı yazılır."""
    import time
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    with MockLLMServer(responder=responder, slow_seconds=0.5) as srv:
        for m, name in zip(window.config.models, ("good", "slow", "good")):
            m.api_url, m.model_name, m.max_retries, m.timeout_s = srv.url, name, 0, 10
        window.input_page.output_dir.setText(str(tmp_path))
        page = window.run_page
        _load_small(window, app)
        window.rails_page.confirm_rails()
        _wait_for_tasks(app)
        page.refresh_models()
        page.model_checks["model3"].setChecked(False)
        assert page.start()
        deadline = time.time() + 30
        while "model1" not in page._finished_models and time.time() < deadline:
            app.processEvents()
            time.sleep(0.02)
        assert page.finish_button.isEnabled()
        assert page.finish_early(confirm=False)
        _wait_for_tasks(app)
    prod = window.state.production
    assert prod["single"] == "model1" and prod["final"] is None
    assert model_json(tmp_path, "model1").exists() and named(tmp_path, "test_plan.xlsx").exists()
    assert "Bitenlerle bitirildi" in page.stage_label.text()
    assert window.results_page.plan_table.rowCount() > 0
    assert "tek model" in window.chat_page.source_label.text()


def test_blocks_page_review_and_manual_edits(window, app):
    """Yapay zekâ önerileri işaretlenince uygulanır; parça taşıma, ad değiştirme ve geri alma."""
    from mock_llm_server import MockLLMServer
    from PySide6.QtCore import Qt
    page = window.blocks_page
    _load_small(window, app)
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    ids = [b.block_id for b in window.state.blocks.blocks]
    u3_block = window.state.blocks.block_of["U3"]

    def responder(messages, model):
        return {"broken_context": [{"blocks": ids[1:3], "nets": ["VREF"], "note": "kanal bölünmüş"}],
                "suggestions": [{"op": "rename", "block": u3_block, "name": "TIA ölçüm kanalı",
                                 "reason": "U3 transempedans", "confidence": "high"},
                                {"op": "move", "refdes": "U999", "to": ids[0]}]}

    with MockLLMServer(responder=responder) as srv:
        m = window.config.model("model1")
        m.api_url, m.model_name, m.max_retries = srv.url, "good", 0
        page.refresh_models()
        page.review_model.setCurrentIndex(page.review_model.findData("model1"))
        assert page.review_button.isEnabled()
        page.start_review()
        _wait_for_tasks(app)
    texts = [page.suggestion_list.item(i).text() for i in range(page.suggestion_list.count())]
    assert texts[0].startswith("⚠ Kopan bağlam") and texts[2].startswith("✗")
    # Düğme listenin üstüne binmez (alçak pencerede panel kaydırılır, öğeler sıkıştırılmaz).
    from PySide6.QtCore import QPoint
    window.setMaximumHeight(700)
    window.resize(1200, 700)
    window.stack.setCurrentWidget(page)
    window.show()
    app.processEvents()
    lst, btn = page.suggestion_list, page.apply_suggestions_button
    assert lst.mapTo(window, QPoint(0, lst.height())).y() <= btn.mapTo(window, QPoint(0, 0)).y()
    page.suggestion_list.item(1).setCheckState(Qt.Checked)
    assert page.apply_suggestions()
    named = next(b for b in window.state.blocks.blocks if "U3" in b.components)
    assert named.name == "TIA ölçüm kanalı" and len(window.state.block_edits) == 1
    # Elle: R7'yi yeni bloğa taşı.
    for i in range(page.tree.topLevelItemCount()):
        top = page.tree.topLevelItem(i)
        for j in range(top.childCount()):
            if top.child(j).text(0) == "R7":
                page.tree.setCurrentItem(top.child(j))
    page.rename_edit.setText("Kontrol girişi")
    assert page.move_selected(new=True)
    assert any(b.name == "Kontrol girişi" and b.components == ["R7"] for b in window.state.blocks.blocks)
    assert "1 düzenleme uygulandı" in page.edit_status.text() and len(window.state.block_edits) == 2
    # Yeniden hesaplamada düzenlemeler korunur; geri alınca kod blokları gelir.
    page.start_split()
    _wait_for_tasks(app)
    assert any(b.name == "Kontrol girişi" for b in window.state.blocks.blocks)
    page.undo_edits()
    assert not window.state.block_edits and not any(b.name == "Kontrol girişi" for b in window.state.blocks.blocks)


def test_blocks_page_merge_removes_selected_block(window, app):
    """Kullanıcı bildirimi (2026-11-15): seçili blok birleştirmede yok olunca ayrıntı paneli StopIteration
    veriyordu (bloklar yenilenmeden önce eski satır seçiliydi)."""
    page = window.blocks_page
    _load_small(window, app)
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    ids = [b.block_id for b in window.state.blocks.blocks]
    page.tree.setCurrentItem(page.tree.topLevelItem(0))                   # seçili blok birleşip yok olur
    page.target_block.setCurrentIndex(page.target_block.findData(ids[-1]))
    assert page.merge_selected()
    assert len(window.state.blocks.blocks) == len(ids) - 1
    assert page.tree.topLevelItemCount() == len(ids) - 1
    assert page.detail.toPlainText().startswith(window.state.blocks.blocks[0].block_id)
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QTreeWidgetItem
    stale = QTreeWidgetItem(["B999"])
    stale.setData(0, Qt.UserRole, "B999")                                  # artık olmayan blok
    page._show_detail(stale)
    assert page.detail.toPlainText() == ""


def test_blocks_page_saves_markdown(window, app, tmp_path):
    page = window.blocks_page
    _load_small(window, app)
    assert not page.save_md.isEnabled()
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    assert page.save_md.isEnabled()
    path = page.save_markdown(str(tmp_path / "bloklar"))
    files = sorted(p.name for p in (tmp_path / "bloklar").iterdir())
    assert files[0] == "00_ozet.md" and any(f.startswith("B02") for f in files)
    assert "ayrı .md dosyası olarak kaydedildi" in page.edit_status.text()


def test_run_page_single_model(window, app, tmp_path):
    """Tek model seçilebilir: üretim + test planı, çapraz skorlama ve birleştirme yok."""
    from fake_llm import responder
    from mock_llm_server import MockLLMServer
    with MockLLMServer(responder=responder) as srv:
        for m in window.config.models:
            m.api_url, m.model_name, m.max_retries = srv.url, "good", 0
        window.input_page.output_dir.setText(str(tmp_path))
        page = window.run_page
        _load_small(window, app)
        window.rails_page.confirm_rails()
        _wait_for_tasks(app)
        page.refresh_models()
        page.model_checks["model2"].setChecked(False)
        page.model_checks["model3"].setChecked(False)
        assert page.start_button.isEnabled() and "Mod: 1 model" in page.mode_label.text()
        page.model_checks["model1"].setChecked(False)
        assert not page.start_button.isEnabled() and "En az 1 model" in page.plan_label.text()
        page.model_checks["model1"].setChecked(True)
        assert page.start()
        _wait_for_tasks(app)
        judge_calls = [r for r in srv.requests if "candidates" in r["body"]["messages"][-1]["content"]]
    prod = window.state.production
    assert prod["single"] == "model1" and prod["single_reason"] == "selected" and prod["score"] is None
    assert model_json(tmp_path, "model1").exists() and not merged_path(tmp_path).exists()
    assert named(tmp_path, "test_plan.xlsx").exists() and (tmp_path / "bloklar" / "00_ozet.md").exists()
    assert not judge_calls
    assert "tek model: model1" in page.stage_label.text()
    assert window.results_page.comment.text().startswith("Tek model (model1) çalıştırıldı.")
    assert window.results_page.plan_table.rowCount() > 5


def test_rails_page_block_link_column(window, app):
    window.config.thresholds.local_rail_max = 3
    page = window.rails_page
    _load_small(window, app)
    page.refresh()
    assert page.table.link_state("-5V")            # şarj pompasının ürettiği, iki op-amp'i besleyen ray
    assert not page.table.link_state("GND")
    page.table.set_block_link("-5V", False)
    assert page.confirm_rails()
    rails = {r["net"]: r for r in window.state.verified_rails}
    assert rails["-5V"]["block_link"] is False and "block_link" not in rails["GND"]
    assert any("-5V" in e.describe() for e in window.state.rail_edits)


def test_run_page_scheduled_start(window, app, monkeypatch):
    """Kullanıcı isteği (2026-11-17): 'Başlat / devam et' süre sonra (3 saat) ya da belli saatte çalışsın.
    Gerçek üretim başlatılmaz (çalıştırma yolu diğer testlerde): zaman gelince start(restart=False) çağrılır."""
    from datetime import datetime, timedelta
    from PySide6.QtCore import QTime
    page = window.run_page
    now = datetime(2026, 11, 17, 10, 15)
    page.schedule_mode.setCurrentIndex(page.schedule_mode.findData("after"))
    page.schedule_time.setTime(QTime(3, 0))
    assert page.schedule_target(now) == datetime(2026, 11, 17, 13, 15)
    page.schedule_mode.setCurrentIndex(page.schedule_mode.findData("at"))
    page.schedule_time.setTime(QTime(9, 30))                               # geçmiş saat: ertesi gün
    assert page.schedule_target(now) == datetime(2026, 11, 18, 9, 30)
    page.schedule(datetime.now() + timedelta(hours=1, minutes=30))     # Windows saat çözünürlüğüne dayanıklı
    assert "kalan 1 sa " in page.schedule_label.text() and page.unschedule_button.isEnabled()
    assert "şu an başlatılamaz" in page.log_view.toPlainText()             # netlist yok: uyarılır
    page.unschedule()
    assert not page.unschedule_button.isEnabled() and page._scheduled_at is None
    calls = []
    monkeypatch.setattr(page, "start", lambda restart=False: calls.append(restart) or True)
    page.schedule(datetime.now() + timedelta(hours=1))
    page._schedule_tick()
    assert calls == []                                                     # henüz zamanı gelmedi
    page._scheduled_at = datetime.now() - timedelta(seconds=1)             # zaman geldi
    page._schedule_tick()
    assert calls == [False] and page._scheduled_at is None
    assert "Zamanlanan an geldi" in page.log_view.toPlainText()
    monkeypatch.undo()
    page.schedule(datetime.now() + timedelta(hours=1))
    assert not page.start()                                                # hazır değil ama zamanlama kalkar
    assert page._scheduled_at is None and "Elle başlatıldı" in page.log_view.toPlainText()


def test_run_page_refuses_unwritable_output_dir(window, app, tmp_path):
    """Kullanıcı bildirimi (2026-11-27): Masaüstü seçilince hiçbir dosya oluşmadı. Yazılamayan klasörde analiz
    başlamaz, neden günlükte ve Girdi ekranında Türkçe yazılır."""
    blocker = tmp_path / "dosya.txt"
    blocker.write_text("x", encoding="utf-8")
    bad = blocker / "cikti"                     # bir dosyanın altında klasör oluşturulamaz
    for m in window.config.models:
        m.api_url, m.model_name, m.max_retries = "http://127.0.0.1:9/v1", "good", 0
    window.input_page.output_dir.setText(str(bad))
    assert "Çıktı klasörüne yazılamıyor" in (window.input_page.check_output_dir() or "")
    assert "yazılamıyor" in window.input_page.load_status.text()
    _load_small(window, app)
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    page = window.run_page
    page.refresh_models()
    assert not page.start()
    assert "Çıktı klasörüne yazılamıyor" in page.log_view.toPlainText()
    assert "yazılamıyor" in page.stage_label.text()
    assert not bad.exists()


def test_buttons_do_not_pass_clicked_value_as_argument():
    """Qt'nin clicked(checked) değeri parametreli bir metoda doğrudan bağlanınca yol ya da onay sanılıyordu
    (kullanıcı bildirimi, 2026-11-27: "Dışa aktar…" → 'bool' yolu hatası; "Çalışma kayıtlarını sil" onay sormadan
    siliyordu; önceden "Sor" düğmesi). Parametreli metotlar lambda ile bağlanmalı."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src" / "pcb_analyzer" / "ui"
    bad = []
    for f in root.rglob("*.py"):
        s = f.read_text(encoding="utf-8")
        defs = {m.group(1): (m.group(2) or "") for m in re.finditer(r"def (\w+)\(self(?:, *([^)]*))?\)", s)}
        for m in re.finditer(r"\.(clicked|triggered)\.connect\(self\.(\w+)\)", s):
            if defs.get(m.group(2), "").strip():
                bad.append(f"{f.name}: {m.group(2)}")
    assert not bad, bad


def test_results_buttons_export_and_confirm(window, app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog, QMessageBox
    page = window.results_page
    src = tmp_path / "cikti"
    (src / ".pcb_run" / "abc").mkdir(parents=True)
    (src / ".pcb_run" / "abc" / "x.json").write_text("{}", encoding="utf-8")
    (src / "KART_m1_analiz.json").write_text('{"meta": {"model": {"id": "model1"}}}', encoding="utf-8")
    monkeypatch.setattr(page, "out_dir", lambda: src)
    for b in (page.clear_cache, page.export_button):
        b.setEnabled(True)
    asked = []
    monkeypatch.setattr(QMessageBox, "question", staticmethod(lambda *a, **k: (asked.append(a[1]), QMessageBox.No)[1]))
    page.clear_cache.click()
    assert asked and (src / ".pcb_run" / "abc" / "x.json").exists()      # onay soruldu, "Hayır" → silinmedi
    target = tmp_path / "hedef"
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *a, **k: str(target)))
    page.export_button.click()
    assert model_json(target, "model1").exists() and "dışa aktarıldı" in page.action_status.text()


def test_discrepancy_detail_and_row_cap(window, app):
    """Uzun uyumsuzluk açıklamaları (kullanıcı bildirimi, 2026-11-29): her uyumsuzluk tek satır,
    seçilen satırın bütün metni ayrıntı kutusunda."""
    from PySide6.QtWidgets import QTableWidgetItem
    page = window.blocks_page
    _load_small(window, app)
    window.rails_page.confirm_rails()
    _wait_for_tasks(app)
    long_text = "Uzun açıklama " * 200
    page.disc_table.setItem(0, 5, QTableWidgetItem(long_text))
    page._fit_disc_rows()
    one_line = page.disc_table.fontMetrics().lineSpacing() + 12
    assert all(page.disc_table.rowHeight(r) == one_line for r in range(page.disc_table.rowCount()))
    page.disc_table.setCurrentCell(0, 0)
    text = page.disc_detail.toPlainText()
    assert "D001" in text and long_text.strip()[:200] in text and "Netlist'te" in text


def test_wheel_does_not_change_combos_or_spins(window, app):
    """Kullanıcı isteği (2026-11-29): tekerlek kutuların değerini değiştirmez; tıklayıp seçmek değiştirir."""
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QComboBox, QSpinBox
    combo = QComboBox(window)
    combo.addItems(["a", "b", "c"])
    spin = QSpinBox(window)
    spin.setValue(5)
    for w in (combo, spin, window.run_page.schedule_time):
        before = w.currentIndex() if isinstance(w, QComboBox) else w.text()
        ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120), Qt.NoButton,
                         Qt.NoModifier, Qt.NoScrollPhase, False)
        app.sendEvent(w, ev)
        after = w.currentIndex() if isinstance(w, QComboBox) else w.text()
        assert before == after
    combo.setCurrentIndex(2)          # tıklayıp seçmek (programla) çalışır
    assert combo.currentText() == "c"
    assert window.run_page.schedule_time.time().toString("HH:mm") == "00:00"
    assert window.run_page.schedule_mode.currentData() == "after"


def test_rail_net_names_can_be_copied(window, app):
    """Kullanıcı isteği (2026-12-01): ray onayında net adları kopyalanabilir (Ctrl+C ve sağ tık)."""
    from PySide6.QtCore import QItemSelectionModel, Qt
    from PySide6.QtGui import QKeyEvent, QKeySequence
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication
    _load_small(window, app)
    table = window.rails_page.table
    nets = [c.net for c in table.candidates()]
    assert len(nets) >= 2
    table.clearSelection()
    sm = table.selectionModel()
    for r in (0, 1):
        sm.select(table.model().index(r, 1), QItemSelectionModel.Select | QItemSelectionModel.Rows)
    app.sendEvent(table, QKeyEvent(QEvent.KeyPress, Qt.Key_C, Qt.ControlModifier))
    assert QApplication.clipboard().text() == "\n".join(nets[:2])
    assert table.copy_nets([nets[0]]) == nets[0] and QApplication.clipboard().text() == nets[0]
    assert "(olası)" not in QApplication.clipboard().text()


def test_review_page_analysis_doc_all_questions_by_model(window, app, tmp_path):
    """Kullanıcı isteği (2026-12-07): tüm sorular modelle; soru-cevapta aç ve PDF raporu."""
    import json
    from pcb_analyzer import design_review as dr
    from pcb_analyzer.config import AppConfig
    from pcb_analyzer.loading import load_board
    from synthetic import small_board
    from test_design_review import AllReviewer
    from test_end_to_end import write_board
    nl, ds = write_board(tmp_path / "in", small_board)
    cfg = AppConfig()
    doc, _ = dr.board_document(load_board(nl, ds, cfg.patterns), cfg)
    analysis = tmp_path / "analiz" / "KART_m1_analiz.json"
    analysis.parent.mkdir()
    analysis.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    review = window.review_page
    assert not review.start_button.isEnabled()
    assert review.choose_datasheet_dir(str(ds)) and review.open_file(str(analysis))
    _wait_for_tasks(app)
    assert review.doc is not None and "eşleşti" in review.board_label.text()
    saved = window.config.design_review.question_list          # Excel listesi yoksa başlatılamaz
    window.config.design_review.question_list = []
    review.refresh_models()
    assert not review.start_button.isEnabled() and "Excel" in review.start_button.toolTip()
    assert not review.start(client=AllReviewer()) and "Soru listesi yok" in review.status.text()
    window.config.design_review.question_list = saved
    review.refresh_models()
    rev = AllReviewer()
    assert review.start(client=rev)
    _wait_for_tasks(app)
    res = review.result
    assert res is not None and rev.calls and all(a.source == "model" for a in res.answers)
    assert "KART_m1_analiz.json" in res.source
    assert not any(a.status == "model_bekliyor" for a in res.answers)
    assert res.issues and review.table.rowCount() == len(res.answers) + len(res.issues)
    # Soru-cevap (kullanıcı isteği, 2026-12-17): kontrol sonucu soru-cevaba da yüklenir.
    chat = window.chat_page
    assert chat.session is not None and chat.session.knowledge.review is not None
    assert "Bu oturumun tasarım kontrolü" in chat.review_label.text() and "⚠" not in chat.review_label.text()
    review.table.setCurrentCell(len(res.answers), 0)                 # ilk sorular dışı uyumsuzluk
    assert review.chat_button.isEnabled() and review.open_in_chat()
    assert window.stack.currentWidget() is chat and res.issues[0].iid in chat.input.text()
    assert chat.session.focus.review_items == [res.issues[0].iid]
    window.go_to(window.pages.index(review))
    review.table.setCurrentCell(0, 0)
    assert len(res.answers) == 53 and res.answers[0].criticality == "Tavsiye/Orta"     # Excel şablonundaki sorular
    assert review.table.item(0, 3).text() == "Tavsiye/Orta" and "Nasıl doğrulanır" in review.detail.toPlainText()
    sent = [q for _, call in rev.calls for q in call["questions"]]
    assert all(q.get("how_to_check") and q.get("criticality") for q in sent)
    review.filter_combo.setCurrentIndex(review.filter_combo.findData("issues"))
    assert review.table.rowCount() == len(res.issues) and "Datasheet:" in review.detail.toPlainText()
    review.filter_combo.setCurrentIndex(0)
    classes = res.classified()
    if classes:                                                   # kritikliğe göre süzgeç (2026-12-09)
        label, items = classes[0]
        review.filter_combo.setCurrentIndex(review.filter_combo.findData("class:" + label))
        assert review.table.rowCount() == len(items) and "Kritikliğe göre" in review.counts_label.text()
        review.filter_combo.setCurrentIndex(0)
    # PDF raporu (kullanıcı kararı, 2026-12-13): datasheet PDF klasörü + şematik PDF seçilir, rapor yazılır.
    from test_pdf_report import SCH_PAGES, write_pdf
    sch = write_pdf(tmp_path / "sema.pdf", SCH_PAGES)
    assert review.choose_schematic(str(sch)) and review.choose_datasheet_pdf_dir(str(tmp_path))
    assert window.config.design_review.schematic_pdf == str(sch)
    assert review.pdf_button.isEnabled() and review.make_pdf(str(tmp_path / "rapor"), client=rev)
    _wait_for_tasks(app)
    assert review.pdf_path == named(tmp_path / "rapor", "design_control.pdf") and review.pdf_path.exists()
    assert "PDF raporu yazıldı" in review.status.text(), review.status.text()
    assert review.save(str(tmp_path / "kayit")) and named(tmp_path / "kayit", "design_control.pdf").exists()


def test_settings_question_list_from_excel(window, app, tmp_path, monkeypatch):
    """Kullanıcı kararı (2026-12-08): soru listesi Excel'den, tek kaynak; işaret soru metnine bağlı."""
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    from pcb_analyzer import design_review as dr
    from pcb_analyzer.question_sheet import question_key
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: QMessageBox.Ok)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: QMessageBox.Ok)
    page = window.settings_page
    path = tmp_path / "sorular.xlsx"
    assert page.save_question_template(str(path)) and path.exists()
    assert page.load_question_file(str(path))
    assert page.review_table.rowCount() == 53 and page.review_table.item(0, 4).text() == "Tavsiye/Orta"
    assert "sorular.xlsx" in page.review_source.text() and page.review_reload.isEnabled()
    page.review_table.item(2, 0).setCheckState(Qt.Unchecked)
    assert page.load_question_file(str(path))                        # yeniden yükleme işareti korur
    assert page.review_table.item(2, 0).checkState() == Qt.Unchecked
    assert not page.load_question_file(str(tmp_path / "yok.xlsx"))
    assert page.save()
    r = window.config.design_review
    assert len(r.question_list) == 53 and r.question_list_file == str(path)
    assert r.unchecked_questions == [question_key(r.question_list[2]["question"])]
    qs = dr.excel_questions(r)
    assert len(qs) == 52 and qs[2].qid == "Q04"
