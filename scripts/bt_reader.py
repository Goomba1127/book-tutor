"""Bounded, cached reading and local search over an indexed textbook."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import unicodedata
from collections import defaultdict
from pathlib import Path
from typing import Any

from bt_common import (
    Store,
    UserError,
    atomic_write_text,
    collapse_ws,
    read_json,
    source_changed,
    utcnow,
)
from bt_index import printed_label_for_pdf
from bt_pdf import PDFDocument, strip_running_lines
from bt_recovery import anchor_spans, recover_position

MAX_READ_CHARS = 20000


def _entry_map(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["id"]: entry for entry in manifest.get("entries", [])}


def _epoch(manifest: dict[str, Any]) -> str:
    # Bump the reader epoch when the canonical section-text layout changes.
    raw = f"reader-v4|{manifest.get('indexed_at', '')}|{manifest.get('updated_at', '')}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def _safe_token(section_id: str) -> str:
    token = re.sub(r"[^A-Za-z0-9_.-]+", "_", section_id)
    if not token or token in (".", ".."):
        raise UserError("Invalid section id.")
    return token


def _source_or_raise(manifest: dict[str, Any]) -> None:
    changed = source_changed(manifest)
    if changed:
        raise UserError(changed)


def _page_marker(pdf_page: int, printed: str | None) -> str:
    return f"===== PDF p. {pdf_page} | printed p. {printed or 'unlabeled'} ====="


def _find_anchor(text: str, anchor: str, start: int = 0) -> int:
    """Prefer a whole-line title occurrence; fall back to the plain text."""
    if not anchor:
        return -1
    pattern = re.compile(r"^\s*" + re.escape(anchor) + r"\s*$", re.M)
    match = pattern.search(text, start)
    if match:
        return match.start()
    return text.find(anchor, start)


def _find_heading(text: str, entry: dict[str, Any], start: int = 0) -> int:
    """Locate an entry title as a line, tolerating missing heading whitespace.

    A broad number search would mistake ``Theorem 1.2`` or ``Equation (1.2)``
    for a heading.  This pattern needs both the section id and its full title.
    """
    section_id = str(entry.get("id") or "")
    title = str(entry.get("title") or "").strip()
    if section_id and title:
        title_pattern = r"\s+".join(re.escape(part) for part in title.split())
        pattern = re.compile(
            r"^[ \t]*" + re.escape(section_id) + r"[ \t]*" + title_pattern + r"[ \t]*$",
            re.MULTILINE,
        )
        match = pattern.search(text, start)
        if match:
            return match.start()
    anchor = str(entry.get("start_anchor") or "")
    if anchor:
        match = re.search(
            r"^\s*" + re.escape(anchor) + r"\s*$", text[start:], re.MULTILINE
        )
        if match:
            return start + match.start()
    return -1


def _refine_section_text(
    manifest: dict[str, Any], entry: dict[str, Any], text: str
) -> str:
    """Trim page-level edges toward real title anchors, without claiming precision.

    TOC page bounds are coarse. In particular the first section of a chapter can
    share its opening page with a chapter introduction. Starting a section read
    at the chapter opening would teach the wrong topic. We only trim when the
    verified title anchor is actually present; otherwise retain the page range.
    """
    entries = manifest.get("entries", [])
    start = 0
    start_marker = ""
    found = _find_heading(text, entry, 0)
    if found >= 0:
        previous_marker = text.rfind("===== PDF p.", 0, found)
        if previous_marker >= 0:
            marker_end = text.find("\n", previous_marker)
            start_marker = text[previous_marker:marker_end]
        start = found
    # A leaf section may end mid-page where the next section begins. Keep a
    # whole chapter intact (it has children); trim only leaf sections.
    has_children = any(e.get("parent_id") == entry.get("id") for e in entries)
    if entry.get("type") == "section" and not has_children:
        index = next(
            (i for i, e in enumerate(entries) if e.get("id") == entry.get("id")), None
        )
        if index is not None:
            for later in entries[index + 1 :]:
                next_at = _find_heading(text, later, start + 1)
                if next_at >= 0 and next_at > start:
                    text = text[:next_at].rstrip() + "\n"
                    break
    body = text[start:].lstrip("\n").strip()
    if start_marker:
        body = start_marker + "\n" + body
    return body + "\n"


def section_cache_path(store: Store, manifest: dict[str, Any], section_id: str) -> Path:
    return (
        store.book_dir(manifest["book_id"])
        / "cache"
        / "sections"
        / _epoch(manifest)
        / f"{_safe_token(section_id)}.txt"
    )


def _build_section_text(
    manifest: dict[str, Any], entry: dict[str, Any], doc: PDFDocument
) -> str:
    first = entry.get("pdf_page_start")
    last = entry.get("pdf_page_end")
    if not isinstance(first, int) or not isinstance(last, int):
        raise UserError(f"Section {entry['id']} has no verified PDF page range.")
    if last < first:
        last = first
    blocks: list[str] = []
    for pdf_page in range(first, last + 1):
        raw = doc.text(pdf_page, "plain")
        printed = printed_label_for_pdf(manifest, pdf_page)
        cleaned = strip_running_lines(raw, printed).strip()
        blocks.append(_page_marker(pdf_page, printed) + "\n" + cleaned)
    text = "\n\n".join(blocks).strip() + "\n"
    return _refine_section_text(manifest, entry, text)


def get_section_text(
    store: Store, book_id: str, section_id: str
) -> tuple[dict[str, Any], dict[str, Any], str]:
    manifest = store.load_manifest(book_id)
    _source_or_raise(manifest)
    entry = _entry_map(manifest).get(section_id)
    if entry is None:
        raise UserError(f"Unknown section id: {section_id}")
    cache = section_cache_path(store, manifest, section_id)
    if not cache.exists():
        with PDFDocument(manifest["source_path"]) as doc:
            text = _build_section_text(manifest, entry, doc)
        atomic_write_text(cache, text)
    else:
        text = cache.read_text(encoding="utf-8")
    return manifest, entry, text


def _marker_positions(text: str) -> list[tuple[int, int, str | None]]:
    positions: list[tuple[int, int, str | None]] = []
    pattern = re.compile(r"^===== PDF p\. (\d+) \| printed p\. ([^\n]+) =====$", re.M)
    for match in pattern.finditer(text):
        printed = match.group(2)
        positions.append(
            (
                match.start(),
                int(match.group(1)),
                None if printed == "unlabeled" else printed,
            )
        )
    return positions


def _location_at(
    markers: list[tuple[int, int, str | None]], start_char: int
) -> tuple[int | None, str | None]:
    page = None
    printed = None
    for position, marker_page, marker_printed in markers:
        if position <= start_char:
            page, printed = marker_page, marker_printed
        else:
            break
    return page, printed


def _read_limit(value: int | None) -> int:
    if value is None:
        return 3000
    try:
        value = int(value)
    except (TypeError, ValueError) as exc:
        raise UserError("max_chars must be an integer.") from exc
    if value < 1 or value > MAX_READ_CHARS:
        raise UserError(f"max_chars must be between 1 and {MAX_READ_CHARS}.")
    return value


_STRUCTURE_RE = re.compile(
    r"^[ \t]*(?:Definition|Theorem|Lemma|Corollary|Proposition|Example|Remark|"
    r"Proof|Exercise|Algorithm|Figure|Equation)\b",
    re.MULTILINE,
)
_PARAGRAPH_RE = re.compile(r"[ \t]*\n[ \t]*\n+")
_ABBREVIATIONS = (
    "e.g.", "i.e.", "etc.", "vs.", "cf.", "fig.", "figs.", "eq.", "eqs.",
    "al.", "approx.", "no.", "vol.", "ch.", "pp.", "ed.", "eds.", "st.",
    "dr.", "mr.", "mrs.", "ms.", "prof.",
)


def _sentence_boundaries(text: str, start: int, end: int) -> list[int]:
    """Return safe sentence-end positions in [start, end).

    Periods in common abbreviations and ellipses are not boundaries. Decimal
    points are already excluded because they are followed by a digit, not
    whitespace.
    """
    boundaries: list[int] = []
    for match in re.finditer(r"[.!?][\"')\]]*(?=\s)", text[start:end]):
        punctuation = start + match.start()
        if text[punctuation] == ".":
            # A mathematical ellipsis such as "A1, A2, . . ." has spaced
            # periods; none of them ends a sentence. Be conservative even at
            # its last dot: a missed boundary is cheaper than a false claim.
            nearby = text[max(start, punctuation - 6):min(end, punctuation + 7)]
            if re.search(r"(?:\.\s*){3}", nearby):
                continue
            prefix = text[: punctuation + 1].casefold()
            if any(prefix.endswith(abbreviation) for abbreviation in _ABBREVIATIONS):
                continue
        boundaries.append(start + match.end())
    return boundaries


def _choose_boundary(text: str, start: int, hard_end: int, total: int) -> tuple[int, str]:
    """Choose a deterministic boundary no farther than the hard limit."""
    if hard_end >= total:
        return total, "end"
    # Prefer the latter part of the allowed window; short chunks are expensive.
    minimum = min(hard_end, start + max(1, int((hard_end - start) * 0.55)))
    structural = [
        match.start()
        for match in _STRUCTURE_RE.finditer(text, minimum, hard_end)
        if start < match.start() <= hard_end
    ]
    if structural:
        return max(structural), "structure"
    paragraphs = [
        minimum + match.end()
        for match in _PARAGRAPH_RE.finditer(text[minimum:hard_end])
        if start < minimum + match.end() <= hard_end
    ]
    if paragraphs:
        return max(paragraphs), "paragraph"
    sentences = [
        position
        for position in _sentence_boundaries(text, minimum, hard_end)
        if start < position <= hard_end
    ]
    if sentences:
        return max(sentences), "sentence"
    newline = text.rfind("\n", minimum, hard_end)
    if newline >= start and newline + 1 <= hard_end:
        return newline + 1, "line"
    word_matches = list(re.finditer(r"\s+", text[minimum:hard_end]))
    if word_matches:
        position = minimum + word_matches[-1].end()
        if position > start:
            return position, "word"
    return hard_end, "hard_limit"


def _chunk(
    text: str,
    *,
    start_char: int,
    max_chars: int,
    markers: list[tuple[int, int, str | None]] | None = None,
) -> dict[str, Any]:
    if start_char < 0:
        raise UserError("start_char cannot be negative.")
    total = len(text)
    if start_char >= total:
        return {
            "text": "",
            "start_char": start_char,
            "end_char": start_char,
            "next_start_char": None,
            "total_chars": total,
            "has_more": False,
            "at_end": True,
            "boundary_type": "end",
        }
    hard_end = min(total, start_char + max_chars)
    end, boundary_type = _choose_boundary(text, start_char, hard_end, total)
    result: dict[str, Any] = {
        "text": text[start_char:end],
        "start_char": start_char,
        "end_char": end,
        "next_start_char": end if end < total else None,
        "total_chars": total,
        "has_more": end < total,
        "at_end": end >= total,
        "boundary_type": boundary_type,
    }
    if boundary_type not in ("end", "structure"):
        inside_structure = bool(_STRUCTURE_RE.search(text[start_char:end]))
        if inside_structure:
            result["partial_structure"] = True
    if markers is not None:
        page, printed = _location_at(markers, start_char)
        result["chunk_pdf_page"] = page
        result["chunk_printed_page"] = printed
    return result


def read_section(
    store: Store,
    book_id: str,
    section_id: str,
    *,
    start_char: int = 0,
    max_chars: int = 3000,
) -> dict[str, Any]:
    max_chars = _read_limit(max_chars)
    try:
        start_char = int(start_char)
    except (TypeError, ValueError) as exc:
        raise UserError("start_char must be an integer.") from exc
    manifest, entry, text = get_section_text(store, book_id, section_id)
    markers = _marker_positions(text)
    chunk = _chunk(text, start_char=start_char, max_chars=max_chars, markers=markers)
    heading = _find_heading(text, entry, 0)
    heading_precision = heading >= 0 and sum(
        1 for line in text[:heading].splitlines() if line.strip()
    ) <= 1
    return {
        "book_id": book_id,
        "location_type": "section",
        "section_id": section_id,
        "section_title": entry.get("title"),
        "section_type": entry.get("type"),
        "printed_page_start": entry.get("printed_page_start"),
        "pdf_page_start": entry.get("pdf_page_start"),
        **chunk,
        "boundary_precision": "heading" if heading_precision else "page",
        "boundary": (
            "heading-trimmed; adjacent page-edge text may remain"
            if heading_precision
            else "page-level range; edge pages may include neighboring sections"
        ),
        "source_note": "Inline markers show PDF/printed pages; text only.",
    }


def _page_cache_path(
    store: Store, book_id: str, pdf_page: int, mode: str = "plain"
) -> Path:
    return (
        store.book_dir(book_id)
        / "cache"
        / "pages"
        / mode
        / f"pdf-{int(pdf_page):04d}.txt"
    )


def get_page_text(
    store: Store, book_id: str, pdf_page: int, *, mode: str = "plain"
) -> tuple[dict[str, Any], str]:
    manifest = store.load_manifest(book_id)
    _source_or_raise(manifest)
    if mode not in ("plain", "layout"):
        raise UserError("mode must be plain or layout.")
    page = int(pdf_page)
    if not 1 <= page <= manifest["page_count"]:
        raise UserError(f"PDF page out of range: 1–{manifest['page_count']}")
    path = _page_cache_path(store, book_id, page, mode)
    if not path.exists():
        with PDFDocument(manifest["source_path"]) as doc:
            raw = doc.text(page, mode)
        printed = printed_label_for_pdf(manifest, page)
        cleaned = strip_running_lines(raw, printed).strip()
        atomic_write_text(path, cleaned + "\n")
    text = path.read_text(encoding="utf-8")
    return manifest, text


def read_page(
    store: Store,
    book_id: str,
    pdf_page: int,
    *,
    start_char: int = 0,
    max_chars: int = 3000,
    mode: str = "plain",
) -> dict[str, Any]:
    max_chars = _read_limit(max_chars)
    try:
        start_char = int(start_char)
    except (TypeError, ValueError) as exc:
        raise UserError("start_char must be an integer.") from exc
    manifest, text = get_page_text(store, book_id, pdf_page, mode=mode)
    chunk = _chunk(text, start_char=start_char, max_chars=max_chars)
    return {
        "book_id": book_id,
        "location_type": "page",
        "pdf_page": int(pdf_page),
        "printed_page": printed_label_for_pdf(manifest, int(pdf_page)),
        **chunk,
        "text_mode": mode,
        "note": "Text only; render to inspect math or graphics.",
    }


def next_leaf_after(manifest: dict[str, Any], section_id: str) -> str | None:
    entries = manifest.get("entries", [])
    index = next((i for i, e in enumerate(entries) if e["id"] == section_id), None)
    if index is None:
        return None
    # Prefer the next leaf section; a chapter id is a container, not a reading
    # unit to restart after its full text has been shown.
    parent_ids = {e.get("parent_id") for e in entries if e.get("parent_id")}
    covered = {section_id}
    for entry in entries[index + 1 :]:
        if entry.get("parent_id") in covered:
            covered.add(entry["id"])
            continue
        if entry.get("type") == "part" or entry.get("id") in parent_ids:
            continue
        if entry.get("pdf_page_start") is not None:
            return entry["id"]
    return None


def continue_reading(
    store: Store, book_id: str, *, max_chars: int = 3000
) -> dict[str, Any]:
    from bt_state import load_state

    manifest = store.load_manifest(book_id)
    state = load_state(store, book_id)
    current = state.get("current", {})
    section_id = current.get("section_id")
    offset = int(current.get("offset_chars") or 0)
    kind = current.get("location_type") or (
        "page" if section_id is None and current.get("pdf_page") is not None else "section"
    )
    if kind == "page":
        page = current.get("pdf_page")
        if not isinstance(page, int) or not 1 <= page <= manifest["page_count"]:
            raise UserError(f"Saved page-mode checkpoint has invalid pdf_page: {page!r}")
        if offset < 0:
            raise UserError("Saved offset_chars cannot be negative.")
        _, page_text = get_page_text(store, book_id, page)
        recovery: dict[str, Any] | None = None
        if current.get("cursor_anchor") or str(current.get("text_anchor") or "").strip():
            recovery = recover_position(page_text, current, kind="page")
            if recovery.get("needs_confirmation") or recovery.get("recovery_status") not in (
                "exact",
                "relocated",
            ):
                return {
                    "book_id": book_id,
                    "location_type": "page",
                    "pdf_page": page,
                    "resumed_from_checkpoint": True,
                    **recovery,
                }
            offset = int(recovery["offset_chars"])
        if offset > len(page_text):
            raise UserError(
                f"Saved offset {offset} is beyond PDF page {page} ({len(page_text)} chars); "
                "the checkpoint was not changed. Save the position again."
            )
        if offset == len(page_text):
            if page < manifest["page_count"]:
                page += 1
                offset = 0
            else:
                result = read_page(
                    store, book_id, page, start_char=offset, max_chars=max_chars
                )
                result["resumed_from_checkpoint"] = True
                result["book_completed"] = True
                if recovery is not None:
                    result.update(recovery)
                return result
        result = read_page(store, book_id, page, start_char=offset, max_chars=max_chars)
        result["resumed_from_checkpoint"] = True
        if recovery is not None:
            result.update(recovery)
        return result
    if not section_id:
        first = next(
            (e for e in manifest.get("entries", []) if e.get("type") == "chapter"),
            None,
        )
        if first is None:
            raise UserError("No chapter entry is available. Check the index.")
        section_id = first["id"]
        offset = 0
    _, entry, text = get_section_text(store, book_id, section_id)
    if offset < 0:
        raise UserError("Saved offset_chars cannot be negative.")
    recovery = None
    if current.get("cursor_anchor") or str(current.get("text_anchor") or "").strip():
        recovery = recover_position(text, current, kind="section")
        if recovery.get("needs_confirmation") or recovery.get("recovery_status") not in (
            "exact",
            "relocated",
        ):
            return {
                "book_id": book_id,
                "location_type": "section",
                "section_id": section_id,
                "resumed_from_checkpoint": True,
                **recovery,
            }
        offset = int(recovery["offset_chars"])
    if offset > len(text):
        raise UserError("Section offset exceeds text length. Confirm the checkpoint before continuing.")
    if offset == len(text):
        next_id = next_leaf_after(manifest, section_id)
        if next_id is None:
            result = read_section(
                store, book_id, section_id, start_char=offset, max_chars=max_chars
            )
            result["resumed_from_checkpoint"] = True
            result["book_completed"] = True
            if recovery is not None:
                result.update(recovery)
            return result
        else:
            section_id = next_id
            offset = 0
    result = read_section(store, book_id, section_id, start_char=offset, max_chars=max_chars)
    result["resumed_from_checkpoint"] = True
    if recovery is not None:
        result.update(recovery)
    return result


def anchor_context(
    store: Store, book_id: str, current: dict[str, Any]
) -> dict[str, str]:
    """Validate a new position before commit and capture local recovery evidence."""
    anchor = str(current.get("text_anchor") or "")
    kind = current.get("location_type") or (
        "page" if current.get("section_id") is None else "section"
    )
    if kind == "page" and current.get("pdf_page"):
        _, text = get_page_text(store, book_id, int(current["pdf_page"]))
    elif current.get("section_id"):
        _, _, text = get_section_text(store, book_id, str(current["section_id"]))
    else:
        return {}
    offset = int(current.get("offset_chars") or 0)
    if not 0 <= offset <= len(text):
        raise UserError(f"offset_chars must be within 0..{len(text)} for this {kind}.")
    fingerprint = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    if not anchor.strip():
        return {"text_fingerprint": fingerprint, "cursor_anchor": "local",
                "context_before": text[max(0, offset - 48):offset],
                "context_after": text[offset:offset + 48]}
    spans = anchor_spans(text, anchor)
    edge = 1 if current.get("position") == "after" else 0
    matches = [span for span in spans if span[edge] == offset]
    if len(spans) != 1 and len(matches) != 1:
        return {"text_fingerprint": fingerprint}
    start, end = (matches or spans)[0]
    before = text[max(0, start - 96) : start].strip()
    after = text[end : end + 96].strip()
    return {
        "context_before": before[-96:],
        "context_after": after[:96],
        "text_fingerprint": fingerprint,
    }


def _search_cache_path(store: Store, manifest: dict[str, Any]) -> Path:
    return (
        store.book_dir(manifest["book_id"])
        / "cache"
        / "search"
        / _epoch(manifest)
        / "pages.jsonl"
    )


def _build_search_cache(store: Store, manifest: dict[str, Any]) -> None:
    target = _search_cache_path(store, manifest)
    target.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    with PDFDocument(manifest["source_path"]) as doc:
        for page in range(1, manifest["page_count"] + 1):
            text = collapse_ws(doc.text(page, "plain"))
            row = {
                "p": page,
                "h": printed_label_for_pdf(manifest, page),
                "t": text,
            }
            lines.append(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    atomic_write_text(target, "\n".join(lines) + "\n")


def _best_entry_for_page(manifest: dict[str, Any], pdf_page: int) -> str | None:
    candidates = [
        entry
        for entry in manifest.get("entries", [])
        if entry.get("type") != "part"
        and isinstance(entry.get("pdf_page_start"), int)
        and isinstance(entry.get("pdf_page_end"), int)
        and entry["pdf_page_start"] <= pdf_page <= entry["pdf_page_end"]
    ]
    if not candidates:
        return None
    # The deepest, then most specific page range entry.
    best = max(
        candidates,
        key=lambda e: (int(e.get("level", 0)), -(e["pdf_page_end"] - e["pdf_page_start"])),
    )
    return best["id"]


def search_book(
    store: Store,
    book_id: str,
    query: str,
    *,
    limit: int = 3,
    context_chars: int = 180,
) -> dict[str, Any]:
    query = collapse_ws(query).strip()
    if not query:
        raise UserError("Search query is empty.")
    if len(query) > 160:
        raise UserError("Keep the search query under 160 characters.")
    limit = max(1, min(int(limit), 10))
    context_chars = max(40, min(int(context_chars), 500))
    manifest = store.load_manifest(book_id)
    _source_or_raise(manifest)
    cache = _search_cache_path(store, manifest)
    if not cache.exists():
        _build_search_cache(store, manifest)
    needle = query.casefold()
    toc_pages = {int(page) for page in manifest.get("toc_pages", []) if str(page).isdigit()}
    results: list[dict[str, Any]] = []
    total_matches = 0
    with cache.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            if total_matches >= limit:
                break
            try:
                row = json.loads(raw_line)
            except json.JSONDecodeError:
                continue
            if int(row.get("p", 0)) in toc_pages:
                continue  # The printed table of contents is queried with `toc`.
            text = str(row.get("t", ""))
            folded = text.casefold()
            begin = 0
            while len(results) < limit:
                at = folded.find(needle, begin)
                if at < 0:
                    break
                total_matches += 1
                left = max(0, at - context_chars)
                right = min(len(text), at + len(needle) + context_chars)
                snippet = text[left:right].strip()
                results.append(
                    {
                        "pdf_page": row.get("p"),
                        "printed_page": row.get("h"),
                        "section_id": _best_entry_for_page(manifest, int(row.get("p"))),
                        "match": text[at : at + len(needle)],
                        "snippet": ("…" if left > 0 else "")
                        + snippet
                        + ("…" if right < len(text) else ""),
                    }
                )
                begin = at + len(needle)
    return {
        "book_id": book_id,
        "query": query,
        "limit": limit,
        "results": results,
        "returned": len(results),
        "truncated_at_limit": total_matches >= limit,
        "toc_pages_excluded": sorted(toc_pages),
        "note": "Snippets are whitespace-normalized page text; verify math or symbols visually when needed.",
    }


def render_cache(
    store: Store,
    book_id: str,
    pdf_page: int,
    *,
    dpi: int = 144,
    clip: tuple[float, float, float, float] | None = None,
    output: str | None = None,
) -> dict[str, Any]:
    manifest = store.load_manifest(book_id)
    _source_or_raise(manifest)
    page = int(pdf_page)
    if not 1 <= page <= manifest["page_count"]:
        raise UserError(f"PDF page out of range: 1–{manifest['page_count']}")
    if output:
        target = Path(output).expanduser().resolve()
        cached = False
    else:
        # Keep image caches small and disposable; never pre-render a book.
        suffix = ""
        if clip is not None:
            suffix = "-clip-" + hashlib.sha1(
                ",".join(f"{float(v):.2f}" for v in clip).encode()
            ).hexdigest()[:8]
        target = (
            store.book_dir(book_id)
            / "cache"
            / "renders"
            / f"pdf-{page:04d}-dpi{dpi}{suffix}.png"
        )
        cached = target.exists()
    if cached:
        return {
            "pdf_page": page,
            "printed_page": printed_label_for_pdf(manifest, page),
            "path": str(target),
            "cached": True,
        }
    with PDFDocument(manifest["source_path"]) as doc:
        info = doc.render(page, target, dpi=dpi, clip=clip)
    return {
        **info,
        "printed_page": printed_label_for_pdf(manifest, page),
        "cached": False,
    }


def cache_stats(store: Store, book_id: str | None = None) -> dict[str, Any]:
    roots: list[Path]
    if book_id:
        roots = [store.book_dir(book_id) / "cache"]
    else:
        roots = [p / "cache" for p in store.books_dir.iterdir() if p.is_dir()] if store.books_dir.exists() else []
    groups: dict[str, dict[str, int]] = defaultdict(lambda: {"files": 0, "bytes": 0})
    for root in roots:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.is_file():
                relative = path.relative_to(root)
                group = relative.parts[0] if relative.parts else "other"
                groups[group]["files"] += 1
                groups[group]["bytes"] += path.stat().st_size
    total = sum(group["bytes"] for group in groups.values())
    return {
        "book_id": book_id,
        "cache_directories": dict(sorted(groups.items())),
        "total_files": sum(group["files"] for group in groups.values()),
        "total_bytes": total,
        "disposable": True,
    }


def clean_cache(store: Store, book_id: str, *, dry_run: bool = True) -> dict[str, Any]:
    book_dir = store.book_dir(book_id).resolve()
    cache_dir = (book_dir / "cache").resolve()
    # Defensive containment check before any delete.
    if cache_dir.parent != book_dir or cache_dir.name != "cache":
        raise UserError("Refusing to clean an unexpected path.")
    files = [p for p in cache_dir.rglob("*") if p.is_file()] if cache_dir.exists() else []
    bytes_total = sum(p.stat().st_size for p in files)
    if not dry_run:
        for name in ("pages", "sections", "search", "renders"):
            target = cache_dir / name
            if target.exists():
                shutil.rmtree(target)
        # Remove now-empty version directories where possible.
        for child in cache_dir.iterdir() if cache_dir.exists() else []:
            if child.is_dir():
                try:
                    child.rmdir()
                except OSError:
                    pass
    return {
        "book_id": book_id,
        "dry_run": dry_run,
        "files_removed" if not dry_run else "files_to_remove": len(files),
        "bytes": bytes_total,
        "cache_dir": str(cache_dir),
        "note": "Only regenerable cache is touched; state, cards, vocabulary and the PDF remain.",
    }
