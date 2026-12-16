"""Transactional persistence for the engine's ordered registrations."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Lock
from uuid import uuid4

DATABASE = "inventory.sqlite3"
_SCHEMA = 1
_KEYS = {"devices": "device_id", "displays": "id", "spaces": "id"}


@dataclass(frozen=True, slots=True)
class Inventory:
    """Detached records. Bindings, placements and driver options belong to their owner."""

    devices: list[dict] = field(default_factory=list)
    displays: list[dict] = field(default_factory=list)
    spaces: list[dict] = field(default_factory=list)


@contextmanager
def _transaction(path: Path, *, write: bool, readonly: bool = False) -> Iterator[sqlite3.Connection]:
    if write and readonly:
        raise ValueError("Cannot open a read-only write transaction")
    mode = "ro" if readonly else "rw"
    # Never silently create a replacement for a missing or moved database.
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True,
                                     isolation_level=None)) as db:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
    except sqlite3.Error as exc:
        raise OSError(f"Cannot access {path.name}: {exc}") from exc


def _revision(db: sqlite3.Connection) -> str:
    version, = db.execute("PRAGMA user_version").fetchone()
    if version != _SCHEMA:
        raise OSError(f"Unsupported {DATABASE} schema {version} (expected {_SCHEMA})")
    row = db.execute("SELECT revision FROM inventory WHERE singleton = 1").fetchone()
    if row is None:
        raise OSError(f"Missing revision in {DATABASE}")
    return row[0]


def _read(path: Path, *, readonly: bool = False) -> tuple[Inventory, str]:
    with _transaction(path, write=False, readonly=readonly) as db:
        revision = _revision(db)
        result = Inventory()
        for kind, key, data in db.execute("SELECT kind, id, data FROM records ORDER BY kind, position"):
            try:
                fields = json.loads(data)
                if kind not in _KEYS or not isinstance(fields, dict) or _KEYS[kind] in fields:
                    raise ValueError("Invalid record")
            except (ValueError, TypeError, RecursionError) as exc:
                raise OSError(f"Invalid {kind} record in {DATABASE}") from exc
            getattr(result, kind).append({_KEYS[kind]: key, **fields})
    return result, revision


def read_inventory(directory: Path) -> Inventory:
    """Read a consistent snapshot without acquiring a writer's revision."""
    return _read(directory / DATABASE, readonly=True)[0]


def _replace(db: sqlite3.Connection, kind: str, rows: list[dict]) -> None:
    # Store each ordered child list in the same record as its owner. A binding
    # can legitimately reference unavailable hardware and must survive repair.
    db.execute("DELETE FROM records WHERE kind = ?", (kind,))
    key = _KEYS[kind]
    for position, row in enumerate(rows):
        fields = dict(row)
        identity = fields.pop(key, None)
        if not isinstance(identity, str) or not identity:
            raise ValueError(f"Expected {key} in {kind}")
        data = json.dumps(fields, allow_nan=False, separators=(",", ":"))
        db.execute("INSERT INTO records(kind, id, position, data) VALUES (?, ?, ?, ?)",
                   (kind, identity, position, data))


def _create(path: Path, initial: Inventory) -> str:
    """Publish only a fully committed database, without replacing a concurrent winner."""
    revision = uuid4().hex
    # Stage on the same filesystem with private permissions. Even a crash during
    # schema creation leaves the final path absent. A zero-byte database found
    # at the final path is damage, never permission to reimport old records.
    with NamedTemporaryFile(dir=path.parent, prefix=".inventory-", delete=False) as tmp:
        stage = Path(tmp.name)
    try:
        with _transaction(stage, write=True) as db:
            db.execute(f"PRAGMA user_version = {_SCHEMA}")
            db.execute("""CREATE TABLE inventory (
                singleton INTEGER PRIMARY KEY CHECK (singleton = 1), revision TEXT NOT NULL
            )""")
            db.execute("INSERT INTO inventory VALUES (1, ?)", (revision,))
            db.execute("""CREATE TABLE records (
                kind TEXT NOT NULL CHECK (kind IN ('devices', 'displays', 'spaces')),
                id TEXT NOT NULL, position INTEGER NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY (kind, id), UNIQUE (kind, position)
            )""")
            for kind in _KEYS:
                _replace(db, kind, getattr(initial, kind))
        os.link(stage, path)
    finally:
        stage.unlink(missing_ok=True)
    return revision


class InventoryStore:
    """One writer per engine, with a short-lived connection per operation.

    The engine holds its publication locks while saving. This lock is always
    innermost. A second process cannot overwrite a newer snapshot. No writer
    thread, pending queue or open connection remains to drain on shutdown.
    """

    def __init__(self, directory: Path) -> None:
        self.path = directory / DATABASE
        self._lock = Lock()
        self._revision: str | None = None

    def load(self, initial: Callable[[], Inventory] = Inventory) -> Inventory:
        """Call initial only for a new installation, before taking any SQLite locks."""
        with self._lock:
            if not self.path.exists():
                records = initial()
                try:
                    self._revision = _create(self.path, records)
                except FileExistsError:
                    pass  # A concurrent startup published its complete inventory first.
                else:
                    return records
            records, self._revision = _read(self.path)
            return records

    def save(self, *, devices: list[dict] | None = None, displays: list[dict] | None = None,
             spaces: list[dict] | None = None) -> None:
        """Replace just the supplied collections together. An empty list clears one."""
        revision = uuid4().hex
        with self._lock:
            if self._revision is None:
                # Low-level DeviceManager callers may register directly in a
                # fresh directory. Never bypass startup for saved catalogs.
                if any((self.path.parent / f"{kind}.json").exists() for kind in _KEYS):
                    raise OSError("Initialize the saved inventory before editing.")
                self._revision = _create(self.path, Inventory(devices or [], displays or [], spaces or []))
                return
            with _transaction(self.path, write=True) as db:
                if _revision(db) != self._revision:
                    raise OSError("Inventory changed in another engine. Restart before editing.")
                for kind, rows in (("devices", devices), ("displays", displays), ("spaces", spaces)):
                    if rows is not None:
                        _replace(db, kind, rows)
                db.execute("UPDATE inventory SET revision = ?", (revision,))
            self._revision = revision
