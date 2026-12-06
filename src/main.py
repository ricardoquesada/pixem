#!/usr/bin/env python3
# Pixem
# Copyright 2024 Ricardo Quesada

"""Application entry point, translation setup, CLI parsing, and MCP startup."""

import argparse
import logging
import sys

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from main_window import MainWindow
from res import rc_resources  # noqa: F401

logger = logging.getLogger(__name__)

_TRANSLATION_PATHS = {
    "en": ":/translations/en/pixem_en.qm",
    "es": ":/translations/es/pixem_es.qm",
}


def _configure_logging() -> None:
    """Configures root application logging format and verbosity."""
    logging.basicConfig(
        level=logging.DEBUG,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _parse_args() -> argparse.Namespace:
    """Parses command-line flags for file opening and optional MCP server."""
    parser = argparse.ArgumentParser(description="Pixem")
    parser.add_argument("file", nargs="?", help="Pixem project or image file to open")
    parser.add_argument("--mcp", action="store_true", help="Start MCP Server")
    parser.add_argument("--mcp-port", type=int, default=8123, help="MCP Server Port")
    return parser.parse_args()


def _install_translators(app: QApplication) -> None:
    """Installs Qt base and Pixem locale translators onto ``app``."""
    qt_translations_path = QLibraryInfo.path(QLibraryInfo.TranslationsPath)
    qt_translator = QTranslator(app)
    if qt_translator.load(QLocale.system(), "qtbase", "_", qt_translations_path):
        app.installTranslator(qt_translator)

    lang_code = QLocale.system().name()[:2]
    logger.info("Detected language: %s", lang_code)

    translation_path = _TRANSLATION_PATHS.get(lang_code, _TRANSLATION_PATHS["en"])
    app_translator = QTranslator()
    if not app_translator.load(translation_path):
        logger.warning("Failed to load: %s", translation_path)
    else:
        app.installTranslator(app_translator)


def _configure_application(app: QApplication) -> None:
    """Applies Pixem desktop metadata and application icon to ``app``."""
    app.setApplicationName("Pixem")
    app.setApplicationDisplayName("Pixem")
    app.setDesktopFileName("Pixem")
    app.setOrganizationName("RetroMoe")
    app.setOrganizationDomain("retro.moe")
    app.setWindowIcon(QIcon(":/icons/pixem.png"))


def _start_mcp_server(window: MainWindow, port: int) -> None:
    """Starts the optional Streamable HTTP MCP server thread bound to ``window``."""
    from mcp_server import McpBridge, McpServerThread

    logger.info("Starting MCP Server...")
    bridge = McpBridge()
    server_thread = McpServerThread(bridge, port=port)
    window.setup_mcp_bridge(bridge)
    server_thread.start()
    # Keep a strong reference on the window so the thread is not garbage collected.
    window._mcp_server_thread = server_thread


def main() -> None:
    """Initializes logging, Qt application, translations, and the main window."""
    _configure_logging()
    args = _parse_args()

    app = QApplication(sys.argv)
    _install_translators(app)
    _configure_application(app)

    window = MainWindow(filename=args.file)
    if args.mcp:
        _start_mcp_server(window, args.mcp_port)

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
