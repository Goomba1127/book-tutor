"""Shared paths, atomic storage and small helpers for book-tutor."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
import unicodedata
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

SCHEMA_VERSION = 1
TITLE = "book-tutor"
SUPPORT_LEVELS = ("A", "B", "C", "D")
STUDY_MODES = (
    "reading",
    "tutor",
    "deep_dive",
    "english",
    "practice",
    "review",
    "socratic",
    "companion",
)
SECTION_STATUSES = ("not_started", "reading", "paused", "completed", "needs_review")


class UserError(Exception):
    """An expected error that should be shown without a traceback."""


def utcnow() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def collapse_ws(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def slugify(value: str, fallback: str = "book") -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-").lower()
    value = re.sub(r"-{2,}", "-", value)
    return value[:72].strip("-") or fallback


def key_text(value: str) -> str:
    """Case/space/punctuation-insensitive key for prose matching."""
    value = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", value, flags=re.UNICODE)


def approx_tokens(value: str) -> int:
    """A deliberately rough estimate, not a model tokenizer count."""
    return max(1, (len(value) + 3) // 4)


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def pretty_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    """Write in the same directory, fsync, then atomically replace."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temp_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink(missing_ok=True)


def atomic_write_json(path: Path, value: Any) -> None:
    atomic_write_text(path, pretty_json(value))
    with Path(path).open("r", encoding="utf-8") as handle:
        json.load(handle)


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with Path(path).open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default


@contextmanager
def file_lock(lock_path: Path, timeout: float = 8.0) -> Iterator[None]:
    """Exclusive advisory lock. The lock file itself is harmless and retained."""
    lock_path = Path(lock_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise UserError(
                        "The learning state is being updated by another process; retry shortly."
                    )
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _initial_preferences() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "english": {
            "support_level": "B",
            "self_reported": "Not specified",
            "notes": [
                "Wants to read English textbooks directly and gradually rely less on Chinese.",
                "Do not infer mathematical or programming ability from English level.",
            ],
            "observations": [],
        },
        "learning": {
            "background": {"mathematics": "unknown", "programming": "unknown"},
            "preferences": [
                "The learner controls duration and may stop at any point, including mid-proof.",
                "No quotas, streaks, forced review, reminders or automatic tasks.",
                "No questionnaire before each session; start with a small unit unless asked otherwise.",
                "English terminology stays in English once learned. Keep mathematics accurate.",
            ],
            "teaching_style": "Concise first; expand when asked. Distinguish textbook content from supplements.",
            "examples": ["computer science when natural"],
        },
        "updated_at": utcnow(),
    }


class Store:
    """Filesystem layout. Program files live outside this store."""

    def __init__(self, root: str | os.PathLike[str]):
        self.root = Path(root).expanduser().resolve()
        self.config_path = self.root / "config.json"
        self.learner_dir = self.root / "learner"
        self.books_dir = self.root / "books"
        self.preferences_path = self.learner_dir / "preferences.json"
        self.profile_path = self.learner_dir / "PROFILE.md"
        self.english_path = self.learner_dir / "english.md"
        self.vocab_path = self.learner_dir / "vocabulary.sqlite"
        self.vocab_lock = self.learner_dir / ".vocabulary.lock"

    def init(self) -> None:
        self.learner_dir.mkdir(parents=True, exist_ok=True)
        self.books_dir.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            atomic_write_json(
                self.config_path,
                {
                    "schema_version": SCHEMA_VERSION,
                    "created_at": utcnow(),
                    "default_language_support": "B",
                    "default_max_chars": 3000,
                },
            )
        if not self.preferences_path.exists():
            atomic_write_json(self.preferences_path, _initial_preferences())

    def book_dir(self, book_id: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,71}", book_id):
            raise UserError(f"Invalid book id: {book_id!r}")
        return self.books_dir / book_id

    def book_manifest_path(self, book_id: str) -> Path:
        return self.book_dir(book_id) / "manifest.json"

    def list_book_ids(self) -> list[str]:
        if not self.books_dir.exists():
            return []
        return sorted(
            p.name
            for p in self.books_dir.iterdir()
            if p.is_dir() and (p / "manifest.json").is_file()
        )

    def resolve_book_id(self, requested: str) -> str:
        requested = requested.strip()
        if not requested:
            raise UserError("Please provide --book BOOK_ID.")
        candidate = requested.lower()
        if candidate in self.list_book_ids():
            return candidate
        matches: list[str] = []
        for book_id in self.list_book_ids():
            try:
                manifest = read_json(self.book_manifest_path(book_id), {})
            except (json.JSONDecodeError, OSError):
                continue
            title = str(manifest.get("title") or "")
            if requested.casefold() == title.casefold() or slugify(title) == candidate:
                matches.append(book_id)
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise UserError("That title matches several books; use the book id instead.")
        known = ", ".join(self.list_book_ids()) or "(none registered)"
        raise UserError(f"Unknown book {requested!r}. Registered books: {known}")

    def load_manifest(self, book_id: str) -> dict[str, Any]:
        path = self.book_manifest_path(book_id)
        try:
            manifest = read_json(path)
        except json.JSONDecodeError as exc:
            raise UserError(f"manifest.json is not valid JSON: {exc}") from exc
        if not isinstance(manifest, dict):
            raise UserError(f"Cannot read manifest for book {book_id!r}.")
        return manifest


def get_store(data_dir: str | None = None) -> Store:
    root = (
        data_dir
        or os.environ.get("BOOKTUTOR_HOME")
        or str(Path.home() / "Documents" / "BookTutor")
    )
    store = Store(root)
    store.init()
    return store


def source_stat(path: str | os.PathLike[str]) -> dict[str, Any]:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise UserError(f"PDF not found: {p}")
    st = p.stat()
    return {
        "source_path": str(p),
        "file_size": st.st_size,
        "file_mtime_ns": st.st_mtime_ns,
        "file_mtime": datetime.fromtimestamp(st.st_mtime, timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
    }


def source_changed(manifest: dict[str, Any]) -> str | None:
    path = Path(str(manifest.get("source_path", "")))
    if not path.is_file():
        return "The original PDF path no longer exists. Restore it or rebind the book."
    st = path.stat()
    if st.st_size != manifest.get("file_size") or st.st_mtime_ns != manifest.get("file_mtime_ns"):
        return "The PDF changed since it was registered. Run validate/reindex before reading."
    return None
