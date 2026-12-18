"""Small persistent learning state, resume stack and learner documents."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any

from bt_common import (
    SCHEMA_VERSION,
    SUPPORT_LEVELS,
    STUDY_MODES,
    Store,
    UserError,
    atomic_write_json,
    atomic_write_text,
    file_lock,
    read_json,
    utcnow,
)
from bt_index import printed_label_for_pdf

ANCHOR_TYPES = (
    "section_start",
    "page_start",
    "text_anchor",
    "paragraph",
    "definition",
    "theorem",
    "lemma",
    "corollary",
    "proposition",
    "example",
    "remark",
    "proof",
    "equation",
    "exercise",
    "sentence",
)
POSITIONS = ("at", "before", "after")
LOCATION_TYPES = ("section", "page")
CONCEPT_STATUSES = ("unseen", "introduced", "understood", "applied", "mastered", "needs_review")
VOCAB_STATUSES = ("introduced", "familiar", "understood", "mastered", "needs_review")
VOCAB_CATEGORIES = ("general_academic", "mathematical_english", "domain")


def state_path(store: Store, book_id: str) -> Path:
    return store.book_dir(book_id) / "state.json"


def backup_path(store: Store, book_id: str) -> Path:
    return store.book_dir(book_id) / "backups" / "state.last.json"


def lock_path(store: Store, book_id: str) -> Path:
    return store.book_dir(book_id) / ".state.lock"


def default_state(book_id: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "book_id": book_id,
        "current": {
            "location_type": "section",
            "section_id": None,
            "pdf_page": None,
            "printed_page": None,
            "offset_chars": 0,
            "text_anchor": "",
            "anchor_type": "section_start",
            "anchor_id": None,
            "position": "at",
            "context_before": "",
            "context_after": "",
            "text_fingerprint": "",
            "status": "not_started",
            "last_understood": [],
            "unresolved": [],
            "next_action": "",
            "updated_at": None,
        },
        "mode": "reading",
        "language_support": None,
        "resume_stack": [],
        "sections": {},
        "last_shown": None,
        "created_at": utcnow(),
        "updated_at": utcnow(),
    }


def infer_location_type(current: dict[str, Any]) -> str:
    """Infer missing v1 location types without guessing against the saved evidence."""
    kind = current.get("location_type")
    # Recover malformed v1.1 page-only saves, including not_started records.
    if current.get("section_id") is None and current.get("pdf_page") is not None:
        return "page"
    if kind in LOCATION_TYPES:
        return kind
    return "section"


def normalize_state(state: dict[str, Any]) -> dict[str, Any]:
    """Lossless, idempotent additive migration for v1 state objects."""
    current = state.get("current")
    if isinstance(current, dict):
        current["location_type"] = infer_location_type(current)
        if current["location_type"] == "page" and current.get("status") == "not_started":
            current["status"] = "reading"
        current.setdefault("context_before", "")
        current.setdefault("context_after", "")
        current.setdefault("text_fingerprint", "")
    return state


def _state_valid(value: Any) -> bool:
    return isinstance(value, dict) and isinstance(value.get("current"), dict)


def _history(store: Store, book_id: str, event: dict[str, Any]) -> None:
    folder = store.book_dir(book_id) / "history"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{utcnow()[:7]}.jsonl"
    event = {"at": utcnow(), **event}
    with target.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")


def load_state(store: Store, book_id: str, recover: bool = True) -> dict[str, Any]:
    path = state_path(store, book_id)
    primary: Any = None
    try:
        primary = read_json(path)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        primary = None
    if _state_valid(primary):
        return normalize_state(primary)
    if not path.exists():
        return normalize_state(default_state(book_id))
    if recover:
        try:
            backup = read_json(backup_path(store, book_id))
        except (json.JSONDecodeError, UnicodeDecodeError, OSError):
            backup = None
        if _state_valid(backup):
            atomic_write_json(path, backup)
            _history(store, book_id, {"type": "state_recovered_from_backup"})
            return normalize_state(backup)
    raise UserError(
        "state.json is invalid and no valid backup is available. Inspect the file; "
        "do not overwrite it automatically."
    )


def _write_derived(store: Store, book_id: str, state: dict[str, Any]) -> None:
    book_dir = store.book_dir(book_id)
    manifest = store.load_manifest(book_id)
    title = manifest.get("title") or book_id
    current = state.get("current", {})
    entries = manifest.get("entries", [])
    entry_by_id = {entry["id"]: entry for entry in entries}
    current_entry = entry_by_id.get(current.get("section_id")) if current.get("section_id") else None
    current_title = (
        current_entry["title"]
        if current_entry
        else ("(page mode)" if current.get("pdf_page") is not None else "(not started)")
    )
    support = state.get("language_support") or "(learner default)"
    lines = [
        "# 当前学习断点",
        "",
        f"- 教材：{title} (`{book_id}`)",
        f"- 当前位置：{current.get('section_id') or '—'} {current_title}",
        f"- 位置类型：{current.get('location_type', 'section')}",
        f"- PDF 页：{current.get('pdf_page') or '—'}；印刷页：{current.get('printed_page') or '—'}",
        f"- 文本偏移：{current.get('offset_chars', 0)}",
        f"- 锚点：{current.get('anchor_type', 'section_start')}；{current.get('text_anchor') or '—'}",
        f"- 位置关系：{current.get('position', 'at')}；状态：{current.get('status', 'not_started')}",
        f"- 模式：{state.get('mode', 'reading')}；本次语言支持：{support}",
        f"- 尚未解决：{'; '.join(str(x) for x in current.get('unresolved', [])) or '—'}",
        f"- 下一步：{current.get('next_action') or '—'}",
        f"- 更新时间：{current.get('updated_at') or '—'}",
        "",
        "> 这是从 state.json 生成的只读副本；机器可读状态以 state.json 为准。",
        "",
    ]
    atomic_write_text(book_dir / "CURRENT.md", "\n".join(lines))

    order = {entry["id"]: index for index, entry in enumerate(entries)}
    section_rows = sorted(
        state.get("sections", {}).items(), key=lambda item: order.get(item[0], 100000)
    )
    progress = [
        f"# {title} — 学习进度",
        "",
        f"最后更新：{state.get('updated_at')}",
        "",
        "| Section | 状态 | 已学到的位置 | 尚未解决 |",
        "|---|---|---|---|",
    ]
    for section_id, info in section_rows:
        entry = entry_by_id.get(section_id, {})
        label = f"{section_id} {entry.get('title', '')}".strip()
        unresolved = "; ".join(str(x) for x in info.get("unresolved", [])) or "—"
        position = (
            f"char {info.get('offset_chars', 0)}"
            if info.get("offset_chars") is not None
            else "—"
        )
        progress.append(
            f"| {label} | {info.get('status', 'not_started')} | {position} | {unresolved} |"
        )
    if not section_rows:
        progress.append("| — | not_started | — | — |")
    progress.extend(["", "> 这是从 state.json 生成的只读副本。", ""])
    atomic_write_text(book_dir / "PROGRESS.md", "\n".join(progress))


def _commit(
    store: Store,
    book_id: str,
    previous: dict[str, Any] | None,
    state: dict[str, Any],
) -> None:
    normalize_state(state)
    state["schema_version"] = SCHEMA_VERSION
    state["book_id"] = book_id
    state["updated_at"] = utcnow()
    if previous is not None and _state_valid(previous):
        atomic_write_json(backup_path(store, book_id), previous)
    atomic_write_json(state_path(store, book_id), state)
    _write_derived(store, book_id, state)


def _normalize_section_state(
    state: dict[str, Any], section_id: str, **updates: Any
) -> dict[str, Any]:
    info = state.setdefault("sections", {}).setdefault(section_id, {})
    info.setdefault("status", "not_started")
    info.setdefault("last_understood", [])
    info.setdefault("unresolved", [])
    info.setdefault("next_action", "")
    info.setdefault("offset_chars", 0)
    for key, value in updates.items():
        if value is not None:
            info[key] = value
    info["updated_at"] = utcnow()
    return info


def checkpoint(store: Store, book_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise UserError("Checkpoint input must be a JSON object.")
    manifest = store.load_manifest(book_id)
    entries = {entry["id"]: entry for entry in manifest.get("entries", [])}
    with file_lock(lock_path(store, book_id)):
        state = load_state(store, book_id)
        previous = deepcopy(state)
        current = state["current"]
        if "pdf_page" in patch and not patch.get("section_id") and "location_type" not in patch:
            patch = dict(patch, location_type="page")
        if "location_type" in patch and patch["location_type"] not in LOCATION_TYPES:
            raise UserError("location_type must be one of: section, page")
        if (
            patch.get("location_type") == "page"
            and (current.get("location_type") != "page"
                 or patch.get("pdf_page", current.get("pdf_page")) != current.get("pdf_page"))
        ):
            # Entering page mode is an explicit context switch: never inherit
            # a section-local offset or anchor.
            current.update(
                {
                    "section_id": None,
                    "offset_chars": 0,
                    "text_anchor": "",
                    "anchor_type": "page_start",
                    "anchor_id": None,
                    "position": "at",
                    "context_before": "",
                    "context_after": "",
                    "text_fingerprint": "",
                    "status": "reading",
                    "last_understood": [],
                    "unresolved": [],
                    "next_action": "",
                }
            )
            if "pdf_page" not in patch:
                raise UserError("A page-mode checkpoint requires pdf_page.")
        if "mode" in patch:
            if patch["mode"] not in STUDY_MODES:
                raise UserError(f"mode must be one of: {', '.join(STUDY_MODES)}")
            state["mode"] = patch["mode"]
        if "language_support" in patch:
            support = patch["language_support"]
            if support not in (None, *SUPPORT_LEVELS):
                raise UserError(f"language_support must be null or one of: {', '.join(SUPPORT_LEVELS)}")
            state["language_support"] = support
        if "section_id" in patch:
            section_id = patch["section_id"]
            if section_id is not None and section_id not in entries:
                raise UserError(f"Unknown section id: {section_id}")
            if section_id != current.get("section_id") and section_id is not None:
                current["offset_chars"] = 0
                current["text_anchor"] = ""
                current["anchor_type"] = "section_start"
                current["anchor_id"] = None
                current["position"] = "at"
                current["context_before"] = ""
                current["context_after"] = ""
                current["text_fingerprint"] = ""
                current["status"] = "reading"
                current["last_understood"] = []
                current["unresolved"] = []
                current["next_action"] = ""
            current["section_id"] = section_id
            if section_id is not None:
                current["location_type"] = "section"
        if "location_type" in patch:
            current["location_type"] = patch["location_type"]
        if current.get("location_type") == "page":
            if "section_id" not in patch:
                current["section_id"] = None
            elif current.get("section_id") is not None:
                raise UserError("Page mode cannot retain a section_id; pass section_id: null.")
        section_id = current.get("section_id")
        entry = entries.get(section_id) if section_id else None
        if entry is not None and previous["current"].get("section_id") != section_id:
            current["pdf_page"] = entry.get("pdf_page_start")
            current["printed_page"] = entry.get("printed_page_start")
        if "pdf_page" in patch:
            try:
                page = int(patch["pdf_page"])
            except (TypeError, ValueError) as exc:
                raise UserError("pdf_page must be an integer.") from exc
            if not 1 <= page <= manifest["page_count"]:
                raise UserError(f"PDF page out of range: {page}")
            current["pdf_page"] = page
            current["printed_page"] = patch.get(
                "printed_page", printed_label_for_pdf(manifest, page)
            )
        elif "printed_page" in patch:
            current["printed_page"] = str(patch["printed_page"])
        if "offset_chars" in patch:
            try:
                offset = int(patch["offset_chars"])
            except (TypeError, ValueError) as exc:
                raise UserError("offset_chars must be an integer.") from exc
            if offset < 0:
                raise UserError("offset_chars cannot be negative.")
            current["offset_chars"] = offset
        old = previous["current"]
        moved = any(current.get(k) != old.get(k) for k in
                    ("location_type", "section_id", "offset_chars")) or (
            current["location_type"] == "page" and old.get("pdf_page") != current.get("pdf_page")
        )
        if moved or "text_anchor" in patch:
            current.update(text_anchor="", anchor_type=current["location_type"] + "_start",
                           position="at", anchor_id=None, context_before="", context_after="",
                           text_fingerprint="")
            current.pop("cursor_anchor", None)
        if "anchor_type" in patch:
            if patch["anchor_type"] not in ANCHOR_TYPES:
                raise UserError(f"anchor_type must be one of: {', '.join(ANCHOR_TYPES)}")
            current["anchor_type"] = patch["anchor_type"]
        for field in ("context_before", "context_after", "text_fingerprint"):
            if field in patch:
                current[field] = str(patch[field] or "")
        if "text_anchor" in patch:
            current["text_anchor"] = str(patch["text_anchor"] or "")
            if "context_before" not in patch:
                current["context_before"] = ""
            if "context_after" not in patch:
                current["context_after"] = ""
        if "anchor_id" in patch:
            current["anchor_id"] = patch["anchor_id"]
        if "position" in patch:
            if patch["position"] not in POSITIONS:
                raise UserError("position must be one of: at, before, after")
            current["position"] = patch["position"]
        if "status" in patch:
            current["status"] = patch["status"]
        for field in ("last_understood", "unresolved"):
            if field in patch:
                value = patch[field]
                if not isinstance(value, list):
                    raise UserError(f"{field} must be a JSON list.")
                current[field] = value
        if "next_action" in patch:
            current["next_action"] = str(patch["next_action"] or "")
        if current.get("location_type") == "page":
            if current.get("pdf_page") is None:
                raise UserError("A page-mode checkpoint requires pdf_page.")
            if current.get("status") == "not_started":
                current["status"] = "reading"
        if current.get("text_anchor") and current["anchor_type"] in ("page_start", "section_start"):
            current["anchor_type"] = "text_anchor"
        if moved or "text_anchor" in patch or "offset_chars" in patch:
            if not section_id and current["location_type"] != "page":
                raise UserError("Specify a section or PDF page for a checkpoint.")
            from bt_reader import anchor_context
            current.update(anchor_context(store, book_id, current))
        current["updated_at"] = utcnow()
        if section_id:
            updates = {
                "offset_chars": current.get("offset_chars", 0),
                "status": current.get("status") or "reading",
                "last_understood": current.get("last_understood", []),
                "unresolved": current.get("unresolved", []),
                "next_action": current.get("next_action", ""),
            }
            _normalize_section_state(state, section_id, **updates)
        _commit(store, book_id, previous, state)
        _history(
            store,
            book_id,
            {
                "type": "checkpoint",
                "section_id": current.get("section_id"),
                "pdf_page": current.get("pdf_page"),
                "offset_chars": current.get("offset_chars"),
                "status": current.get("status"),
                "mode": state.get("mode"),
            },
        )
    return {
        "saved": True,
        "book_id": book_id,
        "section_id": current.get("section_id"),
        "pdf_page": current.get("pdf_page"),
        "printed_page": current.get("printed_page"),
        "offset_chars": current.get("offset_chars"),
        "status": current.get("status"),
        "mode": state.get("mode"),
        "language_support": state.get("language_support"),
        "next_action": current.get("next_action"),
    }


def record_last_shown(
    store: Store,
    book_id: str,
    *,
    section_id: str | None = None,
    pdf_page: int | None = None,
    printed_page: str | None = None,
    offset_chars: int | None = None,
    end_char: int | None = None,
    location_type: str | None = None,
) -> None:
    with file_lock(lock_path(store, book_id)):
        state = load_state(store, book_id)
        previous = deepcopy(state)
        state["last_shown"] = {
            "location_type": location_type or (
                "section" if section_id is not None else "page"
            ),
            "section_id": section_id,
            "pdf_page": pdf_page,
            "printed_page": printed_page,
            "offset_chars": offset_chars,
            "end_char": end_char,
            "at": utcnow(),
        }
        _commit(store, book_id, previous, state)


def effective_support(store: Store, state: dict[str, Any]) -> str:
    if state.get("language_support"):
        return str(state["language_support"])
    prefs = read_json(store.preferences_path, {}) or {}
    return str(prefs.get("english", {}).get("support_level") or "B")


def resume_summary(store: Store, book_id: str) -> dict[str, Any]:
    manifest = store.load_manifest(book_id)
    state = load_state(store, book_id)
    current = state.get("current", {})
    entry = None
    if current.get("section_id"):
        entry = next(
            (e for e in manifest.get("entries", []) if e["id"] == current["section_id"]),
            None,
        )
    stack = state.get("resume_stack", [])
    result: dict[str, Any] = {
        "book_id": book_id,
        "title": manifest.get("title"),
        "mode": state.get("mode", "reading"),
        "language_support": effective_support(store, state),
        "current": {
            "location_type": current.get("location_type", "section"),
            "section_id": current.get("section_id"),
            "section_title": entry.get("title") if entry else None,
            "pdf_page": current.get("pdf_page"),
            "printed_page": current.get("printed_page"),
            "offset_chars": current.get("offset_chars", 0),
            "anchor_type": current.get("anchor_type", "section_start"),
            "anchor_id": current.get("anchor_id"),
            "text_anchor": current.get("text_anchor", ""),
            "position": current.get("position", "at"),
            "status": current.get("status", "not_started"),
            "last_understood": current.get("last_understood", [])[-3:],
            "unresolved": current.get("unresolved", [])[:5],
            "next_action": current.get("next_action", ""),
        },
        "resume_stack_depth": len(stack),
        "resume_stack_top": (
            {"question": stack[-1].get("question"), "return_section": stack[-1].get("current", {}).get("section_id")}
            if stack
            else None
        ),
    }
    last_shown = state.get("last_shown")
    if last_shown:
        result["last_shown"] = {
            "section_id": last_shown.get("section_id"),
            "pdf_page": last_shown.get("pdf_page"),
            "end_char": last_shown.get("end_char"),
        }
    if current.get("section_id") is None and current.get("pdf_page") is None:
        first = next(
            (e for e in manifest.get("entries", []) if e.get("type") == "chapter"),
            None,
        )
        if first:
            result["start_hint"] = {
                "section_id": first["id"],
                "pdf_page": first.get("pdf_page_start"),
                "printed_page": first.get("printed_page_start"),
            }
    return result


def push_supplement(
    store: Store,
    book_id: str,
    *,
    question: str,
    section_id: str | None = None,
    pdf_page: int | None = None,
    offset_chars: int | None = None,
) -> dict[str, Any]:
    question = " ".join(question.split()).strip()
    if not question:
        raise UserError("A short supplement question is required.")
    manifest = store.load_manifest(book_id)
    entries = {entry["id"]: entry for entry in manifest.get("entries", [])}
    with file_lock(lock_path(store, book_id)):
        state = load_state(store, book_id)
        previous = deepcopy(state)
        frame = {
            "question": question,
            "current": deepcopy(state["current"]),
            "mode": state.get("mode", "reading"),
            "language_support": state.get("language_support"),
            "pushed_at": utcnow(),
        }
        state.setdefault("resume_stack", []).append(frame)
        if section_id is not None:
            if section_id not in entries:
                raise UserError(f"Unknown section id: {section_id}")
            state["current"] = {
                **deepcopy(state["current"]),
                "location_type": "section",
                "section_id": section_id,
                "pdf_page": entries[section_id].get("pdf_page_start"),
                "printed_page": entries[section_id].get("printed_page_start"),
                "offset_chars": 0,
                "text_anchor": "",
                "anchor_type": "section_start",
                "anchor_id": None,
                "position": "at",
                "context_before": "",
                "context_after": "",
                "text_fingerprint": "",
                "status": "reading",
                "last_understood": [],
                "unresolved": [question],
                "next_action": "Teach only the prerequisite needed for this question.",
                "updated_at": utcnow(),
            }
        elif pdf_page is not None:
            state["current"].update(
                {
                    "location_type": "page",
                    "section_id": None,
                    "pdf_page": int(pdf_page),
                    "printed_page": printed_label_for_pdf(manifest, int(pdf_page)),
                    "offset_chars": int(offset_chars or 0),
                    "text_anchor": "",
                    "anchor_type": "page_start",
                    "position": "at",
                    "context_before": "",
                    "context_after": "",
                    "text_fingerprint": "",
                    "status": "reading",
                }
            )
        if section_id is not None or pdf_page is not None:
            from bt_reader import anchor_context
            current = state["current"]
            current["offset_chars"] = int(offset_chars or 0)
            current["anchor_id"] = None
            current.update(anchor_context(store, book_id, current))
        _commit(store, book_id, previous, state)
        _history(store, book_id, {"type": "supplement_push", "question": question})
    return {"pushed": True, "question": question, "depth": len(state["resume_stack"])}


def pop_supplement(store: Store, book_id: str) -> dict[str, Any]:
    with file_lock(lock_path(store, book_id)):
        state = load_state(store, book_id)
        stack = state.get("resume_stack", [])
        if not stack:
            raise UserError("The resume stack is empty.")
        previous = deepcopy(state)
        frame = stack.pop()
        state["current"] = normalize_state({"current": deepcopy(frame["current"])})["current"]
        state["current"]["updated_at"] = utcnow()
        if frame.get("mode") in STUDY_MODES:
            state["mode"] = frame["mode"]
        if "language_support" in frame:
            state["language_support"] = frame.get("language_support")
        _commit(store, book_id, previous, state)
        _history(store, book_id, {"type": "supplement_pop", "question": frame.get("question")})
    return {
        "returned": True,
        "resolved_question": frame.get("question"),
        "section_id": state["current"].get("section_id"),
        "pdf_page": state["current"].get("pdf_page"),
        "offset_chars": state["current"].get("offset_chars", 0),
        "mode": state.get("mode", "reading"),
        "depth": len(stack),
    }


def ensure_learner_documents(store: Store) -> None:
    """Create editable human views without replacing user edits."""
    if not store.profile_path.exists():
        atomic_write_text(
            store.profile_path,
            "# Learner profile\n\n"
            "This file is a human-readable, editable overview. Detailed preferences and "
            "evidence live in `preferences.json`; vocabulary lives in `vocabulary.sqlite`.\n\n"
            "- English support level: B (balanced bilingual; adjustable at any time).\n"
            "- Self-reported English: Not specified\n"
            "- Mathematics / programming background: **unknown** — observe; do not assume.\n"
            "- Autonomy: the learner controls duration and may stop at any point.\n"
            "- No quotas, streaks, forced review, reminders or automatic tasks.\n",
        )
    if not store.english_path.exists():
        atomic_write_text(
            store.english_path,
            "# English learning evidence\n\n"
            "Only record observed evidence, with a date and context. Absence of evidence is unknown.\n"
            "Keep reading comprehension, mathematical notation, mathematical English and conceptual "
            "understanding separate.\n",
        )
