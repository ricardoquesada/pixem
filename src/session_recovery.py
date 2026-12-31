# Pixem
# Copyright 2026 - Ricardo Quesada

"""Crash-safe atomic auto-session recovery with crash-loop quarantine."""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QStandardPaths

from state import State

__all__ = [
    "RecoveredTabEntry",
    "RecoverySnapshot",
    "SessionRecoveryManager",
]

logger = logging.getLogger(__name__)

_SESSION_META_FILE = "session.json"
_ACTIVE_LOCK_FILE = "session.lock"
_RESTORING_LOCK_FILE = "restoring.lock"
_QUARANTINE_DIR_NAME = "quarantine"


@dataclass(frozen=True, slots=True)
class RecoveredTabEntry:
    """Metadata describing one recoverable document snapshot."""

    slot: int
    recovery_path: Path
    original_filename: str | None
    display_name: str
    is_dirty: bool


@dataclass(frozen=True, slots=True)
class RecoverySnapshot:
    """Result of inspecting the recovery folder on startup."""

    entries: tuple[RecoveredTabEntry, ...]
    active_index: int
    quarantined_count: int


def default_recovery_dir() -> Path:
    """Returns the platform AppData recovery directory for Pixem."""
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".pixem")
    return Path(base) / "recovery"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class SessionRecoveryManager:
    """Manages atomic recovery snapshots, clean-exit cleanup, and crash-loop quarantine."""

    def __init__(self, recovery_dir: str | os.PathLike[str] | None = None):
        """Initializes the recovery manager rooted at ``recovery_dir``."""
        self._dir = Path(recovery_dir) if recovery_dir is not None else default_recovery_dir()
        self._meta_path = self._dir / _SESSION_META_FILE
        self._lock_path = self._dir / _ACTIVE_LOCK_FILE
        self._restoring_path = self._dir / _RESTORING_LOCK_FILE
        self._quarantine_dir = self._dir / _QUARANTINE_DIR_NAME

    @property
    def recovery_dir(self) -> Path:
        """Filesystem directory storing session recovery snapshots."""
        return self._dir

    def inspect_startup(self) -> RecoverySnapshot:
        """Inspects recovery state on launch, quarantining any previous restore crash.

        Returns:
            ``RecoverySnapshot`` describing tabs available to recover (empty if the
            previous session exited cleanly or had no unsaved recovery snapshots).
        """
        if not self._dir.exists():
            return RecoverySnapshot(entries=(), active_index=0, quarantined_count=0)

        # Crash-loop guard: if Pixem crashed WHILE restoring a prior session, move those
        # snapshots into quarantine/ so launch never loops.
        if self._restoring_path.exists():
            quarantined = self._quarantine_current_files()
            self._unlink_quiet(self._restoring_path)
            self._unlink_quiet(self._lock_path)
            logger.warning(
                "Quarantined %d recovery file(s) after previous restore crash.", quarantined
            )
            return RecoverySnapshot(entries=(), active_index=0, quarantined_count=quarantined)

        # If lock file is absent, the previous session exited cleanly.
        if not self._lock_path.exists() or not self._meta_path.exists():
            return RecoverySnapshot(entries=(), active_index=0, quarantined_count=0)

        try:
            payload = json.loads(self._meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("Corrupt recovery metadata at %s; ignoring.", self._meta_path)
            return RecoverySnapshot(entries=(), active_index=0, quarantined_count=0)

        raw_tabs = payload.get("tabs", [])
        if not isinstance(raw_tabs, list):
            return RecoverySnapshot(entries=(), active_index=0, quarantined_count=0)

        entries: list[RecoveredTabEntry] = []
        for item in raw_tabs:
            if not isinstance(item, dict):
                continue
            rel = item.get("recovery_file")
            if not isinstance(rel, str) or not rel:
                continue
            rec_path = (self._dir / rel).resolve()
            if rec_path.parent != self._dir.resolve() or not rec_path.exists():
                continue
            orig = item.get("original_filename")
            entries.append(
                RecoveredTabEntry(
                    slot=int(item.get("slot", len(entries))),
                    recovery_path=rec_path,
                    original_filename=orig if isinstance(orig, str) and orig else None,
                    display_name=str(item.get("display_name") or "Untitled"),
                    is_dirty=bool(item.get("is_dirty", True)),
                )
            )

        active_idx = int(payload.get("active_index", 0))
        if entries:
            active_idx = max(0, min(active_idx, len(entries) - 1))
        else:
            active_idx = 0

        return RecoverySnapshot(
            entries=tuple(entries),
            active_index=active_idx,
            quarantined_count=0,
        )

    def mark_session_active(self) -> None:
        """Creates the active-session lock marker."""
        try:
            _atomic_write_text(self._lock_path, f"pid={os.getpid()}\nts={time.time():.3f}\n")
        except OSError as exc:
            logger.warning("Failed to mark recovery session active: %s", exc)

    def save_snapshot(
        self,
        documents: list[tuple[State, str | None, bool]],
        active_index: int = 0,
    ) -> int:
        """Atomically snapshots dirty (or untitled non-empty) documents to disk.

        Args:
            documents: List of ``(state, original_filename, is_dirty)`` tuples.
            active_index: Index of the active tab among saved entries.

        Returns:
            Number of documents persisted to recovery files.
        """
        self._dir.mkdir(parents=True, exist_ok=True)
        self.mark_session_active()

        kept_files: set[str] = set()
        meta_tabs: list[dict[str, object]] = []
        saved_active = 0

        for idx, (state, orig_filename, is_dirty) in enumerate(documents):
            if not is_dirty and orig_filename is not None:
                continue
            if not state.layers and not is_dirty:
                continue

            rec_name = f"recovery_{idx}.pixemproj"
            rec_path = self._dir / rec_name
            try:
                saved = state.write_snapshot_to_filename(str(rec_path))
                if not saved:
                    continue
            except Exception:
                logger.exception("Failed writing recovery snapshot %s", rec_path)
                continue

            if idx == active_index:
                saved_active = len(meta_tabs)
            kept_files.add(rec_name)
            display = os.path.basename(orig_filename) if orig_filename else f"Untitled {idx + 1}"
            meta_tabs.append(
                {
                    "slot": idx,
                    "recovery_file": rec_name,
                    "original_filename": orig_filename,
                    "display_name": display,
                    "is_dirty": bool(is_dirty),
                }
            )

        # Prune stale recovery_*.pixemproj files from closed tabs.
        for existing in self._dir.glob("recovery_*.pixemproj"):
            if existing.name not in kept_files:
                self._unlink_quiet(existing)

        if not meta_tabs:
            self._unlink_quiet(self._meta_path)
            return 0

        payload = {
            "version": 1,
            "timestamp": time.time(),
            "active_index": saved_active,
            "tabs": meta_tabs,
        }
        _atomic_write_text(self._meta_path, json.dumps(payload, indent=2))
        return len(meta_tabs)

    def load_recovered_states(self, snapshot: RecoverySnapshot) -> list[tuple[State, str | None]]:
        """Loads ``State`` objects from ``snapshot`` guarded by a crash-loop sentinel."""
        if not snapshot.entries:
            return []
        self._dir.mkdir(parents=True, exist_ok=True)
        _atomic_write_text(self._restoring_path, f"ts={time.time():.3f}\n")
        restored: list[tuple[State, str | None]] = []
        try:
            for entry in snapshot.entries:
                loaded = State.load_from_filename(str(entry.recovery_path))
                if loaded is not None:
                    loaded.project_filename = entry.original_filename
                    restored.append((loaded, entry.original_filename))
        finally:
            self._unlink_quiet(self._restoring_path)
        return restored

    def clear_session(self) -> None:
        """Removes all recovery snapshots and lock markers after a clean exit or discard."""
        if not self._dir.exists():
            return
        for rec_file in self._dir.glob("recovery_*.pixemproj"):
            self._unlink_quiet(rec_file)
        self._unlink_quiet(self._meta_path)
        self._unlink_quiet(self._lock_path)
        self._unlink_quiet(self._restoring_path)

    def _quarantine_current_files(self) -> int:
        self._quarantine_dir.mkdir(parents=True, exist_ok=True)
        stamp = str(int(time.time()))
        moved = 0
        for rec_file in list(self._dir.glob("recovery_*.pixemproj")):
            dst = self._quarantine_dir / f"{stamp}_{rec_file.name}"
            try:
                shutil.move(str(rec_file), str(dst))
                moved += 1
            except OSError:
                self._unlink_quiet(rec_file)
        if self._meta_path.exists():
            try:
                shutil.move(
                    str(self._meta_path), str(self._quarantine_dir / f"{stamp}_session.json")
                )
            except OSError:
                self._unlink_quiet(self._meta_path)
        return moved

    @staticmethod
    def _unlink_quiet(path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.debug("Could not remove %s: %s", path, exc)
