"""Manifest schemas: defaults, coercion and the persisted engine choices."""
from __future__ import annotations

import json

from media_tool.engines.preferences import EnginePreferences
from media_tool.engines.registry import EngineRecord, EngineKind, SettingSpec
from media_tool.engines.schema import (
    default_settings,
    default_value,
    describe_setting,
    normalize,
    public_settings,
    secret_names,
    settings_with_defaults,
    validate_specs,
)


def _record(settings):
    return EngineRecord(
        id="demo",
        name="Demo",
        version="1.0.0",
        kind=EngineKind.BATCH,
        runtime="script",
        entry="demo.py",
        root=__import__("pathlib").Path("."),
        manifest_path=__import__("pathlib").Path("demo.engine.json"),
        settings=settings,
    )


def test_defaults_match_each_declared_type():
    spec = SettingSpec(type="number", default=4, minimum=1, maximum=8)
    assert default_value(spec) == 4
    assert isinstance(default_value(spec), int)
    assert default_value(SettingSpec(type="number", minimum=1.5)) == 1.5
    assert default_value(SettingSpec(type="boolean")) is False
    assert default_value(SettingSpec(type="boolean", default=True)) is True
    assert default_value(SettingSpec(type="choice", options=("a", "b"))) == "a"
    assert default_value(SettingSpec(type="choice", options=("a", "b"), default="b")) == "b"


def test_normalize_coerces_and_falls_back_on_bad_values():
    record = _record({
        "mode": SettingSpec(type="choice", options=("fast", "safe"), default="fast"),
        "limit": SettingSpec(type="number", default=10, minimum=0, maximum=100),
        "label": SettingSpec(type="text", default="x"),
        "on": SettingSpec(type="boolean", default=False),
    })
    merged = normalize(record, {"mode": "safe", "limit": "42", "on": "true",
                                "label": 7, "unknown": "dropped"})
    assert merged == {"mode": "safe", "limit": 42, "label": "x", "on": True}


def test_settings_with_defaults_keeps_engine_only_keys():
    record = _record({"label": SettingSpec(type="text", default="x")})
    assert settings_with_defaults(record, {"label": "y", "selected": ["a"]}) == {
        "label": "y", "selected": ["a"]}


def test_validate_reports_required_range_choice_and_paths(tmp_path):
    missing = tmp_path / "missing"
    present = tmp_path / "present"
    present.mkdir()
    record = _record({
        "folder": SettingSpec(type="folder", required=True),
        "limit": SettingSpec(type="number", minimum=1, maximum=5),
        "mode": SettingSpec(type="choice", options=("a", "b")),
    })
    issues = validate_specs(record, {"limit": 9, "mode": "c"})
    messages = [issue.message for issue in issues]
    assert any("'folder' is required" in message for message in messages)
    assert any("at most 5" in message for message in messages)
    assert any("one of: a, b" in message for message in messages)

    good = validate_specs(record, {"folder": str(present), "limit": 2, "mode": "a"})
    assert good == []
    relative = validate_specs(record, {"folder": "relative"})
    assert any("absolute folder path" in issue.message for issue in relative)
    absent = validate_specs(record, {"folder": str(missing)})
    assert any("not an existing folder" in issue.message for issue in absent)


def test_secret_values_are_named_but_never_public():
    record = _record({
        "password": SettingSpec(type="password", secret=True),
        "token": SettingSpec(type="text", secret=True),
        "mode": SettingSpec(type="choice", options=("a",), default="a"),
    })
    assert secret_names(record) == ("password", "token")
    public = public_settings(record, {"password": "p", "token": "t"})
    assert public == {"mode": "a"}


def test_describe_setting_is_read_only_and_hides_defaults_of_secrets():
    assert "required" in describe_setting(SettingSpec(type="text", required=True))
    assert "choices" not in describe_setting(SettingSpec(type="choice", options=("a",)))
    assert "secret" in describe_setting(SettingSpec(type="password", secret=True))


def test_preferences_round_trip_and_survive_a_bad_file(tmp_path):
    path = tmp_path / "engines.json"
    prefs = EnginePreferences(path)
    prefs.set_disabled("watcher", True)
    prefs.add_root(tmp_path / "extra")
    prefs.save_settings("demo", {"mode": "safe", "secret": "token", "drop": object()})

    reopened = EnginePreferences(path)
    assert reopened.disabled == ("watcher",)
    assert reopened.roots == (str(tmp_path / "extra"),)
    assert reopened.settings_for("demo") == {"mode": "safe", "secret": "token"}
    reenable = EnginePreferences(path)
    reenable.set_disabled("watcher", False)
    assert EnginePreferences(path).disabled == ()

    path.write_text("{not json", encoding="utf-8")
    assert EnginePreferences(path).disabled == ()


def test_preferences_track_changed_scripts(tmp_path):
    prefs = EnginePreferences(tmp_path / "engines.json")
    prefs.note_fingerprint("demo", "a" * 64)
    assert prefs.fingerprint("demo") == "a" * 64
    assert prefs.changed_scripts([("demo", "b" * 64), ("new", "c" * 64)]) == ("demo",)
    assert prefs.changed_scripts([("demo", "a" * 64)]) == ()


def test_preferences_without_a_path_stays_in_memory(tmp_path):
    prefs = EnginePreferences(None)
    prefs.set_disabled("demo", True)
    prefs.save_settings("demo", {"mode": "safe"})
    assert prefs.disabled == ("demo",)
    assert prefs.settings_for("demo") == {"mode": "safe"}
