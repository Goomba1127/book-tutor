"""Learner records: vocabulary, concepts, misconceptions, notes and study cards."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from bt_common import (
    Store,
    UserError,
    atomic_write_text,
    collapse_ws,
    utcnow,
)
from bt_state import CONCEPT_STATUSES, VOCAB_CATEGORIES, VOCAB_STATUSES

MAX_CARD_CHARS = 6000


def _safe_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]+", "_", value).strip("._")
    if not name or name in (".", ".."):
        raise UserError("Invalid record identifier.")
    return name


def _json_read(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise UserError(f"Corrupt JSON record: {path}") from exc


def _json_write(path: Path, value: Any) -> None:
    atomic_write_text(
        path, json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    )


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)


# ---------------------------------------------------------------------------
# Vocabulary


def vocab_db_path(store: Store) -> Path:
    return store.learner_dir / "vocabulary.sqlite"


def _connect(store: Store) -> sqlite3.Connection:
    store.init()
    conn = sqlite3.connect(vocab_db_path(store))
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS vocabulary (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            term TEXT NOT NULL,
            normalized_term TEXT NOT NULL,
            category TEXT NOT NULL,
            domain TEXT NOT NULL DEFAULT '',
            sense TEXT NOT NULL DEFAULT '',
            simple_english TEXT,
            chinese_hint TEXT,
            example TEXT,
            source_book TEXT,
            source_section TEXT,
            status TEXT NOT NULL DEFAULT 'introduced',
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            encounter_count INTEGER NOT NULL DEFAULT 1,
            evidence TEXT,
            UNIQUE (normalized_term, category, domain, sense)
        )
        """
    )
    conn.commit()
    return conn


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


def vocab_upsert(
    store: Store, item: dict[str, Any], *, count_encounter: bool = False
) -> dict[str, Any]:
    term = collapse_ws(str(item.get("term") or "")).strip()
    if not term:
        raise UserError("Vocabulary term is required.")
    category = str(item.get("category") or "domain")
    if category not in VOCAB_CATEGORIES:
        raise UserError(
            "category must be one of: " + ", ".join(sorted(VOCAB_CATEGORIES))
        )
    status = str(item.get("status") or "introduced")
    if status not in VOCAB_STATUSES:
        raise UserError("status must be one of: " + ", ".join(sorted(VOCAB_STATUSES)))
    normalized = term.casefold()
    domain = str(item.get("domain") or "")
    sense = str(item.get("sense") or "")
    now = utcnow()
    writable = (
        "simple_english",
        "chinese_hint",
        "example",
        "source_book",
        "source_section",
        "evidence",
    )
    conn = _connect(store)
    try:
        row = conn.execute(
            "SELECT * FROM vocabulary WHERE normalized_term=? AND category=? "
            "AND domain=? AND sense=?",
            (normalized, category, domain, sense),
        ).fetchone()
        if row is None:
            conn.execute(
                """
                INSERT INTO vocabulary (
                    term, normalized_term, category, domain, sense,
                    simple_english, chinese_hint, example, source_book,
                    source_section, status, first_seen, last_seen,
                    encounter_count, evidence
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    term,
                    normalized,
                    category,
                    domain,
                    sense,
                    item.get("simple_english"),
                    item.get("chinese_hint"),
                    item.get("example"),
                    item.get("source_book"),
                    item.get("source_section"),
                    status,
                    now,
                    now,
                    1,
                    item.get("evidence"),
                ),
            )
            action = "created"
        else:
            updates: list[str] = []
            params: list[Any] = []
            for key in writable:
                if item.get(key) is not None:
                    updates.append(f"{key}=?")
                    params.append(item[key])
            if item.get("status") is not None:
                updates.append("status=?")
                params.append(status)
            if count_encounter:
                updates.extend(["last_seen=?", "encounter_count=encounter_count+1"])
                params.append(now)
            else:
                updates.append("last_seen=last_seen")  # no state change without evidence
            params.append(row["id"])
            if updates:
                conn.execute(
                    f"UPDATE vocabulary SET {', '.join(updates)} WHERE id=?", params
                )
            action = "updated"
        conn.commit()
        saved = conn.execute(
            "SELECT * FROM vocabulary WHERE normalized_term=? AND category=? "
            "AND domain=? AND sense=?",
            (normalized, category, domain, sense),
        ).fetchone()
        return {"action": action, "record": _row_dict(saved)}
    finally:
        conn.close()


def vocab_lookup(store: Store, term: str, *, limit: int = 10) -> dict[str, Any]:
    normalized = collapse_ws(term).strip().casefold()
    if not normalized:
        raise UserError("Vocabulary term is required.")
    limit = max(1, min(int(limit), 50))
    if not vocab_db_path(store).exists():
        return {"term": term, "matches": [], "count": 0}
    conn = _connect(store)
    try:
        rows = conn.execute(
            "SELECT * FROM vocabulary WHERE normalized_term=? "
            "ORDER BY last_seen DESC LIMIT ?",
            (normalized, limit),
        ).fetchall()
        return {
            "term": term,
            "matches": [_row_dict(row) for row in rows],
            "count": len(rows),
        }
    finally:
        conn.close()


def vocab_list(
    store: Store,
    *,
    category: str | None = None,
    status: str | None = None,
    book_id: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict[str, Any]:
    limit = max(1, min(int(limit), 100))
    offset = max(0, int(offset))
    if not vocab_db_path(store).exists():
        return {"items": [], "count": 0, "limit": limit, "offset": offset}
    clauses: list[str] = []
    params: list[Any] = []
    if category:
        clauses.append("category=?")
        params.append(category)
    if status:
        clauses.append("status=?")
        params.append(status)
    if book_id:
        clauses.append("source_book=?")
        params.append(book_id)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    conn = _connect(store)
    try:
        rows = conn.execute(
            f"SELECT * FROM vocabulary{where} ORDER BY last_seen DESC, id DESC "
            "LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) FROM vocabulary{where}", params
        ).fetchone()[0]
        return {
            "items": [_row_dict(row) for row in rows],
            "count": len(rows),
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "has_more": offset + len(rows) < total,
        }
    finally:
        conn.close()


def vocab_update(
    store: Store,
    record_id: int,
    *,
    status: str | None = None,
    evidence: str | None = None,
    count_encounter: bool = False,
) -> dict[str, Any]:
    if status is not None and status not in VOCAB_STATUSES:
        raise UserError("Invalid vocabulary status.")
    conn = _connect(store)
    try:
        row = conn.execute("SELECT * FROM vocabulary WHERE id=?", (int(record_id),)).fetchone()
        if row is None:
            raise UserError(f"Vocabulary id not found: {record_id}")
        fields: dict[str, Any] = {}
        if status is not None:
            fields["status"] = status
        if evidence is not None:
            fields["evidence"] = evidence
        if count_encounter:
            fields["encounter_count"] = int(row["encounter_count"]) + 1
        if fields:
            fields["last_seen"] = utcnow()
            assignments = ", ".join(f"{key}=?" for key in fields)
            conn.execute(
                f"UPDATE vocabulary SET {assignments} WHERE id=?",
                (*fields.values(), int(record_id)),
            )
            conn.commit()
        updated = conn.execute(
            "SELECT * FROM vocabulary WHERE id=?", (int(record_id),)
        ).fetchone()
        return {"action": "updated", "record": _row_dict(updated)}
    finally:
        conn.close()


def vocab_stats(store: Store) -> dict[str, Any]:
    if not vocab_db_path(store).exists():
        return {"total": 0}
    conn = _connect(store)
    try:
        total = conn.execute("SELECT COUNT(*) FROM vocabulary").fetchone()[0]
        by_category = dict(
            conn.execute(
                "SELECT category, COUNT(*) FROM vocabulary GROUP BY category"
            ).fetchall()
        )
        by_status = dict(
            conn.execute(
                "SELECT status, COUNT(*) FROM vocabulary GROUP BY status"
            ).fetchall()
        )
        return {"total": int(total), "by_category": by_category, "by_status": by_status}
    finally:
        conn.close()


def vocab_export(store: Store, target: str, *, fmt: str = "json") -> dict[str, Any]:
    fmt = fmt.lower()
    if fmt not in ("json", "csv"):
        raise UserError("fmt must be json or csv.")
    destination = Path(target).expanduser().resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not vocab_db_path(store).exists():
        rows: list[dict[str, Any]] = []
    else:
        conn = _connect(store)
        try:
            rows = [
                _row_dict(row)
                for row in conn.execute("SELECT * FROM vocabulary ORDER BY id").fetchall()
            ]
        finally:
            conn.close()
    if fmt == "json":
        atomic_write_text(
            destination, json.dumps(rows, ensure_ascii=False, indent=2) + "\n"
        )
    else:
        fields = [
            "id",
            "term",
            "category",
            "domain",
            "sense",
            "simple_english",
            "chinese_hint",
            "example",
            "source_book",
            "source_section",
            "status",
            "first_seen",
            "last_seen",
            "encounter_count",
            "evidence",
        ]
        with destination.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row.get(key) for key in fields})
    return {"path": str(destination), "count": len(rows), "format": fmt}


# ---------------------------------------------------------------------------
# Concepts and misconceptions


def _concept_path(store: Store, book_id: str) -> Path:
    return store.book_dir(book_id) / "concepts.json"


def concept_record(
    store: Store,
    book_id: str,
    concept: str,
    status: str,
    *,
    evidence: str | None = None,
    source_section: str | None = None,
) -> dict[str, Any]:
    store.load_manifest(book_id)  # validates book id
    concept = collapse_ws(concept).strip()
    if not concept:
        raise UserError("Concept name is required.")
    if status not in CONCEPT_STATUSES:
        raise UserError("status must be one of: " + ", ".join(sorted(CONCEPT_STATUSES)))
    path = _concept_path(store, book_id)
    records = _json_read(path, {})
    key = concept.casefold()
    now = utcnow()
    previous = records.get(key)
    record = {
        "concept": concept,
        "status": status,
        "evidence": evidence,
        "source_section": source_section,
        "first_recorded": previous["first_recorded"] if previous else now,
        "updated_at": now,
    }
    records[key] = record
    _json_write(path, records)
    _append_jsonl(
        store.book_dir(book_id) / "history" / f"concepts-{now[:7]}.jsonl",
        record,
    )
    return record


def concept_list(store: Store, book_id: str, *, limit: int = 20) -> dict[str, Any]:
    store.load_manifest(book_id)
    records = list(_json_read(_concept_path(store, book_id), {}).values())
    records.sort(key=lambda item: item.get("updated_at", ""), reverse=True)
    limit = max(1, min(int(limit), 100))
    return {"concepts": records[:limit], "count": min(limit, len(records)), "total": len(records)}


def misconception_add(
    store: Store,
    book_id: str,
    concept: str,
    misconception: str,
    *,
    correction: str | None = None,
    source_section: str | None = None,
) -> dict[str, Any]:
    store.load_manifest(book_id)
    if not concept.strip() or not misconception.strip():
        raise UserError("concept and misconception are required.")
    record = {
        "concept": concept.strip(),
        "misconception": misconception.strip(),
        "correction": correction,
        "source_section": source_section,
        "status": "needs_verification",
        "created_at": utcnow(),
    }
    path = store.book_dir(book_id) / "mistakes.jsonl"
    _append_jsonl(path, record)
    return record


def misconception_list(store: Store, book_id: str, *, limit: int = 10) -> dict[str, Any]:
    store.load_manifest(book_id)
    path = store.book_dir(book_id) / "mistakes.jsonl"
    items: list[dict[str, Any]] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                items.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    limit = max(1, min(int(limit), 50))
    recent = list(reversed(items))[:limit]
    return {"misconceptions": recent, "count": len(recent), "total": len(items)}


# ---------------------------------------------------------------------------
# Study cards and notes


def cards_dir(store: Store, book_id: str) -> Path:
    return store.book_dir(book_id) / "cards"


def save_card(store: Store, book_id: str, section_id: str, content: str) -> dict[str, Any]:
    store.load_manifest(book_id)
    content = content.strip()
    if not content:
        raise UserError("Card content is empty.")
    if len(content) > MAX_CARD_CHARS:
        raise UserError(f"Card content exceeds {MAX_CARD_CHARS} characters.")
    path = cards_dir(store, book_id) / f"{_safe_name(section_id)}.md"
    atomic_write_text(path, content + "\n")
    return {
        "section_id": section_id,
        "path": str(path),
        "chars": len(content),
        "note": "One card per section; saving again replaces this section's card.",
    }


def get_card(store: Store, book_id: str, section_id: str) -> dict[str, Any]:
    store.load_manifest(book_id)
    path = cards_dir(store, book_id) / f"{_safe_name(section_id)}.md"
    if not path.exists():
        raise UserError(f"No saved card for section {section_id}.")
    return {
        "section_id": section_id,
        "path": str(path),
        "content": path.read_text(encoding="utf-8").strip(),
    }


def list_cards(store: Store, book_id: str, *, limit: int = 20) -> dict[str, Any]:
    store.load_manifest(book_id)
    root = cards_dir(store, book_id)
    paths = sorted(root.glob("*.md")) if root.exists() else []
    limit = max(1, min(int(limit), 100))
    return {
        "cards": [
            {"section_id": path.stem, "chars": path.stat().st_size}
            for path in paths[:limit]
        ],
        "total": len(paths),
        "limit": limit,
    }


def save_note(store: Store, book_id: str, section_id: str, content: str) -> dict[str, Any]:
    store.load_manifest(book_id)
    if not content.strip():
        raise UserError("Note content is empty.")
    path = store.book_dir(book_id) / "notes" / f"{_safe_name(section_id)}.md"
    atomic_write_text(path, content.strip() + "\n")
    return {"section_id": section_id, "path": str(path), "chars": len(content.strip())}


def get_note(store: Store, book_id: str, section_id: str) -> dict[str, Any]:
    store.load_manifest(book_id)
    path = store.book_dir(book_id) / "notes" / f"{_safe_name(section_id)}.md"
    if not path.exists():
        raise UserError(f"No note for section {section_id}.")
    return {"section_id": section_id, "path": str(path), "content": path.read_text(encoding="utf-8").strip()}
