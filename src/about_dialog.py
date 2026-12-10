# Pixem
# Copyright 2025 - Ricardo Quesada

"""About dialog displaying application metadata and resolved build version."""

import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QVBoxLayout,
    QWidget,
)

DEFAULT_VERSION = "0.5.1"


def get_git_version() -> str | None:
    """Returns the current Git tag and short commit hash, if available.

    Returns:
        Formatted string ``"<tag> (<hash>)"``, or None when running as a frozen
        executable, outside a Git repository, or when Git is unavailable.
    """
    if getattr(sys, "frozen", False):
        return None
    repo_dir = Path(__file__).resolve().parent
    try:
        tag = (
            subprocess.check_output(
                ["git", "describe", "--tags", "--abbrev=0"],
                cwd=repo_dir,
                stderr=subprocess.DEVNULL,
            )
            .strip()
            .decode("utf-8")
        )
        commit_hash = (
            subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"],
                cwd=repo_dir,
                stderr=subprocess.DEVNULL,
            )
            .strip()
            .decode("utf-8")
        )
        return f"{tag} ({commit_hash})"
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        return None


# Resolved lazily when opening AboutDialog to avoid running git on every launch.
VERSION = DEFAULT_VERSION


class AboutDialog(QDialog):
    """Modal dialog showing Pixem's logo, version, copyright, and project link."""

    def __init__(self, parent: QWidget | None = None):
        """Initializes the instance.

        Args:
            parent: Optional parent widget.
        """
        super().__init__(parent)

        self.setWindowTitle(self.tr("About Pixem"))

        icon_label = QLabel()
        icon_label.setPixmap(QPixmap(":/logo512.png"))
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        version = get_git_version() or DEFAULT_VERSION
        description_label = QLabel(
            self.tr(
                """
                <p><b>Pixem</b></p>
                <p>A pixel-art to machine-embroidery application</p>
                <p>Version {}</p>
                <p>Copyright (c) 2024-2026 Ricardo Quesada</p>
                <a href="https://github.com/ricardoquesada/pixem">
                    https://github.com/ricardoquesada/pixem
                </a>
                """,
            ).format(version)
        )
        description_label.setWordWrap(True)
        description_label.setTextFormat(Qt.TextFormat.RichText)
        description_label.setOpenExternalLinks(True)

        button_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        button_box.accepted.connect(self.accept)

        layout = QVBoxLayout()
        layout.addWidget(icon_label)
        layout.addWidget(description_label)
        layout.addWidget(button_box)
        self.setLayout(layout)


def main() -> None:
    """Runs the About dialog standalone for quick visual inspection."""
    QApplication(sys.argv)
    dialog = AboutDialog()
    dialog.exec()


if __name__ == "__main__":
    main()
