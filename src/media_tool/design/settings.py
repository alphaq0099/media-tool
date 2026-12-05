"""The settings inspector's shared layout grammar.

Every engine uses one slot order. A field whose value is simply ignored by a
visible choice is disabled in place by :func:`set_available`; a section with
nothing applicable collapses to its 29 px header. The archive family goes
further and hides controls the current format or mode cannot read at all, so
the group reflows instead of carrying dead rows. ``FieldSlot`` reserves the
height of a 1-of-N control so swapping alternatives never pushes the rows below
it.
"""
from __future__ import annotations

from contextlib import contextmanager
from enum import IntEnum
from typing import Iterator

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QSizePolicy, QVBoxLayout, QWidget


class Slot(IntEnum):
    """Where a group sits in every inspector, from the task down to extras."""

    TASK = 0
    SOURCE = 1
    FORMAT = 2
    OPTIONS = 3
    SECURITY = 4
    OUTPUT = 5
    AFTER = 6
    CONTENTS = 7
    ADVANCED = 8


SLOT_ORDER: tuple[Slot, ...] = tuple(Slot)

# Group titles are the contract. A screen may skip a slot, but the slot it
# uses for a later group may never be earlier than the one before it.
_TITLE_SLOTS: dict[str, Slot] = {
    "task": Slot.TASK,
    "source": Slot.SOURCE,
    "watch folder": Slot.SOURCE,
    "scope": Slot.SOURCE,
    "naming": Slot.SOURCE,
    "pages": Slot.SOURCE,
    "inputs": Slot.SOURCE,
    "format": Slot.FORMAT,
    "archive": Slot.FORMAT,
    "codec": Slot.FORMAT,
    "encoding": Slot.FORMAT,
    "options": Slot.OPTIONS,
    "resize": Slot.OPTIONS,
    "picture": Slot.OPTIONS,
    "audio": Slot.OPTIONS,
    "edit": Slot.OPTIONS,
    "levels": Slot.OPTIONS,
    "tags": Slot.OPTIONS,
    "metadata": Slot.OPTIONS,
    "contents": Slot.CONTENTS,
    "compression": Slot.OPTIONS,
    "optimize": Slot.OPTIONS,
    "ocr": Slot.OPTIONS,
    "conflicts": Slot.OPTIONS,
    "cleanup": Slot.OPTIONS,
    "security": Slot.SECURITY,
    "encryption": Slot.SECURITY,
    "safety": Slot.SECURITY,
    "output": Slot.OUTPUT,
    "after": Slot.AFTER,
    "after archiving": Slot.AFTER,
    "advanced": Slot.ADVANCED,
}


def slot_for_title(title: str) -> Slot:
    """Return the canonical slot for a group title, or fail loudly."""
    key = " ".join(title.strip().lower().split())
    try:
        return _TITLE_SLOTS[key]
    except KeyError:
        raise ValueError(
            f"unknown settings group {title!r}; add it to the slot table in "
            "design/settings.py") from None


class FieldSlot(QWidget):
    """A fixed-height holder for mutually exclusive alternatives.

    Mount every alternative up front with :meth:`hold`, then reveal the one
    that applies. The slot keeps the height of the tallest alternative, so a
    mode change swaps the control without moving anything below it.
    """

    def __init__(self, *, height: int | None = None):
        super().__init__()
        self.setObjectName("FieldSlot")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(0)
        self._widgets: list[QWidget] = []
        self._fixed_height = height
        self._current: QWidget | None = None

    def hold(self, *widgets: QWidget) -> "FieldSlot":
        if not widgets:
            raise ValueError("FieldSlot needs at least one alternative")
        for widget in widgets:
            self._column.addWidget(widget)
            widget.hide()
            self._widgets.append(widget)
        if self._fixed_height is None:
            self.setFixedHeight(max(widget.sizeHint().height() for widget in widgets))
        else:
            self.setFixedHeight(self._fixed_height)
        return self

    def reveal(self, widget: QWidget | None) -> None:
        """Show one alternative and hide the rest, keeping the slot's height."""
        if widget is not None and widget not in self._widgets:
            raise ValueError("that widget was never mounted in this slot")
        self._current = widget
        for item in self._widgets:
            item.setVisible(item is widget)
        if widget is not None:
            widget.setEnabled(True)

    def current(self) -> QWidget | None:
        return self._current


def set_available(widget: QWidget, available: bool, reason: str = "") -> None:
    """Keep a field mounted while marking it unavailable.

    Use this when the control still belongs to a visible choice but cannot be
    used yet (a CBZ encrypt toggle, a field waiting for another toggle). Hide
    the control instead when the current format or mode has no use for it at
    all; the archive family does that so the group can reflow.

    Disabled widgets do not take the layout out, so the panel below stays put.
    The reason travels with the widget as a tooltip and an accessible
    description; group headers carry the short summary of the same state.
    """
    if widget is None:
        return
    widget.setEnabled(bool(available))
    widget.setToolTip("" if available else reason)
    widget.setAccessibleDescription("" if available else reason)
    widget.setProperty("available", bool(available))
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


@contextmanager
def anchored_scroll(inspector, widget: QWidget | None) -> Iterator[None]:
    """Restore the scroll offset relative to ``widget`` after a relayout.

    Used around programmatic mode changes only. Manual scrolling keeps the
    native behaviour, because nothing calls this while the user drags the bar.
    """
    bar = inspector.scroll.verticalScrollBar()
    offset: int | None = None
    if widget is not None:
        offset = widget.mapTo(inspector.body, QPoint(0, 0)).y() - bar.value()
    try:
        yield
    finally:
        if offset is None:
            return
        inspector.column.activate()
        inspector.body.adjustSize()
        after = widget.mapTo(inspector.body, QPoint(0, 0)).y()
        bar.setValue(max(bar.minimum(), min(bar.maximum(), after - offset)))
