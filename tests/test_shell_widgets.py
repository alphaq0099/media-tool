"""Widget-level checks for the chrome the screen tests cannot see.

Tabs that overflow the title bar, a slider that must jump to the click and
ignore the wheel, a group that drops the gap of a hidden field, and the popup
row that follows the pointer.
"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from test_foundation import app  # noqa: F401 - shared QApplication

from media_tool.design.fonts import ensure_fonts
from media_tool.design.primitives import RangeField, Select
from media_tool.design.shell import Group, Tab, TabStrip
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
