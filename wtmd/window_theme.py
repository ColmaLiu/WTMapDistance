"""Appearance of the control window. Game overlays have their own styling."""

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QLabel, QWidget


def map_icon() -> QIcon:
    tile = QPixmap(72, 72)
    tile.fill(Qt.GlobalColor.transparent)
    painter = QPainter(tile)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#f4ca65"))
    painter.drawRoundedRect(QRectF(1, 1, 70, 70), 15, 15)
    pen = QPen(QColor("#2b2920"), 3.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath(QPointF(14, 23))
    for x, y in ((29, 18), (43, 24), (58, 19), (58, 48), (43, 54), (29, 48), (14, 53)):
        path.lineTo(x, y)
    path.closeSubpath()
    painter.drawPath(path)
    painter.drawLine(29, 18, 29, 48)
    painter.drawLine(43, 24, 43, 54)
    painter.end()
    return QIcon(tile)


def heading(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("sectionTitle")
    return label


def style_state(widget: QWidget, state: str) -> None:
    if widget.property("state") != state:
        widget.setProperty("state", state)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def apply_window_theme(widget: QWidget) -> None:
    palette = widget.palette()
    roles = QPalette.ColorRole
    for role, color in (
        (roles.Window, "#1c2126"), (roles.WindowText, "#edf1f2"),
        (roles.Base, "#181d21"), (roles.Text, "#edf1f2"),
        (roles.Button, "#30373d"), (roles.ButtonText, "#edf1f2"),
        (roles.Highlight, "#f4ca65"), (roles.HighlightedText, "#252119"),
        (roles.PlaceholderText, "#9ba5ac"),
    ):
        palette.setColor(role, QColor(color))
    for role in (roles.WindowText, roles.Text, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor("#89939a"))
    widget.setPalette(palette)
    widget.setFont(QFont("Microsoft YaHei UI", 10))
    widget.setStyleSheet(_STYLE)


_STYLE = """
QWidget#workspace, QTabWidget::pane, QScrollArea#measurementScroll, QScrollArea#settingsScroll, QWidget#settingsContent {
    background: #1c2126;
}
QLabel { background: transparent; color: #edf1f2; }
QLabel#windowHeading { font-size: 21px; font-weight: 600; }
QLabel#monitorState {
    color: #b4bec4; background: #2b3238; border-radius: 4px; padding: 5px 11px;
}
QLabel#monitorState[state=active] { color: #a1e4cd; background: #253b35; }
QLabel#monitorState[state=error] { color: #ffc4a2; background: #483229; }
QTabWidget::pane { border: 0; border-top: 1px solid #3a4147; top: -1px; }
QTabBar::tab {
    background: transparent; color: #abb5bd; padding: 7px 15px 8px;
    border-bottom: 2px solid transparent; margin-right: 8px;
}
QTabBar::tab:selected { color: #f4ca65; border-bottom-color: #f4ca65; font-weight: 600; }
QTabBar::tab:hover:!selected { color: #f1f3f4; background: #292f34; }
QTabBar::tab:focus { background: #323a3f; }
QFrame#mapPanel, QFrame#resultPanel, QFrame#settingsSection {
    background: #242a30; border: 1px solid #3c444b; border-radius: 7px;
}
QFrame#divider { background: #3e464c; }
QLabel#sectionTitle { font-size: 15px; font-weight: 600; color: #e6e9eb; }
QLabel#distanceValue {
    font-family: "Segoe UI", sans-serif; font-size: 52px; font-weight: 600; color: #f4ca65;
}
QLabel#distanceUnit { font-size: 19px; color: #d7c187; }
QLabel#mapLegend, QLabel#sectionHint, QLabel#readingState, QLabel#fieldCaption {
    color: #b2bbc1;
}
QLabel#fieldCaption, QLabel#mapLegend { font-size: 12px; }
QLabel#fieldValue { color: #edf1f2; font-size: 14px; }
QLabel#readingState[state=error], QLabel#settingsFeedback[state=error] { color: #ffc39c; }
QLabel#settingsFeedback[state=dirty] { color: #f4ca65; }
QLabel#settingsFeedback[state=success] { color: #a1e4cd; }
QPushButton {
    min-height: 21px; padding: 3px 12px; border: 1px solid #56616a;
    border-radius: 4px; background: #30373d; color: #edf1f2;
}
QPushButton:hover { background: #3b4349; border-color: #7b8892; }
QPushButton:pressed { background: #252b30; }
QPushButton:focus, QSpinBox:focus, QDoubleSpinBox:focus, QKeySequenceEdit:focus, QComboBox:focus {
    border-color: #f4ca65;
}
QPushButton#saveSettings { color: #24211b; background: #f4ca65; border-color: #f4ca65; font-weight: 600; }
QPushButton#saveSettings:hover { background: #f8d789; }
QPushButton:disabled { color: #939ba0; border-color: #3e474d; background: #292f34; }
QCheckBox { spacing: 8px; color: #edf1f2; }
QCheckBox:disabled { color: #939ba0; }
QSpinBox, QDoubleSpinBox, QKeySequenceEdit, QComboBox {
    background: #191e22; color: #edf1f2; border: 1px solid #59636b; border-radius: 4px;
    padding: 3px 6px; min-height: 21px;
}
QSpinBox:disabled, QDoubleSpinBox:disabled { color: #96a0a7; background: #292e33; border-color: #424a51; }
QPlainTextEdit#eventLog { background: #171c20; color: #d4dbdf; border: 1px solid #3c444b; padding: 9px; }
QScrollArea#settingsScroll { border: 0; }
QFrame#settingsFooter { background: #1c2126; }
"""
