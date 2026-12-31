# Pixem
# Copyright 2026 - Ricardo Quesada

"""Pre-flight issues status-bar pill, anchored popover, and canvas spotlight banner."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from embroidery.checks import DesignIssue, IssueSeverity, PreFlightReport

__all__ = [
    "IssueSpotlightBanner",
    "IssuesPopover",
    "IssuesStatusButton",
]


def _severity_badge_text(severity: IssueSeverity) -> str:
    """Returns a compact Unicode indicator for ``severity``."""
    if severity == IssueSeverity.ERROR:
        return "✕"
    if severity == IssueSeverity.WARNING:
        return "⚠"
    return "ℹ"


def _severity_color_hex(severity: IssueSeverity) -> str:
    """Returns a high-contrast accent hex color for ``severity``."""
    if severity == IssueSeverity.ERROR:
        return "#d9534f"
    if severity == IssueSeverity.WARNING:
        return "#e67e22"
    return "#3498db"


class IssuesStatusButton(QToolButton):
    """Status-bar pill displaying live pre-flight issue counts and severity state."""

    def __init__(self, parent: QWidget | None = None):
        """Initializes the status pill in its clean/ready state."""
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._report: PreFlightReport | None = None
        self.set_report(None)

    @property
    def report(self) -> PreFlightReport | None:
        """Latest ``PreFlightReport`` reflected on the pill, or None."""
        return self._report

    def set_report(self, report: PreFlightReport | None) -> None:
        """Updates pill text, tooltip, and accent style from ``report``."""
        self._report = report
        if report is None or report.total_count == 0:
            self.setText(self.tr("✓ Ready"))
            self.setToolTip(self.tr("Pre-flight checks passed (click for details)"))
            self.setStyleSheet(
                "QToolButton { color: #2e8b57; font-weight: 600; padding: 1px 6px; }"
            )
            return

        total = report.total_count
        noun = self.tr("issue") if total == 1 else self.tr("issues")
        if report.error_count > 0:
            self.setText(f"✕ {total} {noun}")
            self.setStyleSheet(
                "QToolButton { color: #d9534f; font-weight: 600; padding: 1px 6px; }"
            )
        elif report.warning_count > 0:
            self.setText(f"⚠ {total} {noun}")
            self.setStyleSheet(
                "QToolButton { color: #d97706; font-weight: 600; padding: 1px 6px; }"
            )
        else:
            self.setText(f"ℹ {total} {noun}")
            self.setStyleSheet(
                "QToolButton { color: #2563eb; font-weight: 600; padding: 1px 6px; }"
            )

        summary_lines = [
            f"{_severity_badge_text(issue.severity)} {issue.title}" for issue in report.issues[:6]
        ]
        if total > 6:
            summary_lines.append(self.tr("… and {} more").format(total - 6))
        self.setToolTip("\n".join(summary_lines))


class IssuesPopover(QFrame):
    """Anchored popup listing pre-flight design issues with Show and Fix actions."""

    issue_selected = Signal(object)  # emits DesignIssue
    fix_requested = Signal(object)  # emits DesignIssue

    def __init__(self, parent: QWidget | None = None):
        """Initializes the popup frame."""
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Raised)
        self.setMinimumWidth(380)
        self.setMaximumWidth(480)
        self.setMaximumHeight(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(6)

        header_row = QHBoxLayout()
        self._header_label = QLabel(self.tr("Pre-Flight Checks"))
        self._header_label.setStyleSheet("font-weight: 600;")
        header_row.addWidget(self._header_label)
        header_row.addStretch(1)
        self._peak_label = QLabel("")
        self._peak_label.setStyleSheet("color: gray; font-size: 11px;")
        header_row.addWidget(self._peak_label)
        root.addLayout(header_row)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._list_container = QWidget()
        self._list_layout = QVBoxLayout(self._list_container)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(6)
        self._scroll.setWidget(self._list_container)
        root.addWidget(self._scroll)

    def set_report(self, report: PreFlightReport | None) -> None:
        """Rebuilds issue rows for ``report``."""
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        if report is None:
            self._header_label.setText(self.tr("Pre-Flight Checks"))
            self._peak_label.setText("")
            empty = QLabel(self.tr("Open a project with stitches to run pre-flight checks."))
            empty.setWordWrap(True)
            self._list_layout.addWidget(empty)
            self._list_layout.addStretch(1)
            return

        peak = report.density.peak_mm_per_mm2
        self._peak_label.setText(
            self.tr("Peak density: {:.1f} mm/mm²").format(peak) if peak > 0.0 else ""
        )

        if report.total_count == 0:
            self._header_label.setText(self.tr("Pre-Flight Checks — All Clear"))
            ok_label = QLabel(
                self.tr("✓ No hoop, stitch-length, trim, or density issues detected.")
            )
            ok_label.setWordWrap(True)
            ok_label.setStyleSheet("color: #2e8b57; padding: 6px 2px;")
            self._list_layout.addWidget(ok_label)
            self._list_layout.addStretch(1)
            return

        self._header_label.setText(self.tr("Pre-Flight Checks ({})").format(report.total_count))
        for issue in report.issues:
            self._list_layout.addWidget(self._build_issue_row(issue))
        self._list_layout.addStretch(1)

    def _build_issue_row(self, issue: DesignIssue) -> QFrame:
        row = QFrame(self._list_container)
        row.setFrameShape(QFrame.Shape.StyledPanel)
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(8, 6, 8, 6)
        row_layout.setSpacing(4)

        top_row = QHBoxLayout()
        top_row.setSpacing(6)
        badge = QLabel(_severity_badge_text(issue.severity))
        badge.setStyleSheet(f"color: {_severity_color_hex(issue.severity)}; font-weight: 700;")
        top_row.addWidget(badge)

        title_lbl = QLabel(issue.title)
        title_lbl.setWordWrap(True)
        title_lbl.setStyleSheet("font-weight: 600;")
        title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top_row.addWidget(title_lbl, stretch=1)
        row_layout.addLayout(top_row)

        detail_lbl = QLabel(issue.detail)
        detail_lbl.setWordWrap(True)
        detail_lbl.setStyleSheet("color: palette(placeholder-text); font-size: 11px;")
        row_layout.addWidget(detail_lbl)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(6)
        actions_row.addStretch(1)

        if issue.spots:
            show_btn = QPushButton(self.tr("Show on Canvas"))
            show_btn.clicked.connect(lambda _checked=False, item=issue: self._emit_show(item))
            actions_row.addWidget(show_btn)

        if issue.fix_action is not None:
            fix_btn = QPushButton(issue.fix_label or self.tr("Fix"))
            fix_btn.clicked.connect(lambda _checked=False, item=issue: self._emit_fix(item))
            actions_row.addWidget(fix_btn)

        if issue.spots or issue.fix_action is not None:
            row_layout.addLayout(actions_row)

        return row

    def _emit_show(self, issue: DesignIssue) -> None:
        self.hide()
        self.issue_selected.emit(issue)

    def _emit_fix(self, issue: DesignIssue) -> None:
        self.hide()
        self.fix_requested.emit(issue)

    def show_above_widget(self, anchor: QWidget) -> None:
        """Positions the popover directly above ``anchor`` and shows it."""
        self.adjustSize()
        size = self.sizeHint()
        width = max(self.minimumWidth(), min(self.maximumWidth(), size.width()))
        height = min(self.maximumHeight(), max(110, size.height() + 8))
        self.resize(width, height)

        global_top_right = anchor.mapToGlobal(QPoint(anchor.width(), 0))
        x = max(8, global_top_right.x() - width)
        y = max(8, global_top_right.y() - height - 6)
        self.move(x, y)
        self.show()


class IssueSpotlightBanner(QFrame):
    """Floating overlay banner inside ``Canvas`` while spotlighting an issue spot."""

    prev_requested = Signal()
    next_requested = Signal()
    fix_requested = Signal(object)  # emits DesignIssue
    close_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        """Initializes the compact floating spotlight callout."""
        super().__init__(parent)
        self.setObjectName("issue_spotlight_banner")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "#issue_spotlight_banner {"
            " background-color: rgba(24, 24, 28, 235);"
            " border: 1px solid rgba(255, 255, 255, 80);"
            " border-radius: 6px;"
            "}"
            "#issue_spotlight_banner QLabel { color: #f5f5f5; }"
        )
        self._issue: DesignIssue | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 8, 6)
        layout.setSpacing(8)

        self._badge_label = QLabel("")
        self._badge_label.setStyleSheet("font-weight: 700;")
        layout.addWidget(self._badge_label)

        self._message_label = QLabel("")
        self._message_label.setMaximumWidth(420)
        layout.addWidget(self._message_label)

        self._counter_label = QLabel("")
        self._counter_label.setStyleSheet("color: #c0c0c8;")
        layout.addWidget(self._counter_label)

        self._prev_btn = QToolButton(self)
        self._prev_btn.setText("◀")
        self._prev_btn.setToolTip(self.tr("Previous Issue Spot"))
        self._prev_btn.clicked.connect(self.prev_requested.emit)
        layout.addWidget(self._prev_btn)

        self._next_btn = QToolButton(self)
        self._next_btn.setText("▶")
        self._next_btn.setToolTip(self.tr("Next Issue Spot"))
        self._next_btn.clicked.connect(self.next_requested.emit)
        layout.addWidget(self._next_btn)

        self._fix_btn = QPushButton(self.tr("Fix"), self)
        self._fix_btn.clicked.connect(self._on_fix_clicked)
        layout.addWidget(self._fix_btn)

        self._close_btn = QToolButton(self)
        self._close_btn.setText("✕")
        self._close_btn.setToolTip(self.tr("Close Spotlight (Esc)"))
        self._close_btn.clicked.connect(self.close_requested.emit)
        layout.addWidget(self._close_btn)

        self.setVisible(False)

    def set_spotlight(self, issue: DesignIssue | None, spot_index: int) -> None:
        """Updates banner labels and controls for ``issue`` at ``spot_index``."""
        self._issue = issue
        if issue is None or not issue.spots:
            self.setVisible(False)
            return

        total_spots = len(issue.spots)
        clamped_idx = max(0, min(spot_index, total_spots - 1))
        spot = issue.spots[clamped_idx]

        color = _severity_color_hex(issue.severity)
        self._badge_label.setText(_severity_badge_text(issue.severity))
        self._badge_label.setStyleSheet(f"color: {color}; font-weight: 700;")
        self._message_label.setText(spot.label or issue.title)
        self._message_label.setToolTip(issue.detail)
        self._counter_label.setText(f"{clamped_idx + 1}/{total_spots}")

        has_multiple = total_spots > 1
        self._prev_btn.setVisible(has_multiple)
        self._next_btn.setVisible(has_multiple)
        self._counter_label.setVisible(has_multiple)

        has_fix = issue.fix_action is not None
        self._fix_btn.setVisible(has_fix)
        if has_fix:
            self._fix_btn.setText(issue.fix_label or self.tr("Fix"))

        self.adjustSize()
        self.setVisible(True)

    def _on_fix_clicked(self) -> None:
        if self._issue is not None:
            self.fix_requested.emit(self._issue)
