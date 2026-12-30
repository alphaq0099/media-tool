"""Generate the application stylesheet from design tokens.

QSS has no variables, so the sheet is a template filled from a Theme. Widgets
that need custom painting read the same Theme object, so the two never drift.
"""
from __future__ import annotations

from PySide6.QtGui import QColor

from .tokens import Theme


def _alpha(color: str, alpha: int) -> str:
    value = QColor(color)
    return f"rgba({value.red()}, {value.green()}, {value.blue()}, {alpha})"


def _lighten(color: str, amount: int = 107) -> str:
    return QColor(color).lighter(amount).name()


_TEMPLATE = """
QWidget#App {
    background: %(bg)s;
    color: %(text)s;
}
QToolTip {
    background: %(surface_3)s;
    color: %(text)s;
    border: 1px solid %(border_2)s;
    border-radius: 6px;
    padding: 5px 8px;
}

/* ---------- title bar ---------- */
QFrame#TitleBar {
    background: %(surface)s;
    border-bottom: 1px solid %(border)s;
}
QLabel#BrandName {
    color: %(text)s;
    font-weight: 600;
}
QPushButton#IconButton {
    background: transparent;
    border: none;
    border-radius: 8px;
}
QPushButton#IconButton:hover {
    background: %(surface_2)s;
}
QPushButton#IconButton:pressed {
    background: %(surface_3)s;
}

/* ---------- rail ---------- */
QFrame#Rail {
    background: %(surface)s;
    border-right: 1px solid %(border)s;
}
QFrame#RailSep {
    background: %(border)s;
    border: none;
}

/* ---------- session header ---------- */
QFrame#SessionHead {
    background: %(bg)s;
    border-bottom: 1px solid %(border)s;
}
QLabel#Crumb {
    color: %(text_3)s;
}
QLabel#CrumbSep {
    color: %(text_3)s;
}
QLabel#CrumbStrong {
    color: %(text)s;
    font-weight: 600;
}
QPushButton#CrumbLink {
    color: %(text_3)s;
    background: transparent;
    border: none;
    padding: 0;
    text-align: left;
}
QPushButton#CrumbLink:hover,
QPushButton#CrumbLink:focus {
    color: %(accent)s;
}

/* ---------- chips ---------- */
QFrame#Chip {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 7px;
}
QFrame#Chip[accent="true"] {
    background: %(accent_soft)s;
    border-color: %(accent_line)s;
}
QFrame#Chip QLabel {
    color: %(text_2)s;
}
QFrame#Chip[accent="true"] QLabel {
    color: %(accent)s;
}
QLabel#ChipNum {
    color: %(text)s;
    font-weight: 600;
}
QFrame#Chip[accent="true"] QLabel#ChipNum {
    color: %(accent)s;
}

/* ---------- segmented control ---------- */
QFrame#Segment {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 8px;
}
QPushButton#SegmentButton {
    background: transparent;
    border: none;
    border-radius: 6px;
    color: %(text_3)s;
    padding: 0 10px;
}
QPushButton#SegmentButton:hover {
    color: %(text_2)s;
}
QPushButton#SegmentButton[on="true"] {
    background: %(accent)s;
    color: %(accent_ink)s;
}
QPushButton#SegmentButton[on="true"]:hover {
    background: %(accent_hover)s;
    color: %(accent_ink)s;
}
QPushButton#SegmentButton:disabled {
    color: %(text_3)s;
}
QPushButton#SegmentButton:focus {
    border: 1px solid %(accent_line)s;
}
QPushButton#SegmentButton[on="true"]:disabled {
    background: %(surface)s;
    color: %(text_3)s;
}

/* ---------- buttons ---------- */
QPushButton#Primary {
    background: %(accent)s;
    border: 1px solid %(accent)s;
    border-radius: 8px;
    color: %(accent_ink)s;
    padding: 0 13px;
    font-weight: 600;
}
QPushButton#Primary:hover {
    background: %(accent_hover)s;
    border-color: %(accent_hover)s;
}
QPushButton#Primary:focus {
    border: 1px solid %(text)s;
}
QPushButton#Primary:disabled {
    background: %(surface_3)s;
    border-color: %(border)s;
    color: %(text_3)s;
}
QPushButton#Secondary {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 8px;
    color: %(text)s;
    padding: 0 13px;
    font-weight: 600;
}
QPushButton#Secondary:hover {
    background: %(surface_3)s;
    border-color: %(border_2)s;
}
QPushButton#Secondary:focus,
QPushButton#Ghost:focus,
QPushButton#GhostSmall:focus,
QPushButton#Danger:focus,
QPushButton#DangerSmall:focus {
    border: 1px solid %(accent_line)s;
}
QPushButton#Secondary:pressed {
    background: %(surface_3)s;
}
QPushButton#Ghost {
    background: transparent;
    border: none;
    border-radius: 8px;
    color: %(text_2)s;
    padding: 0 10px;
}
QPushButton#Ghost:hover {
    background: %(surface_2)s;
    color: %(text)s;
}
QPushButton#GhostSmall {
    background: transparent;
    border: none;
    border-radius: 7px;
    color: %(text_2)s;
    padding: 0 10px;
}
QPushButton#GhostSmall:hover {
    background: %(surface_2)s;
    color: %(text)s;
}
QPushButton#Secondary:disabled {
    background: %(surface_2)s;
    border-color: %(border)s;
    color: %(text_3)s;
}
QPushButton#Ghost:disabled,
QPushButton#GhostSmall:disabled {
    background: transparent;
    color: %(text_3)s;
}
QPushButton#Danger {
    background: transparent;
    border: 1px solid %(danger_line)s;
    border-radius: 8px;
    color: %(danger)s;
    padding: 0 12px;
    font-weight: 600;
}
QPushButton#Danger:hover {
    background: %(danger_soft)s;
    border-color: %(danger)s;
}
QPushButton#DangerSmall {
    background: transparent;
    border: none;
    border-radius: 7px;
    color: %(danger)s;
    padding: 0 10px;
}
QPushButton#DangerSmall:hover {
    background: %(danger_soft)s;
}
QPushButton#Danger:disabled,
QPushButton#DangerSmall:disabled {
    background: transparent;
    border-color: %(border)s;
    color: %(text_3)s;
}
QPushButton#RowRemove {
    background: transparent;
    border: none;
    border-radius: 5px;
}
QPushButton#RowRemove:hover {
    background: %(border_2)s;
}

/* ---------- drop zone ---------- */
QFrame#DzIcon {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 11px;
}
QLabel#DzTitle {
    color: %(text)s;
    font-weight: 600;
}
QLabel#DzSub {
    color: %(text_3)s;
}

/* ---------- input table ---------- */
QFrame#TableCard {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
}
QScrollArea#TableScroll {
    background: transparent;
    border: none;
}
QWidget#TableBody {
    background: transparent;
}
QWidget#TableHeader {
    background: %(surface_2)s;
    border-bottom: 1px solid %(border)s;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
}
QLabel#HeaderCell {
    color: %(text_3)s;
    font-weight: 700;
}
QWidget#FileRow {
    background: transparent;
    border-bottom: 1px solid %(border)s;
}
QWidget#FileRow[selected="true"] {
    background: %(accent_soft)s;
    border-bottom: 1px solid %(border_2)s;
}
QWidget#FileRow:hover {
    background: %(surface_2)s;
}
QWidget#FileRow[selected="true"]:hover {
    background: %(accent_soft)s;
    border-bottom: 1px solid %(border_2)s;
}
QFrame#CheckBox {
    background: %(surface)s;
    border: 1.5px solid %(border_2)s;
    border-radius: 4px;
}
QFrame#CheckBox[checked="true"] {
    background: %(accent)s;
    border-color: %(accent)s;
}
QLabel#ExtBadge {
    background: %(surface_3)s;
    border-radius: 6px;
    color: %(text_2)s;
    font-weight: 700;
}
QLabel#Cell {
    color: %(text)s;
}
QLabel#FileNote {
    color: %(text_3)s;
}
QLabel#ListTitle {
    color: %(text_3)s;
    font-weight: 700;
}
QLabel#ListFoot {
    color: %(text_3)s;
}
QLabel#ListFootStrong {
    color: %(text_2)s;
    font-weight: 600;
}
QLabel#ListFootWarn {
    color: %(warn)s;
}
QLabel#MonoValue {
    color: %(text_2)s;
}

/* ---------- inspector ---------- */
QFrame#Inspector {
    background: %(surface)s;
    border-left: 1px solid %(border)s;
}
QScrollArea#InspectorScroll {
    background: transparent;
    border: none;
}
QWidget#InspectorBody {
    background: %(surface)s;
}
QLabel#SectionLabel {
    color: %(text_3)s;
    font-weight: 700;
}
QFrame#Group {
    background: transparent;
}
QWidget#Group {
    background: transparent;
    border-bottom: 1px solid %(border)s;
}
QLabel#GroupTitle {
    color: %(text)s;
    font-weight: 600;
}
QLabel#GroupSummary {
    color: %(text_3)s;
}
QWidget#FieldSlot {
    background: transparent;
}
QLabel#FieldLabel:disabled, QLabel#FieldHint:disabled,
QLabel#SwitchTitle:disabled, QLabel#SwitchNote:disabled,
QLabel#FieldSuffix:disabled {
    color: %(text_3)s;
}
QLineEdit#Input:disabled, QPlainTextEdit#Input:disabled,
QComboBox#Select:disabled {
    color: %(text_3)s;
    background: %(surface)s;
    border: 1px solid %(border)s;
}
QSlider::groove:horizontal:disabled {
    background: %(slider_track)s;
}
QSlider::sub-page:horizontal:disabled {
    background: %(text_3)s;
}
QSlider::handle:horizontal:disabled {
    background: %(text_3)s;
}
QLabel#FieldLabel {
    color: %(text_2)s;
}
QLabel#FieldHint {
    color: %(text_3)s;
}
QLabel#FieldSuffix {
    color: %(text_3)s;
}
QLineEdit#Input, QPlainTextEdit#Input {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 8px;
    color: %(text)s;
    padding: 0 10px;
    selection-background-color: %(accent_soft)s;
}
QPlainTextEdit#Input {
    padding: 7px 10px;
}
QLineEdit#Input:focus, QPlainTextEdit#Input:focus {
    border: 1px solid %(accent)s;
}
QComboBox#Select {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 8px;
    color: %(text)s;
    padding: 0 28px 0 10px;
}
QComboBox#Select:focus {
    border: 1px solid %(accent)s;
}
QComboBox#Select::drop-down {
    border: none;
    width: 26px;
}
QComboBox#Select QAbstractItemView {
    background: %(surface_2)s;
    border: 1px solid %(border_2)s;
    border-radius: 8px;
    padding: 4px;
    color: %(text)s;
    outline: none;
}
QComboBox#Select QAbstractItemView::item {
    min-height: 28px;
    padding: 0 10px;
    border-radius: 6px;
}
QLabel#RangeValue {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 6px;
    color: %(text)s;
    font-weight: 600;
}
QSlider::groove:horizontal {
    height: 8px;
    background: %(slider_track)s;
    border: 1px solid %(slider_edge)s;
    border-radius: 4px;
}
QSlider::sub-page:horizontal {
    background: %(accent)s;
    border-radius: 4px;
}
QSlider::handle:horizontal {
    width: 16px;
    height: 16px;
    margin: -5px 0;
    border-radius: 8px;
    background: %(accent)s;
}
QLabel#SwitchTitle {
    color: %(text)s;
}
QLabel#SwitchNote {
    color: %(text_3)s;
}

/* ---------- run bar ---------- */
QFrame#RunBar {
    background: %(surface)s;
    border-top: 1px solid %(border)s;
}
QLabel#RunSummary {
    color: %(text_2)s;
}
QLabel#RunStrong {
    color: %(text)s;
    font-weight: 600;
}
QLabel#RunSep {
    color: %(text_3)s;
}
QLabel#RunEst {
    color: %(text_3)s;
}

/* ---------- activity ---------- */
QFrame#ActivityBar,
QFrame#ActivityStrip {
    background: %(surface)s;
    border-top: 1px solid %(border)s;
}
QScrollArea#ActivityRows,
QScrollArea#ActivityFilterScroll,
QWidget#ActivityRowsBody {
    background: transparent;
    border: none;
}
QLabel#ActivityTitle {
    color: %(text_2)s;
    font-weight: 700;
}
QPushButton#ActivityToggle {
    background: transparent;
    border: none;
    border-radius: 7px;
}
QPushButton#ActivityToggle:hover {
    background: %(surface_2)s;
}
QFrame#JobRow {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
}
QFrame#JobRow:hover {
    background: %(surface_3)s;
    border-color: %(border_2)s;
}
QFrame#JobIcon {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: 7px;
}
QFrame#JobIcon[running="true"] {
    background: %(accent_soft)s;
    border-color: %(accent_line)s;
}
QLabel#JobTitle {
    color: %(text)s;
    font-weight: 600;
}
QLabel#JobSub {
    color: %(text_3)s;
}
QLabel#JobState {
    color: %(text_2)s;
}
QLabel#JobProgressText {
    color: %(text_3)s;
}

/* ---------- stage, home ---------- */
QStackedWidget#Stage,
QWidget#Stage,
QWidget#HomeScroll,
QWidget#HomeBody {
    background: %(bg)s;
}
QFrame#HomeHero {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: 12px;
}
QLabel#HomeTitle,
QLabel#HomeStat {
    color: %(text)s;
}
QFrame#HomeCard {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
}
QFrame#HomeSessionRow {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 8px;
}
QLabel#HomeSection {
    color: %(text_3)s;
}
QFrame#SessionCard {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
}

/* ---------- live archive ---------- */
QScrollArea#ArchiveScroll,
QWidget#ArchiveBody {
    background: %(bg)s;
    border: none;
}
QFrame#StatCard {
    background: %(surface)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
}
QLabel#StatKey {
    color: %(text_3)s;
}
QLabel#StatValue {
    color: %(text)s;
}
QScrollArea#FeedScroll,
QWidget#FeedBody {
    background: transparent;
    border: none;
}
QFrame#FeedRow {
    background: transparent;
    border: none;
    border-bottom: 1px solid %(border)s;
}
QFrame#FeedRow:hover {
    background: %(surface_2)s;
}
QLabel#FeedMsg {
    color: %(text_2)s;
}
QLabel#FeedTime,
QLabel#FeedEmpty,
QLabel#CardSub {
    color: %(text_3)s;
}
QLabel#CardTitle {
    color: %(text)s;
    font-weight: 600;
}
QFrame#ArchRow {
    background: transparent;
    border: none;
    border-bottom: 1px solid %(border)s;
}
QLabel#ArchName {
    color: %(text)s;
}
QLabel#ArchSize {
    color: %(text_3)s;
}
QLabel#Tag {
    color: %(text_3)s;
    border: 1px solid %(border)s;
    border-radius: 5px;
    padding: 1px 5px;
    font-size: 9.5px;
    font-weight: 700;
}
QLabel#Tag[active="true"] {
    color: %(accent)s;
    border-color: %(accent_line)s;
    background: %(accent_soft)s;
}
QLabel#Tag[full="true"] {
    color: %(warn)s;
    border-color: %(warn_line)s;
    background: %(warn_soft)s;
}
QLabel#UsageValue {
    color: %(text_3)s;
}

/* ---------- sheets ---------- */
QFrame#SheetCard {
    background: %(surface)s;
    border: 1px solid %(border_2)s;
    border-radius: 14px;
}
QWidget#SheetHead {
    background: transparent;
    border: none;
    border-bottom: 1px solid %(border)s;
}
QLabel#SheetTitle {
    color: %(text)s;
}
QLabel#SheetSub,
QLabel#SheetFootNote {
    color: %(text_3)s;
}
QWidget#SheetBody,
QWidget#SheetList {
    background: transparent;
}
QScrollArea#SheetScroll {
    background: transparent;
    border: none;
}
QFrame#SheetRow {
    background: transparent;
    border: none;
    border-bottom: 1px solid %(border)s;
}
QFrame#SheetRow:hover {
    background: %(surface_2)s;
}
QFrame#SheetIssueBox {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 8px;
}
QWidget#SheetFoot {
    background: %(surface_2)s;
    border: none;
    border-top: 1px solid %(border)s;
}

/* ---------- command palette ---------- */
QFrame#PaletteCard {
    background: %(surface)s;
    border: 1px solid %(border_2)s;
    border-radius: 12px;
}
QWidget#PaletteHead {
    background: transparent;
    border: none;
    border-bottom: 1px solid %(border)s;
}
QLineEdit#PaletteInput {
    background: transparent;
    border: none;
    color: %(text)s;
}
QListWidget#PaletteList {
    background: transparent;
    border: none;
    outline: 0;
    padding: 6px;
}
QListWidget#PaletteList::item {
    height: 30px;
    padding: 5px 10px;
    border-radius: 7px;
    color: %(text_2)s;
}
QListWidget#PaletteList::item:selected {
    background: %(accent_soft)s;
    color: %(text)s;
}
QListWidget#PaletteList::item:hover {
    background: %(surface_2)s;
}
QLabel#PaletteHint,
QLabel#PaletteEmpty {
    color: %(text_3)s;
}

/* ---------- scrollbars ---------- */
QScrollBar:vertical {
    background: transparent;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: %(border_2)s;
    border-radius: 5px;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    height: 10px;
    margin: 0;
}
QScrollBar::handle:horizontal {
    background: %(border_2)s;
    border-radius: 5px;
    min-width: 24px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: transparent;
}
QFrame#EngineCard {
    background: %(surface_2)s;
    border: 1px solid %(border)s;
    border-radius: 10px;
}
"""


def build_qss(theme: Theme) -> str:
    values = {
        "bg": theme.bg,
        "surface": theme.surface,
        "surface_2": theme.surface_2,
        "surface_3": theme.surface_3,
        "border": theme.border,
        "border_2": theme.border_2,
        "text": theme.text,
        "text_2": theme.text_2,
        "text_3": theme.text_3,
        "accent": theme.accent,
        "accent_ink": theme.accent_ink,
        "accent_soft": theme.accent_soft,
        "accent_line": theme.accent_line,
        "accent_hover": _lighten(theme.accent),
        "accent_ink_soft": _alpha(theme.accent_ink, 36),
        "danger": theme.danger,
        "danger_soft": _alpha(theme.danger, 31),
        "danger_line": _alpha(theme.danger, 96),
        "warn": theme.warn,
        "warn_soft": _alpha(theme.warn, 26),
        "warn_line": _alpha(theme.warn, 90),
        "ok": theme.ok,
        "info": theme.info,
        "slider_track": theme.slider_track,
        "slider_edge": theme.slider_edge,
    }
    return _TEMPLATE % values
