"""Manifest settings without a hand-written form.

Every engine declares its settings as a small schema. These helpers turn that
schema into defaults, coerce the values a widget produces back into the types
the schema promises, and report the same issues the registry would show. They
are UI-free: the schema screen only draws what is described here, and a script
engine sees exactly the mapping that was validated.

Secret settings are different from ordinary values on purpose. The form stores
a ``private_values`` handle, never the password, and the bridge resolves that
handle only while it is writing the secret to the child process. Nothing in
this module ever reads or prints a password.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..core.contracts import Issue, Severity

FOLDER_TYPES = frozenset({"folder"})
FILE_TYPES = frozenset({"file"})
TEXT_TYPES = frozenset({"text", "password"})
NUMBER_TYPES = frozenset({"number"})
# Types whose value is a piece of text a person types into a field.
STRING_TYPES = TEXT_TYPES | FOLDER_TYPES | FILE_TYPES


def setting_label(name: str) -> str:
    """A readable label for a manifest key, without inventing a second schema."""
    return str(name).replace("_", " ").strip().capitalize()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number_is_integral(spec: Any) -> bool:
    default = getattr(spec, "default", None)
    minimum = getattr(spec, "minimum", None)
    maximum = getattr(spec, "maximum", None)
    values = [value for value in (default, minimum, maximum) if value is not None]
    return bool(values) and all(isinstance(value, int) for value in values)


def default_value(spec: Any) -> Any:
    """The value a fresh form shows for one setting."""
    kind = str(getattr(spec, "type", "text"))
    default = getattr(spec, "default", None)
    if kind == "boolean":
        return bool(default) if default is not None else False
    if kind == "number":
        if default is not None and _is_number(default):
            return int(default) if _number_is_integral(spec) else float(default)
        if default is not None:
            try:
                return int(default) if _number_is_integral(spec) else float(default)
            except (TypeError, ValueError):
                pass
        minimum = getattr(spec, "minimum", None)
        return int(minimum) if minimum is not None and _number_is_integral(spec) else (
            minimum if minimum is not None else 0)
    if kind == "choice":
        options = tuple(getattr(spec, "options", ()) or ())
        if default in options:
            return default
        return options[0] if options else ""
    if kind in STRING_TYPES:
        return "" if default is None else str(default)
    return default


def default_settings(record: Any) -> dict[str, Any]:
    return {name: default_value(spec)
            for name, spec in getattr(record, "settings", {}).items()}


def coerce_value(spec: Any, value: Any, name: str = "") -> Any:
    """Convert one form value to its declared type. Raises ``ValueError``."""
    kind = str(getattr(spec, "type", "text"))
    label = f"'{name}'" if name else "value"
    if kind in STRING_TYPES:
        if value is None:
            return ""
        if not isinstance(value, str):
            raise ValueError(f"The {label} must be text.")
        return value.strip() if kind != "password" else value
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, int) and value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.strip().casefold() in ("true", "false", "1", "0"):
            return value.strip().casefold() in ("true", "1")
        raise ValueError(f"The {label} must be true or false.")
    if kind == "number":
        if isinstance(value, bool) or value is None or value == "":
            raise ValueError(f"The {label} must be a number.")
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"The {label} must be a number.") from exc
        if not math.isfinite(number):
            raise ValueError(f"The {label} must be a number.")
        return int(number) if _number_is_integral(spec) else number
    if kind == "choice":
        options = tuple(getattr(spec, "options", ()) or ())
        text = "" if value is None else str(value)
        if options and text not in options:
            raise ValueError(f"Choose one of: {', '.join(options)}.")
        return text
    return value


def settings_with_defaults(record: Any, settings: Mapping[str, Any]) -> dict[str, Any]:
    """Overlay explicit settings on the manifest defaults.

    Unknown keys are preserved: a built-in engine also carries engine-only values
    such as Folders' ``selected`` list, which no manifest needs to describe. The
    schema screen filters its own view-only underscore keys before calling here.
    """
    merged = default_settings(record)
    for name, value in settings.items():
        if value is not None:
            merged[name] = value
    return merged


def normalize(record: Any, settings: Mapping[str, Any]) -> dict[str, Any]:
    """Defaults plus coerced known values; invalid values keep the default."""
    merged = default_settings(record)
    for name, spec in getattr(record, "settings", {}).items():
        if name not in settings:
            continue
        value = settings[name]
        if value is None:
            continue
        try:
            merged[name] = coerce_value(spec, value, name)
        except ValueError:
            merged[name] = default_value(spec)
    return merged


def validate_specs(record: Any, settings: Mapping[str, Any]) -> list[Issue]:
    """Check the manifest's declared type/range/choice rules.

    This is the same rule set the built-in adapters use, so a generic screen
    and a wrapped engine cannot disagree about what a valid draft is.
    """
    if record is None:
        return []
    issues: list[Issue] = []
    for name, spec in getattr(record, "settings", {}).items():
        value = settings.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if getattr(spec, "required", False):
                issues.append(Issue(f"'{name}' is required.", Severity.ERROR))
            continue
        kind = str(getattr(spec, "type", "text"))
        if kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                issues.append(Issue(f"'{name}' must be a number.", Severity.ERROR))
                continue
            if not math.isfinite(value):
                issues.append(Issue(f"'{name}' must be a finite number.", Severity.ERROR))
                continue
            minimum = getattr(spec, "minimum", None)
            maximum = getattr(spec, "maximum", None)
            if minimum is not None and value < minimum:
                issues.append(Issue(f"'{name}' must be at least {minimum:g}.", Severity.ERROR))
            if maximum is not None and value > maximum:
                issues.append(Issue(f"'{name}' must be at most {maximum:g}.", Severity.ERROR))
        elif kind == "boolean":
            if not isinstance(value, bool):
                issues.append(Issue(f"'{name}' must be true or false.", Severity.ERROR))
        elif kind == "choice":
            options = tuple(getattr(spec, "options", ()) or ())
            if options and value not in options:
                issues.append(Issue(
                    f"'{name}' must be one of: {', '.join(options)}.", Severity.ERROR))
        elif kind == "folder":
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                issues.append(Issue(f"'{name}' must be an absolute folder path.", Severity.ERROR))
            elif not path.is_dir():
                issues.append(Issue(f"'{name}' is not an existing folder: {path}", Severity.ERROR))
        elif kind == "file":
            path = Path(str(value)).expanduser()
            if not path.is_absolute():
                issues.append(Issue(f"'{name}' must be an absolute file path.", Severity.ERROR))
            elif not path.is_file():
                issues.append(Issue(f"'{name}' is not an existing file: {path}", Severity.ERROR))
        elif kind in TEXT_TYPES:
            if not isinstance(value, str):
                issues.append(Issue(f"'{name}' must be text.", Severity.ERROR))
    return issues


def secret_names(record: Any) -> tuple[str, ...]:
    return tuple(name for name, spec in getattr(record, "settings", {}).items()
                 if getattr(spec, "secret", False) or str(getattr(spec, "type", "")) == "password")


def public_settings(record: Any, settings: Mapping[str, Any]) -> dict[str, Any]:
    """The part of a draft an engine may log or persist verbatim."""
    merged = settings_with_defaults(record, settings)
    return {name: value for name, value in merged.items()
            if name not in secret_names(record)}


def describe_setting(spec: Any) -> str:
    """One-line read-only summary used by the engine manager."""
    kind = str(getattr(spec, "type", "text"))
    parts = [kind]
    if getattr(spec, "required", False):
        parts.append("required")
    if getattr(spec, "secret", False):
        parts.append("secret")
    default = default_value(spec)
    if kind == "choice":
        options = tuple(getattr(spec, "options", ()) or ())
        parts.append(f"{len(options)} choice{'s' if len(options) != 1 else ''}")
    elif kind == "number":
        minimum = getattr(spec, "minimum", None)
        maximum = getattr(spec, "maximum", None)
        if minimum is not None or maximum is not None:
            parts.append(f"{minimum if minimum is not None else '…'}–"
                         f"{maximum if maximum is not None else '…'}")
    if not getattr(spec, "secret", False) and default not in (None, ""):
        parts.append(f"default {default}")
    return " · ".join(parts)


def format_issue(issue: Issue) -> str:
    return issue.message if issue.path is None else f"{Path(issue.path).name}: {issue.message}"
