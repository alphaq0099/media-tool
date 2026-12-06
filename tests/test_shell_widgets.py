"""Widget-level checks for the chrome the screen tests cannot see.

Tabs that overflow the title bar, a slider that must jump to the click and
ignore the wheel, a group that drops the gap of a hidden field, and the popup
row that follows the pointer.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from test_foundation import app  # noqa: F401 - shared QApplication

from media_tool.design.fonts import ensure_fonts
from media_tool.design.primitives import (
    Button, RangeField, Select, SelectField, SwitchRow, TextField)
from media_tool.design.qss import build_qss
from media_tool.design.settings import FieldSlot, Slot, set_available
from media_tool.design.shell import Group, Inspector, Tab, TabStrip
from media_tool.design.tokens import DARK


def wheel_event(delta: int = -120) -> QWheelEvent:
    return QWheelEvent(
        QPointF(20, 20), QPointF(20, 20), QPoint(0, 0), QPoint(0, delta),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False)


def test_tab_strip_scrolls_tabs_past_the_edge(app):  # noqa: F811
    ensure_fonts()
    strip = TabStrip(DARK)
    strip.resize(420, 48)
    strip.show()
    tabs = [Tab(id=f"t{index}", label=f"Session {index}", icon="image")
            for index in range(8)]
    strip.set_tabs(tabs, "t0")
    QTest.qWait(10)

    assert strip._overflows()
    assert strip._scroll == 0
    assert strip._arrow_right.width() > 0
    assert strip._arrow_left.width() > 0
    # The New-tab button is pinned while the row scrolls under it.
    assert strip._add_rect.left() > strip._viewport()[1]

    QApplication.sendEvent(strip, wheel_event())
    assert strip._scroll < 0

    strip._layout()
    right = strip._arrow_right.center()
    before = strip._scroll
    QTest.mouseClick(strip, Qt.MouseButton.LeftButton,
                     pos=QPoint(int(right.x()), int(right.y())))
    assert before > strip._scroll
    while strip._scroll > strip._max_scroll():
        QTest.mouseClick(strip, Qt.MouseButton.LeftButton,
                         pos=QPoint(int(right.x()), int(right.y())))
    assert strip._scroll == strip._max_scroll()

    left = strip._arrow_left.center()
    QTest.mouseClick(strip, Qt.MouseButton.LeftButton,
                     pos=QPoint(int(left.x()), int(left.y())))
    assert strip._scroll > strip._max_scroll()
    while strip._scroll < 0:
        QTest.mouseClick(strip, Qt.MouseButton.LeftButton,
                         pos=QPoint(int(left.x()), int(left.y())))
    assert strip._scroll == 0

    # Choosing a tab off-screen brings it back into the strip.
    strip.set_active("t7")
    rect = strip._rects["t7"]
    view_left, view_right = strip._viewport()
    assert rect.left() >= view_left - 0.5
    assert rect.right() <= view_right + 0.5


def test_slider_click_jumps_to_the_pointer_and_ignores_the_wheel(app):  # noqa: F811
    ensure_fonts()
    host = QWidget()
    column = QVBoxLayout(host)
    field = RangeField(DARK, "Quality (CRF)", minimum=0, maximum=100, value=50)
    column.addWidget(field)
    host.resize(240, 80)
    host.show()
    QTest.qWait(10)
    slider = field.slider

    QTest.mouseClick(slider, Qt.MouseButton.LeftButton,
                     pos=QPoint(int(slider.width() * 0.75), slider.height() // 2))
    assert slider.value() >= 70
    QTest.mouseClick(slider, Qt.MouseButton.LeftButton,
                     pos=QPoint(int(slider.width() * 0.25), slider.height() // 2))
    assert 20 <= slider.value() <= 30

    before = slider.value()
    slider.wheelEvent(wheel_event())
    assert slider.value() == before


def test_a_hidden_field_takes_its_gap_with_it(app):  # noqa: F811
    ensure_fonts()
    group = Group(DARK, "Task")
    first = RangeField(DARK, "Quality", value=50)
    second = RangeField(DARK, "Speed", value=50)
    note = QLabel("Only for office targets")
    group.add(first)
    group.add(second)
    group.add(note)
    group.resize(280, 300)
    group.show()
    QTest.qWait(10)

    # The prototype gives the trailing field a 2 px margin and the rest 12.
    assert group._gaps[first][0].sizeHint().height() == 12
    assert group._gaps[second][0].sizeHint().height() == 12
    assert group._gaps[note][0].sizeHint().height() == 2

    note.setVisible(False)
    QTest.qWait(10)
    assert group._gaps[note][0].sizeHint().height() == 0
    assert group._gaps[second][0].sizeHint().height() == 2
    note.setVisible(True)
    QTest.qWait(10)
    assert group._gaps[note][0].sizeHint().height() == 2
    assert group._gaps[second][0].sizeHint().height() == 12

    second.setVisible(False)
    QTest.qWait(10)
    assert group._gaps[second][0].sizeHint().height() == 0
    assert group._gaps[first][0].sizeHint().height() == 12
    note.setVisible(False)
    QTest.qWait(10)
    assert group._gaps[note][0].sizeHint().height() == 0
    assert group._gaps[first][0].sizeHint().height() == 2


def test_select_follows_the_row_under_the_pointer(app):  # noqa: F811
    ensure_fonts()
    select = Select(DARK, ("Keep original", "Fit within", "Percent"))
    select.resize(220, 32)
    select.show()
    select.showPopup()
    QApplication.processEvents()
    try:
        view = select.view()
        popup = view.window()
        assert popup.width() == select.width()
        assert (popup.geometry().right()
                == select.mapToGlobal(QPoint(select.width() - 1, 0)).x())
        index = view.model().index(1, 0)
        point = QPointF(view.visualRect(index).center())
        move = QMouseEvent(
            QEvent.Type.MouseMove, point,
            QPointF(view.viewport().mapToGlobal(point.toPoint())),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(view.viewport(), move)
        assert select._delegate.hovered == 1

        leave = QMouseEvent(
            QEvent.Type.Leave, QPointF(-1, -1), QPointF(-1, -1),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(view.viewport(), leave)
        assert select._delegate.hovered == -1
    finally:
        select.hidePopup()


def test_select_popup_rows_do_not_change_with_the_choice(app):  # noqa: F811
    """The open list must look the same whatever value the field holds."""
    ensure_fonts()
    select = Select(DARK, ("One combined archive", "One archive per input",
                           "Live archive (watch folder)"))
    select.setStyleSheet(build_qss(DARK))
    select.resize(268, 32)
    select.show()

    def row_colours():
        view = select.view()
        image = view.viewport().grab().toImage()
        ratio = image.devicePixelRatio()
        colours = []
        for row in range(view.model().rowCount()):
            rect = view.visualRect(view.model().index(row, 0))
            point = image.pixelColor(int(rect.left() * ratio + 6 * ratio),
                                    int(rect.center().y() * ratio))
            colours.append((point.red(), point.green(), point.blue()))
        return colours

    samples = []
    for index in range(3):
        select.setCurrentIndex(index)
        QTest.qWait(20)
        select.showPopup()
        QTest.qWait(30)
        try:
            samples.append(row_colours())
        finally:
            select.hidePopup()
        QTest.qWait(20)
    # No row is banded, and the value in the field never repaints the list.
    assert all(colour == samples[0][0] for colours in samples for colour in colours)

    # Only the row under the pointer is tinted.
    select.setCurrentIndex(0)
    select.showPopup()
    QApplication.processEvents()
    try:
        view = select.view()
        index = view.model().index(2, 0)
        point = QPointF(view.visualRect(index).center())
        move = QMouseEvent(
            QEvent.Type.MouseMove, point,
            QPointF(view.viewport().mapToGlobal(point.toPoint())),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(view.viewport(), move)
        QTest.qWait(20)
        hovered = row_colours()
        assert hovered[2] != hovered[0]
        assert hovered[0] == hovered[1]
    finally:
        select.hidePopup()


def test_select_popup_click_commits_the_choice(app):  # noqa: F811
    """A click on a row must pick it and close the list, not just close it."""
    ensure_fonts()
    # The app locks the Fusion style (app.py); the native Windows style closes
    # a popup on press, so pin the style this product ships for this check.
    previous = QApplication.style().objectName()
    QApplication.setStyle("Fusion")
    try:
        _assert_popup_click_commits()
    finally:
        QApplication.setStyle(previous)


def _assert_popup_click_commits() -> None:
    select = Select(DARK, ("One combined archive", "One archive per input",
                           "Live archive (watch folder)"))
    select.setStyleSheet(build_qss(DARK))
    select.resize(268, 32)
    select.show()
    select.showPopup()
    QTest.qWait(50)
    try:
        view = select.view()
        rect = view.visualRect(view.model().index(2, 0)).center()
        # QTest.mouseClick does not deliver a press/release pair to a popup
        # window on Windows, so send the same events by hand.
        global_point = QPointF(view.viewport().mapToGlobal(rect))
        QApplication.sendEvent(view.viewport(), QMouseEvent(
            QEvent.Type.MouseButtonPress, QPointF(rect), global_point,
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier))
        QApplication.sendEvent(view.viewport(), QMouseEvent(
            QEvent.Type.MouseButtonRelease, QPointF(rect), global_point,
            Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier))
        QTest.qWait(50)
        assert select.currentIndex() == 2
        assert not view.window().isVisible()
    finally:
        select.hidePopup()
        select.deleteLater()


def test_drop_zone_footer_keeps_the_drop_line_gap_when_compact(app):  # noqa: F811
    """Compact mode tightens the card's edges, not the gap to its setting."""
    ensure_fonts()
    from media_tool.design.shell import DropZone

    footer = QWidget()
    column = QVBoxLayout(footer)
    column.setContentsMargins(0, 0, 0, 0)
    column.setSpacing(7)
    field = TextField(DARK, "Watch folder", mono=True)
    column.addWidget(field)
    zone = DropZone(DARK, "Drop files to archive", "or browse",
                    (Button(DARK, "Add files"),), footer=footer)
    zone.resize(520, zone.sizeHint().height())
    zone.show()
    QTest.qWait(20)

    def gap() -> int:
        subtitle = zone._subtitle
        bottom = subtitle.mapTo(zone, subtitle.rect().bottomLeft()).y()
        top = field.mapTo(zone, field.rect().topLeft()).y()
        return top - bottom

    wide_gap = gap()
    zone.set_compact(True)
    QTest.qWait(20)
    assert gap() == wide_gap


def test_field_slot_keeps_the_tallest_alternative_height(app):  # noqa: F811
    """Swapping a 1-of-N control must not move the fields below it."""
    ensure_fonts()
    slot = FieldSlot()
    short = SelectField(DARK, "Dimensions", ("Fit within", "Percent"))
    tall = SwitchRow(DARK, "Dimensions", note="A longer explanation wraps here")
    slot.hold(short, tall)
    reserved = slot.height()
    assert reserved >= tall.sizeHint().height()

    slot.reveal(short)
    assert short.isVisibleTo(slot) and not tall.isVisibleTo(slot)
    assert slot.height() == reserved

    slot.reveal(tall)
    assert tall.isVisibleTo(slot) and not short.isVisibleTo(slot)
    assert slot.height() == reserved


def test_inspector_rejects_a_later_slot_before_an_earlier_one(app):  # noqa: F811
    ensure_fonts()
    inspector = Inspector(DARK)
    inspector.add_group("Format")
    inspector.add_group("Options")
    with pytest.raises(ValueError, match="cannot follow"):
        inspector.add_group("Task")
    inspector.add_group("Security")
    assert [group.slot for group in inspector.findChildren(Group)] == [
        Slot.FORMAT, Slot.OPTIONS, Slot.SECURITY]


def test_an_unavailable_section_collapses_to_its_header(app):  # noqa: F811
    ensure_fonts()
    group = Group(DARK, "Security")
    group.set_summary("Off")
    field = SwitchRow(DARK, "Encrypt archive")
    group.add(field)

    group.set_available(False, reason="CBZ readers cannot open encrypted pages")
    assert group.header.height() == 29
    assert group.body.isHidden()
    assert group.header.summary_label.text() == "CBZ readers cannot open encrypted pages"

    group.set_available(True)
    assert not group.body.isHidden()
    assert group.header.summary_label.text() == "Off"


def test_a_disabled_field_stays_in_the_layout(app):  # noqa: F811
    ensure_fonts()
    group = Group(DARK, "Task")
    enabled = SwitchRow(DARK, "Number pages")
    disabled = SwitchRow(DARK, "Compress")
    group.add(enabled)
    group.add(disabled)
    group.resize(280, 300)
    group.show()
    QTest.qWait(10)
    before = group.body.height()

    set_available(disabled, False, "CBZ only")
    QTest.qWait(10)
    assert disabled.isVisibleTo(group)
    assert not disabled.isEnabled()
    assert disabled.toolTip() == "CBZ only"
    assert group.body.height() == before


def test_group_summary_grows_with_its_text_and_clears_the_chevron(app):  # noqa: F811
    ensure_fonts()
    group = Group(DARK, "Archive")
    group.set_summary("ZIP · One archive")
    group.resize(300, 120)
    group.show()
    QTest.qWait(20)

    header = group.header
    summary = header.summary_label
    before = summary.width()
    summary.setText("7z · One archive per input · encrypted")
    QTest.qWait(20)
    assert summary.width() > before
    assert summary.sizeHint().width() >= summary.width()
    # The summary may elide, but it must stop before the chevron's left edge.
    assert summary.geometry().right() < header._chevron.geometry().left()
    group.close()


def test_anchor_scroll_keeps_the_trigger_at_the_same_viewport_offset(app):  # noqa: F811
    """A programmatic collapse must not slide the control the user just used."""
    ensure_fonts()
    inspector = Inspector(DARK)
    inspector.resize(278, 340)
    groups = []
    for index in range(14):
        group = inspector.add_group("Options")
        group.add(RangeField(DARK, f"Value {index}", value=50))
        groups.append(group)
    inspector.show()
    QTest.qWait(30)

    bar = inspector.scroll.verticalScrollBar()
    assert bar.maximum() > 120
    bar.setValue(120)
    target = groups[9]

    def offset() -> int:
        return target.mapTo(inspector.body, QPoint(0, 0)).y() - bar.value()

    before = offset()
    with inspector.anchor_scroll(target):
        groups[2].set_collapsed(True)
        groups[3].set_collapsed(True)
    assert abs(offset() - before) <= 2
    inspector.close()
