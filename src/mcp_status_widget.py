# Pixem
# Copyright 2026 - Ricardo Quesada

"""Status-bar MCP indicator chip and recent tool-call popover."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from enum import StrEnum

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

__all__ = [
    "McpCallRecord",
    "McpServerState",
    "McpStatusButton",
    "McpStatusPopover",
]

MAX_CALL_HISTORY: int = 30
ACTIVE_PULSE_MS: int = 1500


class McpServerState(StrEnum):
    """Runtime status of the local Streamable HTTP MCP server."""

    DISABLED = "disabled"
    LISTENING = "listening"
    ACTIVE = "active"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class McpCallRecord:
    """Telemetry record for one MCP tool invocation.

    Attributes:
        timestamp_str: Local wall-clock ``HH:MM:SS`` string.
        tool_name: Registered Pixem MCP tool name.
        args_preview: Truncated JSON/argument preview string.
        elapsed_ms: Round-trip duration in milliseconds.
        success: True if the tool succeeded without error.
        error_text: Error description when ``success`` is False, or empty string.
    """

    timestamp_str: str
    tool_name: str
    args_preview: str
    elapsed_ms: float
    success: bool
    error_text: str = ""


_STATE_COLORS: dict[McpServerState, str] = {
    McpServerState.DISABLED: "#8c8c94",
    McpServerState.LISTENING: "#2e8b57",
    McpServerState.ACTIVE: "#2563eb",
    McpServerState.ERROR: "#d9534f",
}


def _make_dot_icon(color_hex: str, size: int = 10) -> QIcon:
    """Renders a crisp circular status dot icon."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color_hex))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pixmap)


class McpStatusButton(QToolButton):
    """Compact permanent status-bar pill indicating MCP server state and activity."""

    def __init__(self, parent: QWidget | None = None):
        """Initializes the MCP chip in the disabled state."""
        super().__init__(parent)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setText("MCP")

        self._state: McpServerState = McpServerState.DISABLED
        self._port: int = 8123
        self._error_message: str = ""
        self._pulse_timer = QTimer(self)
        self._pulse_timer.setSingleShot(True)
        self._pulse_timer.setInterval(ACTIVE_PULSE_MS)
        self._pulse_timer.timeout.connect(self._on_pulse_expired)

        self._dot_icons = {
            state: _make_dot_icon(hex_color) for state, hex_color in _STATE_COLORS.items()
        }
        self._refresh_visuals()

    @property
    def server_state(self) -> McpServerState:
        """Current ``McpServerState`` displayed by this button."""
        return self._state

    @property
    def port(self) -> int:
        """Active or configured localhost TCP port."""
        return self._port

    @property
    def error_message(self) -> str:
        """Latest startup error text, or empty string."""
        return self._error_message

    def set_server_state(
        self,
        state: McpServerState,
        *,
        port: int | None = None,
        error_message: str = "",
    ) -> None:
        """Updates the displayed server state, port, and optional error text."""
        if port is not None:
            self._port = int(port)
        self._state = state
        self._error_message = error_message if state == McpServerState.ERROR else ""
        if state != McpServerState.ACTIVE:
            self._pulse_timer.stop()
        self._refresh_visuals()

    def pulse_activity(self) -> None:
        """Briefly flashes the active blue indicator after a tool call arrives."""
        if self._state in (McpServerState.LISTENING, McpServerState.ACTIVE):
            self._state = McpServerState.ACTIVE
            self._refresh_visuals()
            self._pulse_timer.start()

    def _on_pulse_expired(self) -> None:
        if self._state == McpServerState.ACTIVE:
            self._state = McpServerState.LISTENING
            self._refresh_visuals()

    def _refresh_visuals(self) -> None:
        self.setIcon(self._dot_icons[self._state])
        if self._state == McpServerState.DISABLED:
            self.setToolTip(self.tr("MCP Server: Off (click to configure or start)"))
        elif self._state == McpServerState.LISTENING:
            self.setToolTip(
                self.tr("MCP Server: Listening on http://127.0.0.1:{}/mcp").format(self._port)
            )
        elif self._state == McpServerState.ACTIVE:
            self.setToolTip(
                self.tr("MCP Server: Active on http://127.0.0.1:{}/mcp").format(self._port)
            )
        else:
            detail = f" — {self._error_message}" if self._error_message else ""
            self.setToolTip(self.tr("MCP Server: Error{}").format(detail))


class McpStatusPopover(QFrame):
    """Anchored popup showing MCP endpoint info, Start/Stop toggle, and call log."""

    start_requested = Signal(int)
    stop_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        """Initializes the popover widget."""
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Raised)
        self.setMinimumWidth(400)
        self.setMaximumWidth(500)

        self._state: McpServerState = McpServerState.DISABLED
        self._port: int = 8123
        self._error_message: str = ""
        self._history: deque[McpCallRecord] = deque(maxlen=MAX_CALL_HISTORY)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        header_row = QHBoxLayout()
        self._status_label = QLabel("")
        self._status_label.setStyleSheet("font-weight: 600;")
        header_row.addWidget(self._status_label, stretch=1)

        self._toggle_btn = QPushButton(self.tr("Start MCP Server"), self)
        self._toggle_btn.clicked.connect(self._on_toggle_clicked)
        header_row.addWidget(self._toggle_btn)
        layout.addLayout(header_row)

        self._endpoint_label = QLabel("")
        self._endpoint_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._endpoint_label.setStyleSheet("font-family: monospace; font-size: 11px;")
        layout.addWidget(self._endpoint_label)

        copy_row = QHBoxLayout()
        self._copy_url_btn = QPushButton(self.tr("Copy Endpoint URL"), self)
        self._copy_url_btn.clicked.connect(self._on_copy_url)
        copy_row.addWidget(self._copy_url_btn)

        self._copy_cli_btn = QPushButton(self.tr("Copy Claude Code Command"), self)
        self._copy_cli_btn.clicked.connect(self._on_copy_cli)
        copy_row.addWidget(self._copy_cli_btn)
        copy_row.addStretch(1)
        layout.addLayout(copy_row)

        log_header = QLabel(self.tr("Recent Tool Calls:"))
        log_header.setStyleSheet("font-weight: 600; margin-top: 4px;")
        layout.addWidget(log_header)

        self._call_list = QListWidget(self)
        self._call_list.setMaximumHeight(180)
        layout.addWidget(self._call_list)

        self._sync_ui()

    @property
    def call_history(self) -> tuple[McpCallRecord, ...]:
        """Chronological tuple of recent ``McpCallRecord`` entries."""
        return tuple(self._history)

    def endpoint_url(self) -> str:
        """Returns the localhost Streamable HTTP MCP endpoint URL."""
        return f"http://127.0.0.1:{self._port}/mcp"

    def set_server_state(
        self,
        state: McpServerState,
        *,
        port: int | None = None,
        error_message: str = "",
    ) -> None:
        """Updates server status and refreshes popover controls."""
        if port is not None:
            self._port = int(port)
        self._state = state
        self._error_message = error_message if state == McpServerState.ERROR else ""
        self._sync_ui()

    def record_call(self, record: McpCallRecord) -> None:
        """Appends a tool call record to the bounded history and refreshes the list."""
        self._history.append(record)
        self._rebuild_call_list()

    def _sync_ui(self) -> None:
        url = self.endpoint_url()
        self._endpoint_label.setText(url)

        if self._state == McpServerState.DISABLED:
            self._status_label.setText(self.tr("MCP Server: Off"))
            self._toggle_btn.setText(self.tr("Start MCP Server"))
        elif self._state in (McpServerState.LISTENING, McpServerState.ACTIVE):
            self._status_label.setText(self.tr("MCP Server: Running (port {})").format(self._port))
            self._toggle_btn.setText(self.tr("Stop MCP Server"))
        else:
            err = self._error_message or self.tr("Unknown error")
            self._status_label.setText(self.tr("MCP Server: Error ({})").format(err))
            self._toggle_btn.setText(self.tr("Start MCP Server"))

        self._rebuild_call_list()

    def _rebuild_call_list(self) -> None:
        self._call_list.clear()
        if not self._history:
            placeholder = QListWidgetItem(self.tr("No MCP tool calls yet."))
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self._call_list.addItem(placeholder)
            return

        for rec in reversed(self._history):
            mark = "✓" if rec.success else "✕"
            text = f"{rec.timestamp_str}  {mark}  {rec.tool_name} ({rec.elapsed_ms:.0f} ms)"
            item = QListWidgetItem(text)
            if not rec.success:
                item.setForeground(QColor("#d9534f"))
            tooltip_parts = [f"Tool: {rec.tool_name}"]
            if rec.args_preview:
                tooltip_parts.append(f"Args: {rec.args_preview}")
            if rec.error_text:
                tooltip_parts.append(f"Error: {rec.error_text}")
            item.setToolTip("\n".join(tooltip_parts))
            self._call_list.addItem(item)

    def _on_toggle_clicked(self) -> None:
        if self._state in (McpServerState.LISTENING, McpServerState.ACTIVE):
            self.stop_requested.emit()
        else:
            self.start_requested.emit(self._port)

    def _on_copy_url(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.endpoint_url())

    def _on_copy_cli(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(f"claude mcp add --transport http pixem {self.endpoint_url()}")

    def show_above_widget(self, anchor: QWidget) -> None:
        """Positions the popover directly above ``anchor`` and shows it."""
        self.adjustSize()
        size = self.sizeHint()
        width = max(self.minimumWidth(), min(self.maximumWidth(), size.width()))
        height = max(220, size.height() + 8)
        self.resize(width, height)

        global_top_right = anchor.mapToGlobal(QPoint(anchor.width(), 0))
        x = max(8, global_top_right.x() - width)
        y = max(8, global_top_right.y() - height - 6)
        self.move(x, y)
        self.show()
