#!/usr/bin/env python3
"""book-tutor CLI: deterministic local tools for reading and study records."""

from __future__ import annotations

import argparse
import importlib.util
import importlib.metadata
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any

from bt_common import (
    STUDY_MODES,
    SUPPORT_LEVELS,
    SCHEMA_VERSION,
    Store,
    UserError,
    approx_tokens,
    compact_json,
    get_store,
    pretty_json,
    sha256_file,
    source_stat,
    utcnow,
)
from bt_index import (
    index_book,
    list_books,
    printed_label_for_pdf,
    register_book,
    validate_book,
)
from bt_learning import (
    concept_list,
    concept_record,
    get_card,
    get_note,
    list_cards,
    misconception_add,
    misconception_list,
    save_card,
    save_note,
    vocab_export,
    vocab_list,
    vocab_lookup,
    vocab_stats,
    vocab_update,
    vocab_upsert,
)
from bt_reader import (
    cache_stats,
    clean_cache,
    continue_reading,
    read_page,
    read_section,
    render_cache,
    search_book,
)
from bt_state import (
    ANCHOR_TYPES,
    LOCATION_TYPES,
    POSITIONS,
    checkpoint,
    ensure_learner_documents,
    load_state,
    pop_supplement,
    push_supplement,
    record_last_shown,
    resume_summary,
)


def _print(value: Any, pretty: bool = False) -> None:
    text = pretty_json(value) if pretty else compact_json(value)
    sys.stdout.write(text + "\n")


def _load_patch(args: argparse.Namespace) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    if args.input:
        path = Path(args.input).expanduser()
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise UserError(f"Cannot read checkpoint input: {exc}") from exc
        if len(raw) > 100_000:
            raise UserError("Checkpoint input is unexpectedly large.")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise UserError(f"Checkpoint input is not valid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise UserError("Checkpoint input must be a JSON object.")
        patch.update(value)
    optional_fields = {
        "section_id": args.section_id,
        "location_type": args.location_type,
        "pdf_page": args.pdf_page,
        "printed_page": args.printed_page,
        "offset_chars": args.offset_chars,
        "anchor_type": args.anchor_type,
        "text_anchor": args.text_anchor,
        "anchor_id": args.anchor_id,
        "position": args.position,
        "status": args.status,
        "next_action": args.next_action,
        "mode": args.mode,
        "language_support": args.language_support,
        "context_before": args.context_before,
        "context_after": args.context_after,
        "text_fingerprint": args.text_fingerprint,
    }
    for key, value in optional_fields.items():
        if value is not None:
            patch[key] = value
    if args.understood is not None:
        patch["last_understood"] = args.understood
    if args.unresolved is not None:
        patch["unresolved"] = args.unresolved
    return patch


def _read_content(args: argparse.Namespace) -> str:
    provided = [bool(args.content is not None), bool(args.file)]
    if sum(provided) != 1:
        raise UserError("Provide exactly one of --content or --file.")
    if args.content is not None:
        return args.content
    if args.file == "-":
        return sys.stdin.read()
    try:
        return Path(args.file).expanduser().read_text(encoding="utf-8")
    except OSError as exc:
        raise UserError(f"Cannot read content file: {exc}") from exc


def cmd_doctor(store: Store, args: argparse.Namespace) -> Any:
    def version(module: str) -> str | None:
        package = {"pypdf": "pypdf", "fitz": "PyMuPDF", "PIL": "Pillow"}[module]
        try:
            return importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            return None

    return {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "store": str(store.root),
        "schema_version": SCHEMA_VERSION,
        "registered_books": len(store.list_book_ids()),
        "pypdf": version("pypdf"),
        "pymupdf_renderer": version("fitz"),
        "pillow": version("PIL"),
        "data_writable": os.access(store.root, os.W_OK),
        "note": "Local PDF parsing runs on this machine. Textbook excerpts sent to the model still use the model provider's terms.",
    }


def cmd_books(store: Store, args: argparse.Namespace) -> Any:
    return {"books": list_books(store), "count": len(store.list_book_ids())}


def cmd_register(store: Store, args: argparse.Namespace) -> Any:
    return register_book(
        store,
        args.pdf,
        book_id=args.book_id,
        title=args.title,
        author=args.author,
        force_hash=not args.fast_hash,
    )


def cmd_index(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    return index_book(
        store,
        book_id,
        toc_pages=args.toc_pages,
        body_end_pdf=args.body_end_pdf,
        require_high_confidence=args.require_high_confidence,
    )


def cmd_validate(store: Store, args: argparse.Namespace) -> Any:
    return validate_book(store, store.resolve_book_id(args.book))


def _brief_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": entry.get("id"),
        "title": entry.get("title"),
        "type": entry.get("type"),
        "printed": [
            entry.get("printed_page_start"),
            entry.get("printed_page_end"),
        ],
        "pdf": [entry.get("pdf_page_start"), entry.get("pdf_page_end")],
        "confidence": entry.get("confidence"),
        "validation": entry.get("validation_status"),
    }


def cmd_toc(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    manifest = store.load_manifest(book_id)
    entries = manifest.get("entries", [])
    limit = max(1, min(int(args.limit), 80))
    offset = max(0, int(args.offset))
    if args.chapter is None:
        chapters = manifest.get("chapters", [])
        page = chapters[offset : offset + limit]
        return {
            "book_id": book_id,
            "title": manifest.get("title"),
            "parts_count": len(manifest.get("parts", [])),
            "chapters_count": len(chapters),
            "returned": len(page),
            "offset": offset,
            "has_more": offset + len(page) < len(chapters),
            "chapters": [_brief_entry(entry) for entry in page],
            "next": "toc --book BOOK --chapter CHAPTER_ID for the sections in one chapter",
        }
    root = next((entry for entry in entries if entry.get("id") == args.chapter), None)
    if root is None:
        # A bare chapter number is sometimes written with a trailing dot.
        root = next(
            (entry for entry in entries if str(entry.get("id")) == args.chapter.rstrip(".")),
            None,
        )
    if root is None:
        raise UserError(f"Unknown TOC id: {args.chapter}")
    children = [entry for entry in entries if entry.get("parent_id") == root.get("id")]
    page = children[offset : offset + limit]
    return {
        "book_id": book_id,
        "entry": _brief_entry(root),
        "children_count": len(children),
        "returned": len(page),
        "offset": offset,
        "has_more": offset + len(page) < len(children),
        "children": [_brief_entry(entry) for entry in page],
    }


def _locate_brief(entry: dict[str, Any]) -> dict[str, Any]:
    """Return only the metadata needed to jump to one indexed TOC entry."""

    return {
        "section_id": entry.get("id"),
        "title": entry.get("title"),
        "type": entry.get("type"),
        "pdf_pages": [entry.get("pdf_page_start"), entry.get("pdf_page_end")],
        "printed_pages": [
            entry.get("printed_page_start"),
            entry.get("printed_page_end"),
        ],
    }


def cmd_locate(store: Store, args: argparse.Namespace) -> Any:
    """Locate an entry with a handful of fields instead of loading the TOC."""

    book_id = store.resolve_book_id(args.book)
    manifest = store.load_manifest(book_id)
    entries = manifest.get("entries", [])
    if args.section:
        wanted = str(args.section).strip()
        entry = next((item for item in entries if str(item.get("id")) == wanted), None)
        if entry is None:
            entry = next(
                (item for item in entries if str(item.get("id")) == wanted.rstrip(".")),
                None,
            )
        if entry is None:
            raise UserError(f"Unknown TOC id: {args.section}")
        result = {"book_id": book_id, **_locate_brief(entry)}
        if entry.get("parent_id"):
            result["parent_id"] = entry["parent_id"]
        return result

    page = int(args.pdf_page)
    if page < 1:
        raise UserError("--pdf-page must be a positive PDF page number.")
    matches = []
    for entry in entries:
        start = entry.get("pdf_page_start")
        end = entry.get("pdf_page_end")
        if isinstance(start, int) and isinstance(end, int) and start <= page <= end:
            matches.append(entry)
    # Prefer the most specific (shortest) span when page ranges overlap.
    matches.sort(
        key=lambda item: (
            (item.get("pdf_page_end") or 0) - (item.get("pdf_page_start") or 0),
            0 if item.get("type") == "section" else 1,
            str(item.get("id") or ""),
        )
    )
    limit = max(1, min(int(getattr(args, "limit", 10)), 20))
    shown = matches[:limit]
    return {
        "book_id": book_id,
        "pdf_page": page,
        "returned": len(shown),
        "matches": [_locate_brief(entry) for entry in shown],
        "has_more": len(matches) > limit,
    }


def _record_read_shown(
    store: Store,
    book_id: str,
    result: dict[str, Any],
    *,
    section_id: str | None,
) -> None:
    record_last_shown(
        store,
        book_id,
        location_type=result.get("location_type") or ("section" if section_id else "page"),
        section_id=section_id,
        pdf_page=result.get("chunk_pdf_page", result.get("pdf_page")),
        printed_page=result.get("chunk_printed_page", result.get("printed_page")),
        offset_chars=result.get("start_char"),
        end_char=result.get("end_char"),
    )
    result["shown_recorded"] = True


def cmd_read(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    if args.section:
        result = read_section(
            store,
            book_id,
            args.section,
            start_char=args.start_char,
            max_chars=args.max_chars,
        )
        if not args.no_mark_shown:
            _record_read_shown(store, book_id, result, section_id=args.section)
        return result
    if args.pdf_page:
        result = read_page(
            store,
            book_id,
            args.pdf_page,
            start_char=args.start_char,
            max_chars=args.max_chars,
            mode=args.mode,
        )
        if not args.no_mark_shown:
            _record_read_shown(store, book_id, result, section_id=None)
        return result
    raise UserError("read needs --section or --pdf-page.")


def cmd_page(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    result = read_page(
        store,
        book_id,
        args.pdf_page,
        start_char=args.start_char,
        max_chars=args.max_chars,
        mode=args.mode,
    )
    if not args.no_mark_shown:
        _record_read_shown(store, book_id, result, section_id=None)
    return result


def cmd_continue(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    result = continue_reading(store, book_id, max_chars=args.max_chars)
    if not args.no_mark_shown and not result.get("needs_confirmation"):
        _record_read_shown(store, book_id, result, section_id=result.get("section_id"))
    return result


def cmd_resume(store: Store, args: argparse.Namespace) -> Any:
    return resume_summary(store, store.resolve_book_id(args.book))


def cmd_checkpoint(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    patch = _load_patch(args)
    if not patch:
        raise UserError("No checkpoint fields supplied.")
    return checkpoint(store, book_id, patch)


def cmd_push_supplement(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    return push_supplement(
        store,
        book_id,
        question=args.question,
        section_id=args.section,
        pdf_page=args.pdf_page,
        offset_chars=args.offset,
    )


def cmd_pop_supplement(store: Store, args: argparse.Namespace) -> Any:
    return pop_supplement(store, store.resolve_book_id(args.book))


def cmd_search(store: Store, args: argparse.Namespace) -> Any:
    return search_book(
        store,
        store.resolve_book_id(args.book),
        args.query,
        limit=args.limit,
        context_chars=args.context_chars,
    )


def cmd_render(store: Store, args: argparse.Namespace) -> Any:
    clip = tuple(args.clip) if args.clip else None
    return render_cache(
        store,
        store.resolve_book_id(args.book),
        args.pdf_page,
        dpi=args.dpi,
        clip=clip,
        output=args.output,
    )


def cmd_stats(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    manifest = store.load_manifest(book_id)
    state = load_state(store, book_id)
    by_type: dict[str, int] = {}
    for entry in manifest.get("entries", []):
        key = str(entry.get("type"))
        by_type[key] = by_type.get(key, 0) + 1
    caches = cache_stats(store, book_id)
    book_dir = store.book_dir(book_id)
    # Only report directory totals here; never print cached textbook text.
    persistent = 0
    for folder in ("concepts", "mistakes", "cards", "notes", "history", "backups"):
        target = book_dir / folder
        if target.exists():
            persistent += sum(p.stat().st_size for p in target.rglob("*") if p.is_file())
    for filename in ("manifest.json", "toc.md", "state.json", "CURRENT.md", "PROGRESS.md", "concepts.json", "mistakes.jsonl"):
        target = book_dir / filename
        if target.exists():
            persistent += target.stat().st_size
    return {
        "book_id": book_id,
        "page_count": manifest.get("page_count"),
        "indexing_status": manifest.get("indexing_status"),
        "validation_status": manifest.get("validation_status"),
        "entries_by_type": by_type,
        "toc_entry_total": len(manifest.get("entries", [])),
        "page_mapping_segments": len(manifest.get("page_mappings", [])),
        "learner_state_chars": len(json.dumps(state, ensure_ascii=False)),
        "learner_state_approx_tokens": approx_tokens(json.dumps(state, ensure_ascii=False)),
        "cache_bytes": caches.get("total_bytes", 0),
        "learning_data_bytes_excluding_cache": persistent,
    }


def cmd_cache_status(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book) if args.book else None
    return cache_stats(store, book_id)


def cmd_cache_clean(store: Store, args: argparse.Namespace) -> Any:
    return clean_cache(
        store,
        store.resolve_book_id(args.book),
        dry_run=not args.apply,
    )


def cmd_vocab_lookup(store: Store, args: argparse.Namespace) -> Any:
    return vocab_lookup(store, args.term, limit=args.limit)


def cmd_vocab_list(store: Store, args: argparse.Namespace) -> Any:
    return vocab_list(
        store,
        category=args.category,
        status=args.status,
        book_id=args.source_book,
        limit=args.limit,
        offset=args.offset,
    )


def cmd_vocab_add(store: Store, args: argparse.Namespace) -> Any:
    item: dict[str, Any] = {}
    if args.input:
        try:
            value = json.loads(Path(args.input).expanduser().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise UserError(f"Cannot read vocabulary JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise UserError("Vocabulary JSON must be an object.")
        item.update(value)
    for key in (
        "term",
        "category",
        "status",
        "domain",
        "sense",
        "simple_english",
        "chinese_hint",
        "example",
        "source_book",
        "source_section",
        "evidence",
    ):
        value = getattr(args, key)
        if value is not None:
            item[key] = value
    return vocab_upsert(store, item, count_encounter=args.count_encounter)


def cmd_vocab_update(store: Store, args: argparse.Namespace) -> Any:
    return vocab_update(
        store,
        args.id,
        status=args.status,
        evidence=args.evidence,
        count_encounter=args.count_encounter,
    )


def cmd_concept_record(store: Store, args: argparse.Namespace) -> Any:
    return concept_record(
        store,
        store.resolve_book_id(args.book),
        args.concept,
        args.status,
        evidence=args.evidence,
        source_section=args.section,
    )


def cmd_concept_list(store: Store, args: argparse.Namespace) -> Any:
    return concept_list(store, store.resolve_book_id(args.book), limit=args.limit)


def cmd_misconception_add(store: Store, args: argparse.Namespace) -> Any:
    return misconception_add(
        store,
        store.resolve_book_id(args.book),
        args.concept,
        args.misconception,
        correction=args.correction,
        source_section=args.section,
    )


def cmd_misconception_list(store: Store, args: argparse.Namespace) -> Any:
    return misconception_list(store, store.resolve_book_id(args.book), limit=args.limit)


def cmd_card_save(store: Store, args: argparse.Namespace) -> Any:
    return save_card(
        store,
        store.resolve_book_id(args.book),
        args.section,
        _read_content(args),
    )


def cmd_card_get(store: Store, args: argparse.Namespace) -> Any:
    return get_card(store, store.resolve_book_id(args.book), args.section)


def cmd_card_list(store: Store, args: argparse.Namespace) -> Any:
    return list_cards(store, store.resolve_book_id(args.book), limit=args.limit)


def cmd_note_save(store: Store, args: argparse.Namespace) -> Any:
    return save_note(
        store,
        store.resolve_book_id(args.book),
        args.section,
        _read_content(args),
    )


def cmd_note_get(store: Store, args: argparse.Namespace) -> Any:
    return get_note(store, store.resolve_book_id(args.book), args.section)


def cmd_rebind(store: Store, args: argparse.Namespace) -> Any:
    book_id = store.resolve_book_id(args.book)
    manifest = store.load_manifest(book_id)
    target = Path(args.pdf).expanduser().resolve()
    stat = source_stat(target)
    same_hash = None
    if manifest.get("file_hash"):
        same_hash = sha256_file(target) == manifest["file_hash"]
        if not same_hash:
            raise UserError(
                "Replacement PDF hash differs from the registered edition. "
                "Register it as a new book instead of rebinding."
            )
    if stat["file_size"] != manifest.get("file_size") and not same_hash:
        raise UserError("Replacement PDF size differs from the registered file.")
    manifest.update(stat)
    manifest["updated_at"] = utcnow()
    from bt_common import atomic_write_json

    atomic_write_json(store.book_manifest_path(book_id), manifest)
    return {
        "book_id": book_id,
        "source_path": str(target),
        "same_hash": same_hash,
        "note": "Progress and index remain; run validate if the file may have changed.",
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="book_tutor.py",
        description="Local tools for token-efficient study of English textbooks.",
    )
    parser.add_argument("--data-dir", help="BookTutor data directory (default: BOOKTUTOR_HOME or ~/Documents/BookTutor)")
    parser.add_argument("--json", action="store_true", help="JSON output (the default)")
    parser.add_argument("--compact", action="store_true", help="Compact JSON output (the default)")
    parser.add_argument("--pretty", action="store_true", help="Indented JSON for human inspection")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="Check the local environment and data directory")
    sub.add_parser("books", help="List registered books")

    p = sub.add_parser("register", help="Register a local PDF")
    p.add_argument("--pdf", required=True)
    p.add_argument("--book-id")
    p.add_argument("--title")
    p.add_argument("--author")
    p.add_argument("--fast-hash", action="store_true", help="Skip the initial full SHA-256 (size/mtime still checked)")

    p = sub.add_parser("index", help="Build the book index from a printed table of contents")
    p.add_argument("--book", required=True)
    p.add_argument("--toc-pages", help="PDF page numbers of TOC, e.g. 10-16")
    p.add_argument("--body-end-pdf", type=int)
    p.add_argument("--require-high-confidence", action="store_true")

    p = sub.add_parser("validate", help="Validate PDF identity and page mappings")
    p.add_argument("--book", required=True)

    p = sub.add_parser("toc", help="Query a small slice of the table of contents")
    p.add_argument("--book", required=True)
    p.add_argument("--chapter", help="Entry id, e.g. 1 or 1.2; omit for chapter list")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--offset", type=int, default=0)

    p = sub.add_parser("locate", help="Show a few page fields for one TOC entry or PDF page")
    p.add_argument("--book", required=True)
    locator = p.add_mutually_exclusive_group(required=True)
    locator.add_argument("--section", help="TOC entry id, e.g. 1.2")
    locator.add_argument("--pdf-page", type=int)
    p.add_argument("--limit", type=int, default=10)

    p = sub.add_parser("read", help="Read a bounded section or page chunk")
    p.add_argument("--book", required=True)
    pivot = p.add_mutually_exclusive_group(required=True)
    pivot.add_argument("--section")
    pivot.add_argument("--pdf-page", type=int)
    p.add_argument("--start-char", type=int, default=0)
    p.add_argument("--max-chars", type=int, default=3000)
    p.add_argument("--mode", choices=("plain", "layout"), default="plain")
    p.add_argument("--no-mark-shown", action="store_true")

    p = sub.add_parser("page", help="Read a bounded PDF page chunk")
    p.add_argument("--book", required=True)
    p.add_argument("--pdf-page", type=int, required=True)
    p.add_argument("--start-char", type=int, default=0)
    p.add_argument("--max-chars", type=int, default=3000)
    p.add_argument("--mode", choices=("plain", "layout"), default="plain")
    p.add_argument("--no-mark-shown", action="store_true")

    p = sub.add_parser("continue", help="Continue from the saved position (does not save a new position)")
    p.add_argument("--book", required=True)
    p.add_argument("--max-chars", type=int, default=3000)
    p.add_argument("--no-mark-shown", action="store_true")

    p = sub.add_parser("resume", help="Show the small resume summary")
    p.add_argument("--book", required=True)

    p = sub.add_parser("checkpoint", help="Save a precise learning checkpoint")
    p.add_argument("--book", required=True)
    p.add_argument("--input", help="JSON object with checkpoint fields")
    p.add_argument("--section", dest="section_id")
    p.add_argument("--location-type", choices=LOCATION_TYPES)
    p.add_argument("--pdf-page", type=int)
    p.add_argument("--printed-page")
    p.add_argument("--offset", type=int, dest="offset_chars")
    p.add_argument("--anchor-type", choices=ANCHOR_TYPES)
    p.add_argument("--text-anchor")
    p.add_argument("--context-before")
    p.add_argument("--context-after")
    p.add_argument("--text-fingerprint")
    p.add_argument("--anchor-id")
    p.add_argument("--position", choices=POSITIONS)
    p.add_argument("--status")
    p.add_argument("--next-action")
    p.add_argument("--mode", choices=STUDY_MODES)
    p.add_argument("--language-support", choices=SUPPORT_LEVELS)
    p.add_argument("--understood", action="append", help="repeatable; replaces list if supplied")
    p.add_argument("--unresolved", action="append", help="repeatable; replaces list if supplied")

    p = sub.add_parser("push-supplement", help="Push the main position and optionally enter a supplement")
    p.add_argument("--book", required=True)
    p.add_argument("--question", required=True)
    p.add_argument("--section")
    p.add_argument("--pdf-page", type=int)
    p.add_argument("--offset", type=int)
    p = sub.add_parser("pop-supplement", help="Return to the main position")
    p.add_argument("--book", required=True)

    p = sub.add_parser("search", help="Search textbook text locally; returns a few snippets")
    p.add_argument("--book", required=True)
    p.add_argument("--query", required=True)
    p.add_argument("--limit", type=int, default=3)
    p.add_argument("--context-chars", type=int, default=180)

    p = sub.add_parser("render", help="Render one PDF page or clip on demand for visual checking")
    p.add_argument("--book", required=True)
    p.add_argument("--pdf-page", type=int, required=True)
    p.add_argument("--dpi", type=int, default=144)
    p.add_argument("--clip", nargs=4, type=float, metavar=("X0", "Y0", "X1", "Y1"))
    p.add_argument("--output")

    p = sub.add_parser("stats", help="Compact book/data statistics")
    p.add_argument("--book", required=True)

    cache = sub.add_parser("cache", help="Cache status or safe cleanup")
    cache_sub = cache.add_subparsers(dest="cache_command", required=True)
    p = cache_sub.add_parser("status")
    p.add_argument("--book")
    p = cache_sub.add_parser("clean")
    p.add_argument("--book", required=True)
    p.add_argument("--apply", action="store_true", help="Delete only regenerable cache; default is dry-run")

    vocab = sub.add_parser("vocab", help="Shared vocabulary records")
    vs = vocab.add_subparsers(dest="vocab_command", required=True)
    p = vs.add_parser("lookup")
    p.add_argument("--term", required=True)
    p.add_argument("--limit", type=int, default=10)
    p = vs.add_parser("list")
    p.add_argument("--category")
    p.add_argument("--status")
    p.add_argument("--source-book")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--offset", type=int, default=0)
    p = vs.add_parser("add")
    p.add_argument("--term")
    p.add_argument("--category")
    p.add_argument("--status")
    p.add_argument("--domain")
    p.add_argument("--sense")
    p.add_argument("--simple-english")
    p.add_argument("--chinese-hint")
    p.add_argument("--example")
    p.add_argument("--source-book")
    p.add_argument("--source-section")
    p.add_argument("--evidence")
    p.add_argument("--input", help="JSON object with vocabulary fields")
    p.add_argument("--count-encounter", action="store_true")
    p = vs.add_parser("update")
    p.add_argument("--id", type=int, required=True)
    p.add_argument("--status")
    p.add_argument("--evidence")
    p.add_argument("--count-encounter", action="store_true")
    p = vs.add_parser("stats")
    p = vs.add_parser("export")
    p.add_argument("--out", required=True)
    p.add_argument("--format", choices=("json", "csv"), default="json")

    concept = sub.add_parser("concept", help="Per-book concept understanding records")
    cs = concept.add_subparsers(dest="concept_command", required=True)
    p = cs.add_parser("record")
    p.add_argument("--book", required=True)
    p.add_argument("--concept", required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--evidence")
    p.add_argument("--section")
    p = cs.add_parser("list")
    p.add_argument("--book", required=True)
    p.add_argument("--limit", type=int, default=20)

    mistake = sub.add_parser("misconception", help="Record and list misconceptions")
    ms = mistake.add_subparsers(dest="misconception_command", required=True)
    p = ms.add_parser("add")
    p.add_argument("--book", required=True)
    p.add_argument("--concept", required=True)
    p.add_argument("--misconception", required=True)
    p.add_argument("--correction")
    p.add_argument("--section")
    p = ms.add_parser("list")
    p.add_argument("--book", required=True)
    p.add_argument("--limit", type=int, default=10)

    card = sub.add_parser("card", help="Per-section compact study cards")
    cards = card.add_subparsers(dest="card_command", required=True)
    for name in ("save", "get"):
        p = cards.add_parser(name)
        p.add_argument("--book", required=True)
        p.add_argument("--section", required=True)
        if name == "save":
            p.add_argument("--content")
            p.add_argument("--file")
    p = cards.add_parser("list")
    p.add_argument("--book", required=True)
    p.add_argument("--limit", type=int, default=20)

    note = sub.add_parser("note", help="Per-section learner notes")
    ns = note.add_subparsers(dest="note_command", required=True)
    for name in ("save", "get"):
        p = ns.add_parser(name)
        p.add_argument("--book", required=True)
        p.add_argument("--section", required=True)
        if name == "save":
            p.add_argument("--content")
            p.add_argument("--file")

    p = sub.add_parser("rebind", help="Rebind a moved PDF at the same path with the same content hash")
    p.add_argument("--book", required=True)
    p.add_argument("--pdf", required=True)
    return parser


def dispatch(store: Store, args: argparse.Namespace) -> Any:
    simple = {
        "doctor": cmd_doctor,
        "books": cmd_books,
        "register": cmd_register,
        "index": cmd_index,
        "validate": cmd_validate,
        "toc": cmd_toc,
        "locate": cmd_locate,
        "read": cmd_read,
        "page": cmd_page,
        "continue": cmd_continue,
        "resume": cmd_resume,
        "checkpoint": cmd_checkpoint,
        "push-supplement": cmd_push_supplement,
        "pop-supplement": cmd_pop_supplement,
        "search": cmd_search,
        "render": cmd_render,
        "stats": cmd_stats,
        "rebind": cmd_rebind,
    }
    if args.command in simple:
        return simple[args.command](store, args)
    if args.command == "cache":
        return cmd_cache_status(store, args) if args.cache_command == "status" else cmd_cache_clean(store, args)
    if args.command == "vocab":
        return {
            "lookup": cmd_vocab_lookup,
            "list": cmd_vocab_list,
            "add": cmd_vocab_add,
            "update": cmd_vocab_update,
            "stats": lambda s, a: vocab_stats(s),
            "export": lambda s, a: vocab_export(s, a.out, fmt=a.format),
        }[args.vocab_command](store, args)
    if args.command == "concept":
        return (cmd_concept_record if args.concept_command == "record" else cmd_concept_list)(store, args)
    if args.command == "misconception":
        return (cmd_misconception_add if args.misconception_command == "add" else cmd_misconception_list)(store, args)
    if args.command == "card":
        return {"save": cmd_card_save, "get": cmd_card_get, "list": cmd_card_list}[args.card_command](store, args)
    if args.command == "note":
        return (cmd_note_save if args.note_command == "save" else cmd_note_get)(store, args)
    raise UserError(f"Unknown command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        store = get_store(args.data_dir)
        store.init()
        ensure_learner_documents(store)
        result = dispatch(store, args)
        _print(result, pretty=args.pretty)
        return 0
    except UserError as exc:
        sys.stderr.write(compact_json({"error": str(exc)}) + "\n")
        return 2
    except Exception as exc:  # Keep default stderr concise, preserve optional diagnostics.
        if os.environ.get("BOOKTUTOR_DEBUG"):
            traceback.print_exc()
        else:
            sys.stderr.write(
                compact_json({"error": f"{type(exc).__name__}: {exc}", "hint": "Set BOOKTUTOR_DEBUG=1 for traceback."}) + "\n"
            )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
