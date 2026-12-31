# Pixem
# Copyright 2025 Ricardo Quesada
"""Project open/save, image import, export, and background parsing controller."""

from __future__ import annotations

import contextlib
import copy
import logging
import os.path
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path as FilePath
from typing import TYPE_CHECKING, override

import shiboken6
from PySide6.QtCore import (
    QCoreApplication,
    QMimeData,
    QObject,
    QPointF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QDropEvent, QImage
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QProgressDialog

import image_utils
from document import Document
from embroidery import (
    CUSTOM_FABRIC_PRESET_ID,
    SUPPORTED_MACHINE_FORMATS,
    EmbroideryExportError,
    apply_fabric_preset,
)
from embroidery.exporter import SUPPORTED_EXTENSIONS
from embroidery_export_dialog import EmbroideryExportOptionsDialog
from image_import_dialog import ImageImportOptionsDialog
from image_parser import ImageParser, ParseCancelledError
from layer import ImageLayer, Layer
from partition import Partition
from preferences import Preferences, get_global_preferences
from qt_gc_guard import dispose_dialog
from state import State

if TYPE_CHECKING:
    from main_window import MainWindow

logger = logging.getLogger(__name__)

_FILTER_EXTENSION_RE = re.compile(r"\*\.([a-z0-9]+)")
DROPPABLE_PROJECT_EXTENSIONS: frozenset[str] = frozenset({".pixemproj"})
DROPPABLE_IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif"}
)
DROPPED_POSITION_MIN_MM = -5000.0
DROPPED_POSITION_MAX_MM = 5000.0
PROGRESS_DIALOG_DELAY_MS = 250
PROGRESS_THROTTLE_S = 0.05
PROGRESS_SCALE = 1000


def default_image_layer_name(filename: str, fallback_index: int) -> str:
    """Build a default layer name from an imported image filename.

    Args:
        filename: Source filesystem path of the imported image.
        fallback_index: 1-based fallback index when the filename stem is empty.

    Returns:
        Stripped filename stem when non-empty, otherwise ``ImageLayer <index>``.
    """
    stem = FilePath(filename).stem.strip()
    return stem if stem else f"ImageLayer {fallback_index}"


class ParseImageWorkerSignals(QObject):
    """Qt signals emitted during and after background image parsing."""

    finished = Signal(dict)
    error = Signal(str)
    progress = Signal(int, int, int, int, str)
    cancelled = Signal()


class ParseImageWorker(QRunnable):
    """Background runnable that segments a layer QImage into color partitions."""

    def __init__(self, image: QImage, bg_color: QColor | None):
        """Initializes the instance.

        Args:
            image: Layer bitmap image to partition.
            bg_color: Canvas background color treated as transparent, or ``None``.
        """
        super().__init__()
        self.image = image
        self.bg_color = bg_color
        self.signals = ParseImageWorkerSignals()
        self._cancelled = threading.Event()

    def cancel(self) -> None:
        """Marks the worker cancelled so parsing stops cooperatively."""
        self._cancelled.set()

    @override
    def run(self) -> None:
        last_emit_time = 0.0

        def on_progress(
            done_pixels: int,
            total_pixels: int,
            color_index: int,
            total_colors: int,
            color_hex: str,
        ) -> None:
            nonlocal last_emit_time
            if self._cancelled.is_set():
                return
            now = time.monotonic()
            is_boundary = color_index <= 1 or done_pixels >= total_pixels or not color_hex
            if is_boundary or (now - last_emit_time) >= PROGRESS_THROTTLE_S:
                last_emit_time = now
                self.signals.progress.emit(
                    done_pixels, total_pixels, color_index, total_colors, color_hex
                )

        try:
            if self._cancelled.is_set():
                self.signals.cancelled.emit()
                return
            parser = ImageParser(
                self.image,
                self.bg_color,
                cancel_event=self._cancelled,
                progress_callback=on_progress,
            )
            if self._cancelled.is_set():
                self.signals.cancelled.emit()
                return
            self.signals.finished.emit(parser.partitions)
        except ParseCancelledError:
            self.signals.cancelled.emit()
        except Exception as exc:  # noqa: BLE001
            # Worker runnable must emit errors across threads.
            if not self._cancelled.is_set():
                self.signals.error.emit(str(exc))


class ProjectIOController:
    """Handles project open/save, drag-drop import, exports, and image parsing workers."""

    def __init__(
        self,
        window: MainWindow,
        prefs_getter: Callable[[], Preferences] = get_global_preferences,
    ):
        """Initializes the controller bound to ``window`` and a preference lookup."""
        self._window = window
        self._prefs_getter = prefs_getter
        self.active_workers: set[ParseImageWorker] = set()
        self._worker_cancel_callbacks: dict[ParseImageWorker, Callable[[], None]] = {}
        self._progress_dialog: QProgressDialog | None = None
        self._progress_timer: QTimer | None = None

    @staticmethod
    def extract_droppable_paths(mime_data: QMimeData | None) -> list[str]:
        """Returns local file paths from ``mime_data`` with supported extensions."""
        if mime_data is None or not mime_data.hasUrls():
            return []
        valid: list[str] = []
        allowed = DROPPABLE_PROJECT_EXTENSIONS | DROPPABLE_IMAGE_EXTENSIONS
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            local_path = url.toLocalFile()
            if not local_path:
                continue
            _, ext = os.path.splitext(local_path)
            if ext.lower() in allowed:
                valid.append(local_path)
        return valid

    def find_open_document_index(self, filename: str) -> int | None:
        """Returns the tab index matching ``filename``, or None if not open."""
        target = os.path.realpath(os.path.abspath(filename))
        tabs = self._window._tab_widget
        for i in range(tabs.count()):
            doc = tabs.widget(i)
            if isinstance(doc, Document) and doc.state.project_filename:
                existing = os.path.realpath(os.path.abspath(doc.state.project_filename))
                if existing == target:
                    return i
        return None

    def open_filename(self, filename: str) -> None:
        """Opens an existing ``.pixemproj`` file or focuses its already-open tab."""
        win = self._window
        existing_idx = self.find_open_document_index(filename)
        if existing_idx is not None:
            win._tab_widget.setCurrentIndex(existing_idx)
            win.statusBar().showMessage(
                QCoreApplication.translate(
                    "MainWindow", "Switched to already open project {}"
                ).format(os.path.basename(filename)),
                3000,
            )
            return

        try:
            state = State.load_from_filename(filename)
            if state is None:
                logger.warning("Failed to load state from filename %s", filename)
                QMessageBox.warning(
                    win,
                    QCoreApplication.translate("MainWindow", "Error loading project"),
                    QCoreApplication.translate(
                        "MainWindow", "Failed to load project from {}"
                    ).format(filename),
                )
                return
            win._create_document(state, filename)
        except Exception:
            # UI boundary catch so unexpected load errors show an alert dialog.
            logger.exception("Failed to load project from %s", filename)
            QMessageBox.warning(
                win,
                QCoreApplication.translate("MainWindow", "Error loading project"),
                QCoreApplication.translate("MainWindow", "Failed to load project from {}").format(
                    filename
                ),
            )
            return

        self._prefs_getter().add_recent_file(filename)
        win._populate_recent_menu()

    def _load_image_layer_for_import(
        self,
        filename: str,
        *,
        interactive: bool,
        crop_to_content: bool | None = None,
    ) -> ImageLayer | None:
        """Loads an image file, optionally showing ``ImageImportOptionsDialog``."""
        win = self._window
        raw_image = QImage(filename)
        if raw_image.isNull():
            logger.warning("Could not open image file: %s", filename)
            QMessageBox.warning(
                win,
                QCoreApplication.translate("MainWindow", "Error"),
                QCoreApplication.translate("MainWindow", "Could not open image file: {}").format(
                    filename
                ),
            )
            return None

        prefs = self._prefs_getter()
        if interactive:
            default_palette = (
                win.state.thread_palette if win.state is not None else prefs.get_thread_palette()
            )
            default_palette = (
                win.state.thread_palette if win.state is not None else prefs.get_thread_palette()
            )
            dialog = ImageImportOptionsDialog(
                raw_image,
                filename=filename,
                default_crop_to_content=prefs.get_crop_to_content_on_import(),
                default_palette_id=default_palette,
                parent=win,
            )
            try:
                if dialog.exec() != QDialog.DialogCode.Accepted:
                    return None
                should_crop = dialog.crop_to_content
                final_image = dialog.result_image()
            finally:
                dispose_dialog(dialog)
            prefs.set_crop_to_content_on_import(should_crop)
        else:
            should_crop = (
                prefs.get_crop_to_content_on_import()
                if crop_to_content is None
                else bool(crop_to_content)
            )
            final_image = image_utils.crop_image_to_content(raw_image) if should_crop else raw_image

        return ImageLayer(final_image, image_file_name=filename)

    def open_file(
        self,
        filename: str,
        *,
        interactive: bool = False,
        crop_to_content: bool | None = None,
    ) -> None:
        """Opens a project file or imports an image file as a new project."""
        if not filename:
            return

        win = self._window
        _, ext = os.path.splitext(filename)
        if ext.lower() == ".pixemproj":
            self.open_filename(filename)
            return

        layer = self._load_image_layer_for_import(
            filename,
            interactive=interactive,
            crop_to_content=crop_to_content,
        )
        if layer is None:
            return
        bg_color = QColor(self._prefs_getter().get_canvas_background_color_name())
        layer.name = default_image_layer_name(filename, 1)

        def on_parsed(layer_obj: Layer) -> None:
            state = State()
            doc = win._create_document(state, None)
            doc.state.add_layer(layer_obj)

        self.parse_layer_asynchronously(
            layer,
            bg_color,
            on_parsed,
        )

    def resolve_file_dialog_dir(self, *, prefer_image_dir: bool = False) -> str:
        """Returns the best starting directory for open/save file dialogs."""
        prefs = self._prefs_getter()
        state = self._window.state
        proj_dir = (
            os.path.dirname(state.project_filename) if state and state.project_filename else ""
        )
        candidates = (
            (prefs.get_last_image_dir(), proj_dir, prefs.get_last_project_dir())
            if prefer_image_dir
            else (proj_dir, prefs.get_last_project_dir())
        )
        for candidate in candidates:
            if candidate and os.path.isdir(candidate):
                return candidate
        return ""

    def on_file_open(self) -> None:
        """Prompts the user for a project or image file and opens it."""
        win = self._window
        options = QFileDialog.Options()
        start_dir = self.resolve_file_dialog_dir()
        filename, _ = QFileDialog.getOpenFileName(
            win,
            QCoreApplication.translate("MainWindow", "Open File"),
            start_dir,
            QCoreApplication.translate(
                "MainWindow",
                "All Supported Files (*.pixemproj *.png *.jpg *.jpeg *.bmp *.webp *.gif);;"
                "Pixem project (*.pixemproj);;All files (*)",
            ),
            options=options,
        )
        if filename:
            prefs = self._prefs_getter()
            parent_dir = os.path.dirname(filename)
            if os.path.splitext(filename)[1].lower() == ".pixemproj":
                prefs.set_last_project_dir(parent_dir)
            else:
                prefs.set_last_image_dir(parent_dir)
            self.open_file(filename, interactive=True)
        else:
            logger.warning("Could not open file. Invalid filename")

    def save_document(self, doc: Document) -> bool:
        """Saves ``doc`` to its existing path, or prompts for one if untitled."""
        filename = doc.state.project_filename
        if filename is None:
            return self.save_document_as(doc)
        if not doc.state.save_to_filename(filename):
            win = self._window
            QMessageBox.critical(
                win,
                QCoreApplication.translate("MainWindow", "Error"),
                QCoreApplication.translate("MainWindow", "Could not save project to {}").format(
                    filename
                ),
            )
            return False
        return True

    def save_document_as(self, doc: Document) -> bool:
        """Prompts for a destination path and saves ``doc``."""
        win = self._window
        doc_dir = os.path.dirname(doc.state.project_filename) if doc.state.project_filename else ""
        start_dir = (
            doc_dir if doc_dir and os.path.isdir(doc_dir) else self.resolve_file_dialog_dir()
        )
        filename, _ = QFileDialog.getSaveFileName(
            win,
            QCoreApplication.translate("MainWindow", "Save Project"),
            start_dir,
            QCoreApplication.translate("MainWindow", "Pixem files (*.pixemproj);;All files (*)"),
        )
        if not filename:
            return False

        _, ext = os.path.splitext(filename)
        if ext.lower() != ".pixemproj":
            filename = f"{filename}.pixemproj"
        if not doc.state.save_to_filename(filename):
            QMessageBox.critical(
                win,
                QCoreApplication.translate("MainWindow", "Error"),
                QCoreApplication.translate("MainWindow", "Could not save project to {}").format(
                    filename
                ),
            )
            return False

        prefs = self._prefs_getter()
        prefs.set_last_project_dir(os.path.dirname(filename))

        if doc is win.active_document:
            win._update_window_title()

        index = win._tab_widget.indexOf(doc)
        if index != -1:
            win._update_tab_title(index)

        prefs.add_recent_file(filename)
        win._populate_recent_menu()
        return True

    def run_embroidery_export(self, *, force_save_as: bool) -> None:
        """Prompts for options and destination file, then exports machine stitches."""
        win = self._window
        doc = win.active_document
        state = win.state
        if state is None or doc is None:
            return

        plan = win._flush_active_stitch_plan()
        if plan is None:
            return
        dialog = EmbroideryExportOptionsDialog(
            plan=plan,
            hoop_size_mm=plan.hoop_size_mm,
            default_origin_mode=state.properties.embroidery_origin_mode,
            default_snap_to_pec=state.properties.embroidery_snap_to_pec,
            default_thread_palette=state.properties.embroidery_thread_palette,
            preferences=self._prefs_getter(),
            parent=win,
        )
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            origin_mode = dialog.origin_mode
            snap_to_pec = dialog.snap_to_pec
            thread_palette = dialog.thread_palette
        finally:
            dispose_dialog(dialog)

        filename = state.properties.embroidery_export_filename
        if force_save_as or not filename or not os.path.exists(filename):
            filename = self.prompt_embroidery_export_filename(filename)
            if not filename:
                return

        try:
            state.export_to_embroidery(
                filename,
                stitch_plan=plan,
                origin_mode=origin_mode,
                snap_to_pec=snap_to_pec,
                thread_palette=thread_palette,
            )
            win.statusBar().showMessage(
                QCoreApplication.translate("MainWindow", "Exported embroidery to {}").format(
                    filename
                ),
                5000,
            )
        except (EmbroideryExportError, ValueError) as exc:
            QMessageBox.warning(
                win,
                QCoreApplication.translate("MainWindow", "Embroidery Export Failed"),
                str(exc),
            )
        except OSError as exc:
            QMessageBox.critical(
                win,
                QCoreApplication.translate("MainWindow", "Embroidery Export Error"),
                QCoreApplication.translate(
                    "MainWindow", "Could not write embroidery file:\n{}"
                ).format(exc),
            )

    def prompt_embroidery_export_filename(self, current_path: str | None) -> str:
        """Prompts for an embroidery machine file destination path."""
        win = self._window
        state = win.state
        suggested = current_path
        if suggested:
            parent_dir = os.path.dirname(suggested)
            if parent_dir and not os.path.isdir(parent_dir):
                base_name = os.path.basename(suggested)
                proj_dir = (
                    os.path.dirname(state.project_filename)
                    if state and state.project_filename
                    else ""
                )
                if proj_dir and os.path.isdir(proj_dir):
                    suggested = os.path.join(proj_dir, base_name)
                else:
                    suggested = base_name
        if not suggested:
            if state and state.project_filename:
                base, _ = os.path.splitext(state.project_filename)
                suggested = f"{base}.pes"
            else:
                suggested = "export.pes"

        all_globs = " ".join(glob for _ext, _label, glob in SUPPORTED_MACHINE_FORMATS)
        format_filters = [f"All Embroidery Formats ({all_globs})"]
        format_filters.extend(
            f"{label} ({glob})" for _ext, label, glob in SUPPORTED_MACHINE_FORMATS
        )
        format_filters.append(QCoreApplication.translate("MainWindow", "All files (*)"))
        filter_str = ";;".join(format_filters)

        filename, selected_filter = QFileDialog.getSaveFileName(
            win,
            QCoreApplication.translate("MainWindow", "Export Embroidery"),
            suggested,
            filter_str,
            format_filters[0],
        )
        if not filename:
            return ""

        suffix = FilePath(filename).suffix.lstrip(".").lower()
        if not suffix:
            match = _FILTER_EXTENSION_RE.search(selected_filter or "")
            ext = match.group(1) if match and match.group(1) in SUPPORTED_EXTENSIONS else "pes"
            filename = f"{filename}.{ext}"
        return filename

    def export_legacy_svg(self) -> None:
        """TEMPORARY: legacy Ink/Stitch SVG export preserved during transition."""
        win = self._window
        state = win.state
        if state is None:
            return
        fullpath_svg = state.properties.export_filename
        if fullpath_svg is None:
            if state.project_filename:
                base, _ = os.path.splitext(state.project_filename)
                fullpath_svg = f"{base}.svg"
            else:
                fullpath_svg = "export.svg"
        filename, _ = QFileDialog.getSaveFileName(
            win,
            QCoreApplication.translate("MainWindow", "Export Legacy Ink/Stitch SVG (Temporary)"),
            fullpath_svg,
            QCoreApplication.translate("MainWindow", "SVG (*.svg);;All files (*)"),
            "SVG (*.svg)",
        )
        if filename:
            _, ext = os.path.splitext(filename)
            if ext.lower() != ".svg":
                filename = filename + ".svg"
            if not state.export_to_svg(filename):
                QMessageBox.critical(
                    win,
                    QCoreApplication.translate("MainWindow", "Export Error"),
                    QCoreApplication.translate(
                        "MainWindow", "Could not write SVG file:\n{}"
                    ).format(filename),
                )

    def export_to_png_as(self) -> None:
        """Exports the active canvas view to a PNG file."""
        win = self._window
        state = win.state
        canvas = win.canvas
        if state is None or canvas is None:
            return
        fullpath_svg = state.properties.export_filename
        if fullpath_svg is None:
            if state.project_filename:
                base, _ = os.path.splitext(state.project_filename)
                fullpath_svg = f"{base}.svg"
            else:
                fullpath_svg = "export.svg"
        base, _ = os.path.splitext(fullpath_svg)
        fullpath_png = f"{base}.png"
        filename, _ = QFileDialog.getSaveFileName(
            win,
            QCoreApplication.translate("MainWindow", "Export Project"),
            fullpath_png,
            QCoreApplication.translate("MainWindow", "PNG (*.png);;All files (*)"),
            "PNG (*.png)",
        )
        if not filename:
            return
        image = canvas.render_to_qimage()
        if image is None or image.isNull():
            QMessageBox.warning(
                win,
                QCoreApplication.translate("MainWindow", "Export Error"),
                QCoreApplication.translate("MainWindow", "Failed to render canvas to PNG image."),
            )
            return
        _, ext = os.path.splitext(filename)
        if ext.lower() != ".png":
            filename = filename + ".png"
        if not state.export_to_png(filename, image):
            QMessageBox.critical(
                win,
                QCoreApplication.translate("MainWindow", "Export Error"),
                QCoreApplication.translate("MainWindow", "Could not write PNG file:\n{}").format(
                    filename
                ),
            )
            return
        win.statusBar().showMessage(
            QCoreApplication.translate("MainWindow", "Exported PNG to {}").format(filename), 5000
        )

    def handle_drop_event(self, event: QDropEvent) -> None:
        """Handles dropped project and image files onto ``MainWindow``."""
        paths = self.extract_droppable_paths(event.mimeData())
        if not paths:
            event.ignore()
            return

        win = self._window
        drop_pt = event.position().toPoint()
        image_offset_idx = 0
        for path in paths:
            _, ext = os.path.splitext(path)
            if ext.lower() in DROPPABLE_PROJECT_EXTENSIONS:
                self.open_filename(path)
                continue

            doc = win.active_document
            if doc is None:
                self.open_file(path, interactive=True)
                continue

            drop_pos_mm: tuple[float, float] | None = None
            canvas = doc.canvas
            if canvas is not None:
                canvas_local = canvas.mapFrom(win, drop_pt)
                if canvas.rect().contains(canvas_local):
                    world_pt = canvas.screen_to_world(QPointF(canvas_local))
                    stagger = image_offset_idx * 5.0
                    drop_pos_mm = (world_pt.x() + stagger, world_pt.y() + stagger)
            if self.import_image_layer_into_doc(doc, path, drop_pos_mm, interactive=True):
                image_offset_idx += 1

        event.acceptProposedAction()

    def import_image_layer_into_doc(
        self,
        doc: Document,
        filename: str,
        center_pos_mm: tuple[float, float] | None = None,
        *,
        interactive: bool = False,
        crop_to_content: bool | None = None,
    ) -> bool:
        """Imports an image file asynchronously into ``doc`` as a new layer."""
        layer = self._load_image_layer_for_import(
            filename,
            interactive=interactive,
            crop_to_content=crop_to_content,
        )
        if layer is None:
            return False

        layer.name = default_image_layer_name(filename, len(doc.state.layers) + 1)
        if doc.state.fabric_preset != CUSTOM_FABRIC_PRESET_ID:
            layer.embroidery_params = apply_fabric_preset(
                layer.embroidery_params, doc.state.fabric_preset
            )
        if center_pos_mm is not None:
            orig_w = layer.image.width() * layer.pixel_size.width()
            orig_h = layer.image.height() * layer.pixel_size.height()
            props = copy.deepcopy(layer.properties)
            props.position = (
                max(
                    DROPPED_POSITION_MIN_MM,
                    min(DROPPED_POSITION_MAX_MM, round(center_pos_mm[0] - orig_w * 0.5, 2)),
                ),
                max(
                    DROPPED_POSITION_MIN_MM,
                    min(DROPPED_POSITION_MAX_MM, round(center_pos_mm[1] - orig_h * 0.5, 2)),
                ),
            )
            layer.properties = props

        self.parse_layer_asynchronously(
            layer,
            QColor(doc.state.canvas_background_color),
            lambda layer_obj: doc.state.add_layer(layer_obj),
            target_state=doc.state,
        )
        return True

    def _ensure_progress_dialog(self) -> None:
        """Creates and arms the delayed cancellable progress dialog if not active."""
        win = self._window
        if self._progress_dialog is None or not shiboken6.isValid(self._progress_dialog):
            dialog = QProgressDialog(
                QCoreApplication.translate("MainWindow", "Analyzing image..."),
                QCoreApplication.translate("MainWindow", "Cancel"),
                0,
                0,
                win,
            )
            dialog.setWindowTitle(QCoreApplication.translate("MainWindow", "Importing Image"))
            dialog.setWindowModality(Qt.WindowModality.WindowModal)
            dialog.setAutoClose(False)
            dialog.setAutoReset(False)
            # Prevent setValue() from popping up before the grace delay expires.
            dialog.setMinimumDuration(60_000)
            dialog.canceled.connect(self._on_progress_canceled)
            self._progress_dialog = dialog

        if self._progress_timer is None or not shiboken6.isValid(self._progress_timer):
            timer = QTimer(win)
            timer.setSingleShot(True)
            timer.timeout.connect(self._show_progress_dialog_if_active)
            self._progress_timer = timer

        if not self._progress_dialog.isVisible() and not self._progress_timer.isActive():
            self._progress_timer.start(PROGRESS_DIALOG_DELAY_MS)

    def _show_progress_dialog_if_active(self) -> None:
        """Displays the progress dialog once the grace delay elapses if workers remain."""
        if not self.active_workers:
            return
        if self._progress_dialog is not None and shiboken6.isValid(self._progress_dialog):
            self._progress_dialog.show()

    def _close_progress_dialog(self) -> None:
        """Stops the delay timer and safely closes and disposes the progress dialog."""
        if self._progress_timer is not None:
            if shiboken6.isValid(self._progress_timer):
                self._progress_timer.stop()
                self._progress_timer.deleteLater()
            self._progress_timer = None

        if self._progress_dialog is not None:
            dialog = self._progress_dialog
            self._progress_dialog = None
            if shiboken6.isValid(dialog):
                with contextlib.suppress(RuntimeError, TypeError):
                    dialog.canceled.disconnect(self._on_progress_canceled)
                dialog.close()
            dispose_dialog(dialog)

    def _disconnect_worker_signals(self, worker: ParseImageWorker) -> None:
        """Disconnects all signals on ``worker`` safely."""
        for sig in (
            worker.signals.finished,
            worker.signals.error,
            worker.signals.progress,
            worker.signals.cancelled,
        ):
            with contextlib.suppress(RuntimeError, TypeError):
                sig.disconnect()

    def _on_progress_canceled(self) -> None:
        """Cancels all active image-parsing workers when the user cancels the dialog."""
        if not self.active_workers:
            self._close_progress_dialog()
            return
        workers = list(self.active_workers)
        callbacks = [self._worker_cancel_callbacks.pop(w, None) for w in workers]
        for worker in workers:
            worker.cancel()
            self._disconnect_worker_signals(worker)
        self.active_workers.clear()
        self._worker_cancel_callbacks.clear()
        self._close_progress_dialog()
        self._window.statusBar().showMessage(
            QCoreApplication.translate("MainWindow", "Image import cancelled."), 3000
        )
        for cancel_cb in callbacks:
            if cancel_cb is not None:
                cancel_cb()

    def _finish_worker(self, worker: ParseImageWorker) -> None:
        self.active_workers.discard(worker)
        self._worker_cancel_callbacks.pop(worker, None)
        if not self.active_workers:
            self._close_progress_dialog()

    def parse_layer_asynchronously(
        self,
        layer: Layer,
        background_color: QColor | None,
        callback: Callable[[Layer], None],
        error_callback: Callable[[str], None] | None = None,
        *,
        target_state: State | None = None,
        cancel_callback: Callable[[], None] | None = None,
    ) -> None:
        """Segments ``layer`` partitions off the GUI thread and delivers ``callback`` on finish."""
        win = self._window
        win.statusBar().showMessage(QCoreApplication.translate("MainWindow", "Analyzing image..."))

        worker = ParseImageWorker(layer.image, background_color)
        self.active_workers.add(worker)
        if cancel_callback is not None:
            self._worker_cancel_callbacks[worker] = cancel_callback
        self._ensure_progress_dialog()

        def on_progress(
            done_pixels: int,
            total_pixels: int,
            color_index: int,
            total_colors: int,
            color_hex: str,
        ) -> None:
            if worker not in self.active_workers:
                return
            if total_colors > 0 and color_hex:
                status_text = QCoreApplication.translate(
                    "MainWindow", "Routing color {} of {} ({})..."
                ).format(color_index, total_colors, color_hex)
            else:
                status_text = QCoreApplication.translate("MainWindow", "Finalizing partitions...")
            win.statusBar().showMessage(status_text)
            if self._progress_dialog is not None and shiboken6.isValid(self._progress_dialog):
                if total_pixels > 0:
                    if self._progress_dialog.maximum() != PROGRESS_SCALE:
                        self._progress_dialog.setRange(0, PROGRESS_SCALE)
                    value = min(
                        PROGRESS_SCALE, max(0, round(done_pixels * PROGRESS_SCALE / total_pixels))
                    )
                    self._progress_dialog.setValue(value)
                self._progress_dialog.setLabelText(status_text)

        def on_finished(partitions: dict[str, Partition]) -> None:
            if worker not in self.active_workers:
                return
            self._finish_worker(worker)
            win.statusBar().clearMessage()
            if target_state is not None and not win._is_state_open(target_state):
                return
            layer._partitions = partitions
            callback(layer)

        def on_cancelled() -> None:
            if worker not in self.active_workers:
                return
            cancel_cb = self._worker_cancel_callbacks.pop(worker, None)
            self._finish_worker(worker)
            win.statusBar().showMessage(
                QCoreApplication.translate("MainWindow", "Image import cancelled."), 3000
            )
            if cancel_cb is not None:
                cancel_cb()

        def on_error(err: str) -> None:
            if worker not in self.active_workers:
                return
            self._finish_worker(worker)
            win.statusBar().showMessage(
                QCoreApplication.translate("MainWindow", "Error analyzing image: ") + str(err), 5000
            )
            if error_callback is not None:
                error_callback(str(err))

        worker.signals.progress.connect(on_progress, Qt.ConnectionType.QueuedConnection)
        worker.signals.finished.connect(on_finished, Qt.ConnectionType.QueuedConnection)
        worker.signals.cancelled.connect(on_cancelled, Qt.ConnectionType.QueuedConnection)
        worker.signals.error.connect(on_error, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(worker)

    def cancel_active_workers(self, timeout_ms: int = 2000) -> None:
        """Cancels pending image-parsing workers and waits briefly for thread-pool completion."""
        if not self.active_workers:
            self._close_progress_dialog()
            return
        workers = list(self.active_workers)
        callbacks = [self._worker_cancel_callbacks.pop(w, None) for w in workers]
        for worker in workers:
            worker.cancel()
            self._disconnect_worker_signals(worker)
        self.active_workers.clear()
        self._worker_cancel_callbacks.clear()
        self._close_progress_dialog()
        for cancel_cb in callbacks:
            if cancel_cb is not None:
                cancel_cb()
        QThreadPool.globalInstance().waitForDone(timeout_ms)
