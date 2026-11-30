"""Engine manager and the schema screen: per-engine choices that persist."""
from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from test_foundation import app  # noqa: F401 - shared QApplication

from media_tool import private_values
from media_tool.design.fonts import ensure_fonts
from media_tool.engines import EngineRegistry, default_roots, samples_root
from media_tool.engines.preferences import EnginePreferences
from media_tool.jobs import Store
from media_tool.screens.engines import EngineManager
from media_tool.screens.schema import SchemaScreen
from media_tool.sessions.window import SessionShell


@pytest.fixture()
def shell(tmp_path, app):  # noqa: F811
    ensure_fonts()
    store = Store(tmp_path / "history")
    prefs = EnginePreferences(tmp_path / "history" / "engines.json")
    registry = EngineRegistry(default_roots() + (samples_root(),))
    controller = SessionShell(store, registry, preferences=prefs)
    controller.start(restore=False)
    yield controller
    for view in list(controller.views.values()):
        view.stop()
    for window in list(controller.windows.values()):
        window.deleteLater()
    store.close()


def test_manager_lists_samples_and_toggles_persistently(shell, tmp_path):
    window = shell.main
    assert "checksums" in shell.engine_order()

    shell.show_engines(window)
    manager = window.sheet.findChild(EngineManager)
    assert manager is not None

    tab = window.current_tab()
    page = window.pages[tab]
    before = page.home._engine_grid.count()
    assert before == len(shell.engine_order())

    shell.set_engine_enabled("checksums", False)

    assert "checksums" not in shell.engine_order()
    assert shell.engine_badge("checksums") == "off"
    assert page.home._engine_grid.count() == len(shell.engine_order())
    # Extra engines live on Home, not on the seven-slot rail.
    assert len(window.rail._buttons) == 1 + len(shell.rail_engines())
    saved = json.loads((tmp_path / "history" / "engines.json").read_text("utf-8"))
    assert saved["disabled"] == ["checksums"]

    shell.set_engine_enabled("checksums", True)
    assert "checksums" in shell.engine_order()

    before_rail = len(window.rail._buttons)
    shell.set_engine_enabled("rename", False)
    assert len(window.rail._buttons) == before_rail - 1
    assert "rename" not in shell.engine_order()
    shell.set_engine_enabled("rename", True)
    assert len(window.rail._buttons) == before_rail


def test_manager_adds_and_removes_manifest_folders(shell, tmp_path):
    window = shell.main
    shell.show_engines(window)
    manager = window.sheet.findChild(EngineManager)
    # The fixture already includes the samples folder.
    assert not manager._samples_button.isEnabled()
    assert manager._samples_button.toolTip() == "The samples folder is already added"

    extra = tmp_path / "extra"
    extra.mkdir()
    shell.add_engine_root(str(extra))
    assert str(extra) in shell.preferences.roots
    assert str(extra) in {str(path) for path in shell.registry.roots}
    saved = json.loads((tmp_path / "history" / "engines.json").read_text("utf-8"))
    assert str(extra) in saved["roots"]

    shell.remove_engine_root(str(extra))
    assert str(extra) not in shell.preferences.roots
    assert str(extra) not in {str(path) for path in shell.registry.roots}
    saved = json.loads((tmp_path / "history" / "engines.json").read_text("utf-8"))
    assert str(extra) not in saved["roots"]


def test_a_disabled_engine_is_hidden_after_restart(tmp_path):
    prefs = EnginePreferences(tmp_path / "engines.json")
    prefs.set_disabled("listing", True)

    reopened = EnginePreferences(tmp_path / "engines.json")
    registry = EngineRegistry(default_roots() + (samples_root(),),
                              disabled=reopened.disabled)

    assert "listing" not in {record.id for record in registry.records()
                             if record.usable}
    assert registry.get("listing").status == "disabled"


def _password_manifest(root):
    (root / "vault.py").write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    message = json.loads(line)\n"
        "    if message.get('type') == 'stop':\n"
        "        break\n",
        encoding="utf-8")
    (root / "vault.engine.json").write_text(json.dumps({
        "api": 1, "id": "vault", "name": "Vault", "version": "1.0.0",
        "kind": "batch", "runtime": "script", "entry": "vault.py",
        "settings": {
            "password": {"type": "password", "secret": True},
            "mode": {"type": "choice", "options": ["fast", "safe"], "default": "fast"},
        },
    }), encoding="utf-8")


def test_schema_screen_freezes_an_engine_spec_for_the_job_store(tmp_path, shell):
    source = tmp_path / "note.txt"
    source.write_text("hello", encoding="utf-8")
    window = shell.main
    view = shell.open_in_tab(window.current_tab(), "checksums", inputs=[str(source)])
    screen = view.pane.screen
    screen._set("algorithm", "sha1")

    from media_tool.screens.base import PlanContext, core_records

    engine = shell.engine_loader.get("checksums")
    plan = engine.plan(core_records([str(source)]), screen.settings,
                       PlanContext(tmp_path, __import__("threading").Event()))
    assert len(plan.items) == 1

    specs = screen._specs(plan)
    assert specs[0]["engine"] == "checksums"
    assert specs[0]["manifest"].endswith("checksums.engine.json")
    assert specs[0]["fingerprint"] == screen.record.fingerprint
    assert specs[0]["settings"]["algorithm"] == "sha1"
    assert specs[0]["target"].endswith(".sha1")

    captured = {}

    def fake_start(title, adapter, values):
        captured.update(title=title, adapter=adapter, specs=values)
        return "job-1"

    view.start_job = fake_start
    screen._start_plan(plan)
    assert captured["adapter"] == "engine:checksums"
    assert captured["specs"] == specs


def test_schema_screen_draws_the_manifest_fields_and_keeps_only_a_token(
        tmp_path, app):  # noqa: F811
    ensure_fonts()
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    _password_manifest(scripts)

    store = Store(tmp_path / "history")
    prefs = EnginePreferences(tmp_path / "history" / "engines.json")
    registry = EngineRegistry(default_roots() + (scripts,))
    controller = SessionShell(store, registry, preferences=prefs)
    window = controller.start(restore=False)
    try:
        controller.open_in_tab(window.current_tab(), "vault")
        screen = next(iter(controller.views.values())).pane.screen
        assert isinstance(screen, SchemaScreen)
        assert list(screen._fields) == ["password", "mode"]

        screen._set("mode", "safe")
        assert screen.settings["mode"] == "safe"
        assert prefs.settings_for("vault")["mode"] == "safe"

        editor = screen._fields["password"][1].edit
        editor.setText("hunter2")
        screen._store_secret("password", editor)

        token = screen.settings["password"]
        assert token != "hunter2"
        assert len(token) == 32
        assert private_values.resolve(token) == "hunter2"
        assert prefs.settings_for("vault")["password"] == token
        assert editor.text() == ""
    finally:
        for view in list(controller.views.values()):
            view.stop()
        store.close()
