"""Content-addressed SQLite cache for deterministic per-file analysis results."""

import hashlib
import json
import logging
import os
import sqlite3
import threading
import weakref
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple


LOGGER = logging.getLogger(__name__)
CACHE_SCHEMA_VERSION = 1
DEFAULT_CACHE_ROOT = Path(__file__).resolve().parents[1] / "data" / "analysis_cache"


def _digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _stable_json(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
        allow_nan=False,
    ).encode("utf-8")


class AnalysisCache:
    """Cache per-file parser payloads by content and the inputs that affect parsing."""

    def __init__(self, repository_root: Path, cache_root: Optional[Path] = None):
        self.repository_root = repository_root.resolve()
        configured_root = cache_root or Path(
            os.environ.get("CUA_ANALYSIS_CACHE_DIR", str(DEFAULT_CACHE_ROOT))
        )
        self.root = configured_root.expanduser().resolve() / _digest(
            os.path.normcase(str(self.repository_root)).casefold().encode("utf-8")
        )
        self.root.mkdir(parents=True, exist_ok=True)
        self._db_lock = threading.RLock()
        self._stats_lock = threading.Lock()
        self._key_locks: Dict[str, threading.Lock] = {}
        self._connection = sqlite3.connect(
            str(self.root / "parser-results.sqlite3"),
            timeout=30,
            check_same_thread=False,
        )
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._connection.execute("PRAGMA synchronous=NORMAL")
        self._connection.execute(
            """
            CREATE TABLE IF NOT EXISTS parser_cache (
                signature TEXT PRIMARY KEY,
                namespace TEXT NOT NULL,
                file_key TEXT NOT NULL,
                payload TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        self._connection.execute(
            "CREATE INDEX IF NOT EXISTS parser_cache_file ON parser_cache(namespace, file_key)"
        )
        self._connection.commit()
        self._finalizer = weakref.finalize(
            self, AnalysisCache._close_connection, self._connection
        )
        self._stats = {
            "hits": 0,
            "misses": 0,
            "writes": 0,
            "read_errors": 0,
            "write_errors": 0,
            "bytes_read": 0,
            "bytes_written": 0,
        }
        self.errors = []

    @staticmethod
    def _close_connection(connection: sqlite3.Connection) -> None:
        connection.close()

    def close(self) -> None:
        self._finalizer()

    def __enter__(self) -> "AnalysisCache":
        return self

    def __exit__(self, _exc_type: Any, _exc_value: Any, _traceback: Any) -> None:
        self.close()

    @staticmethod
    def fingerprint_text(value: str) -> str:
        return _digest(value.encode("utf-8"))

    def _identity(
        self, namespace: str, path: Path, content: str, context: Any
    ) -> Tuple[str, str]:
        try:
            relative = path.resolve().relative_to(self.repository_root).as_posix()
        except ValueError:
            relative = str(path.resolve())
        file_key = _digest(relative.casefold().encode("utf-8"))
        signature = _digest(_stable_json({
            "schema": CACHE_SCHEMA_VERSION,
            "namespace": namespace,
            "relative_path": relative,
            "content": self.fingerprint_text(content),
            "context": context,
        }))
        return signature, file_key

    def _record_error(self, operation: str, error: Exception) -> None:
        message = f"analysis cache {operation} failed: {error}"
        LOGGER.warning("%s", message, exc_info=True)
        with self._stats_lock:
            self.errors.append(message)
            self._stats[f"{operation}_errors"] += 1

    def get(self, namespace: str, path: Path, content: str, context: Any) -> Optional[Any]:
        signature, _ = self._identity(namespace, path, content, context)
        try:
            with self._db_lock:
                row = self._connection.execute(
                    "SELECT payload FROM parser_cache WHERE signature = ?",
                    (signature,),
                ).fetchone()
        except sqlite3.Error as error:
            self._record_error("read", error)
            with self._stats_lock:
                self._stats["misses"] += 1
            return None

        if row is None:
            with self._stats_lock:
                self._stats["misses"] += 1
            return None
        try:
            payload = json.loads(row[0])
        except (TypeError, json.JSONDecodeError) as error:
            self._record_error("read", error)
            try:
                with self._db_lock:
                    self._connection.execute(
                        "DELETE FROM parser_cache WHERE signature = ?",
                        (signature,),
                    )
                    self._connection.commit()
            except sqlite3.Error as cleanup_error:
                self._record_error("write", cleanup_error)
            with self._stats_lock:
                self._stats["misses"] += 1
            return None

        with self._stats_lock:
            self._stats["hits"] += 1
            self._stats["bytes_read"] += len(row[0].encode("utf-8"))
        return payload

    def set(self, namespace: str, path: Path, content: str, context: Any, payload: Any) -> None:
        signature, file_key = self._identity(namespace, path, content, context)
        try:
            encoded = _stable_json(payload).decode("utf-8")
            with self._db_lock:
                self._connection.execute(
                    "DELETE FROM parser_cache WHERE namespace = ? AND file_key = ? "
                    "AND signature <> ?",
                    (namespace, file_key, signature),
                )
                self._connection.execute(
                    """
                    INSERT OR REPLACE INTO parser_cache
                        (signature, namespace, file_key, payload, updated_at)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                    """,
                    (signature, namespace, file_key, encoded),
                )
                self._connection.commit()
        except (OSError, sqlite3.Error, TypeError, ValueError, RecursionError) as error:
            self._record_error("write", error)
            return
        with self._stats_lock:
            self._stats["writes"] += 1
            self._stats["bytes_written"] += len(encoded.encode("utf-8"))

    def get_or_compute(
        self,
        namespace: str,
        path: Path,
        content: str,
        context: Any,
        compute: Callable[[], Any],
    ) -> Tuple[Any, bool]:
        signature, _ = self._identity(namespace, path, content, context)
        with self._stats_lock:
            key_lock = self._key_locks.setdefault(signature, threading.Lock())
        with key_lock:
            cached = self.get(namespace, path, content, context)
            if cached is not None:
                return cached, True
            payload = compute()
            self.set(namespace, path, content, context, payload)
            return payload, False

    def stats(self) -> Dict[str, Any]:
        with self._stats_lock:
            data = dict(self._stats)
            data["entry_count"] = data["hits"] + data["misses"]
            data["hit_rate"] = (
                round(data["hits"] / data["entry_count"], 4)
                if data["entry_count"] else 0.0
            )
            data["files_reanalyzed"] = data["misses"]
            data["errors"] = list(self.errors[:20])
            return data
