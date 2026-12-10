#!/usr/bin/env python3
# Pixem
# Copyright 2024 Ricardo Quesada

"""Application entry point, translation setup, CLI parsing, and MCP startup."""

import argparse
import logging
import sys
from collections.abc import Mapping
from types import MappingProxyType

from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from about_dialog import VERSION
from main_window import MainWindow
from preferences import get_global_preferences
from res import rc_resources  # noqa: F401

logger = logging.getLogger(__name__)

_TRANSLATION_PATHS: Mapping[str, str] = MappingProxyType(
    {
        "en": ":/translations/en/pixem_en.qm",
        "es": ":/translations/es/pixem_es.qm",
    }
)


def _configure_logging(debug: bool = False) -> None:
    """Configures root application logging format and verbosity."""
    logging.basicConfig(
        level=logging.DEBUG if debug else logging.INFO,
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _parse_args() -> argparse.Namespace:
    """Parses command-line flags for file opening, diagnostics, and optional MCP server."""
    parser = argparse.ArgumentParser(description="Pixem")
    parser.add_argument("file", nargs="?", help="Pixem project or image file to open")
    parser.add_argument("--mcp", action="store_true", help="Start MCP Server")
    parser.add_argument("--mcp-port", type=int, default=8123, help="MCP Server Port")
    parser.add_argument("--debug", action="store_true", help="Enable debug logging")
    parser.add_argument("--version", action="version", version=f"Pixem {VERSION}")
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
    app_translator = QTranslator(app)
    if not app_translator.load(translation_path):
        logger.warning("Failed to load: %s", translation_path)
    else:
        app.installTranslator(app_translator)


def _configure_application(app: QApplication) -> None:
    """Applies Pixem desktop metadata and application icon to ``app``."""
    app.setApplicationName("Pixem")
    app.setApplicationDisplayName("Pixem")
    app.setApplicationVersion(VERSION)
    app.setDesktopFileName("pixem")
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
    window.set_mcp_server_thread(server_thread)


def main() -> None:
    """Initializes logging, Qt application, translations, and the main window."""
    args = _parse_args()
    _configure_logging(debug=args.debug)

    app = QApplication(sys.argv)
    _install_translators(app)
    _configure_application(app)
    get_global_preferences().load_custom_palettes()

    window = MainWindow(filename=args.file)
    if args.mcp:
        _start_mcp_server(window, args.mcp_port)

    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
