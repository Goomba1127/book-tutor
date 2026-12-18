"""Deterministic local recovery of a saved text position.

The saved character offset is the primary cursor.  A short literal text anchor
can relocate it after harmless re-extraction changes.  This module deliberately
uses only the standard library and never asks a model to guess a position.
"""

from __future__ import annotations

import hashlib
import unicodedata
from typing import Any

_PAGE_MARKER = "===== PDF p."


def _normalized(text: str) -> tuple[str, list[int]]:
    """Case-fold/NFKC text and map every normalized character to its source."""
    output: list[str] = []
    source_index: list[int] = []
    for index, char in enumerate(text):
        expanded = unicodedata.normalize("NFKC", char).casefold()
        for part in expanded:
            if part.isspace():
                if output and output[-1] != " ":
                    output.append(" ")
                    source_index.append(index)
            else:
                output.append(part)
                source_index.append(index)
    return "".join(output), source_index


def _normalized_text(text: str) -> str:
    return _normalized(text)[0]


def _spans(text: str, anchor: str) -> list[tuple[int, int]]:
    folded, index_map = _normalized(text)
    needle = _normalized_text(anchor).strip()
    if not needle:
        return []
    spans: list[tuple[int, int]] = []
    cursor = 0
    while True:
        found = folded.find(needle, cursor)
        if found < 0:
            break
        end_index = found + len(needle) - 1
        spans.append((index_map[found], index_map[end_index] + 1))
        cursor = found + 1
    return spans


def _marker_at(text: str, index: int) -> int | None:
    """Return the end of one inline page marker beginning at index."""
    if not text.startswith(_PAGE_MARKER, index):
        return None
    newline = text.find("\n", index)
    if newline < 0:
        return None
    line = text[index:newline]
    if " | printed p. " not in line or not line.endswith(" ====="):
        return None
    return newline + 1


def _skip_separators(text: str, index: int) -> int:
    """Advance over whitespace, page markers and the book's separator glyph."""
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        if text[index] == "■":
            index += 1
            continue
        marker_end = _marker_at(text, index)
        if marker_end is not None:
            index = marker_end
            continue
        break
    return index


def _separator_only(fragment: str) -> bool:
    """Whether a gap is layout only (not words from the textbook)."""
    index = 0
    while index < len(fragment):
        if fragment[index].isspace() or fragment[index] == "■":
            index += 1
            continue
        marker_end = _marker_at(fragment, index)
        if marker_end is not None:
            index = marker_end
            continue
        return False
    return True


def _candidate_offset(text: str, start: int, end: int, relation: str) -> int:
    if relation == "after":
        return _skip_separators(text, end)
    return start


def _context_matches(
    text: str,
    start: int,
    end: int,
    position: dict[str, Any],
) -> bool:
    before = _normalized_text(str(position.get("context_before") or "")).strip()
    after = _normalized_text(str(position.get("context_after") or "")).strip()
    if before:
        # Context is optional and may include the page marker; compare a window.
        left = _normalized_text(text[max(0, start - max(80, len(before) * 3)) : start]).rstrip()
        if not left.endswith(before):
            return False
    if after:
        right = _normalized_text(text[end : end + max(80, len(after) * 3)]).lstrip()
        if not right.startswith(after):
            return False
    return True


def recover_position(
    text: str,
    position: dict[str, Any],
    *,
    kind: str = "section",
) -> dict[str, Any]:
    """Check or relocate a saved cursor, without modifying persistent state.

    Returns a compact result.  ``exact`` and ``relocated`` are safe to read.
    ``ambiguous``/``uncertain`` includes ``needs_confirmation`` and no cursor
    should be advanced automatically.
    """
    total = len(text)
    try:
        saved_offset = int(position.get("offset_chars") or 0)
    except (TypeError, ValueError):
        saved_offset = -1
    anchor = str(position.get("text_anchor") or "")
    relation = str(position.get("position") or "at")
    has_anchor = bool(anchor.strip())

    def uncertain(status: str, reason: str, **extra: Any) -> dict[str, Any]:
        return {
            "recovery_method": "none",
            "recovery_status": status,
            "recovery_reason": reason,
            "needs_confirmation": True,
            **extra,
        }

    fingerprint = position.get("text_fingerprint")
    unchanged = bool(fingerprint) and fingerprint == hashlib.sha256(text.encode()).hexdigest()[:16]
    if position.get("cursor_anchor") == "local" and not has_anchor:
        if unchanged and 0 <= saved_offset <= total:
            return dict(offset_chars=saved_offset, recovery_method="offset",
                        recovery_status="exact", needs_confirmation=False)
        left = position.get("context_before") or ""
        right = position.get("context_after") or ""
        window = left + right
        start = text.find(window)
        if not window or start < 0 or text.find(window, start + 1) >= 0:
            return uncertain("ambiguous", "Local cursor context missing or repeated")
        return dict(offset_chars=start + len(left), recovery_method="context",
                    recovery_status="relocated", needs_confirmation=False)

    if not has_anchor:
        if 0 <= saved_offset <= total:
            return {
                "offset_chars": saved_offset,
                "recovery_method": "offset",
                "recovery_status": "exact",
                "needs_confirmation": False,
            }
        return uncertain("invalid_offset", f"saved offset {saved_offset} is outside 0..{total}")

    spans = _spans(text, anchor)
    if not spans:
        return uncertain("ambiguous", "saved text_anchor was not found")

    if len(spans) > 1:
        if position.get("context_before") or position.get("context_after"):
            spans = [(a, b) for a, b in spans if _context_matches(text, a, b, position)]
        if len(spans) != 1:
            return uncertain("ambiguous", "Repeated anchor lacks unique context",
                             candidate_count=len(spans))
    exact_priority = []
    for start, end in spans:
        if relation == "after":
            if end <= saved_offset <= total and _separator_only(text[end:saved_offset]):
                exact_priority.append(saved_offset)
        else:
            if 0 <= saved_offset <= start and _separator_only(text[saved_offset:start]):
                exact_priority.append(saved_offset)
    if exact_priority:
        return {
            "offset_chars": exact_priority[0],
            "recovery_method": "offset",
            "recovery_status": "exact",
            "needs_confirmation": False,
        }

    start, end = spans[0]
    return dict(offset_chars=_candidate_offset(text, start, end, relation),
                recovery_method="text_anchor", recovery_status="relocated",
                needs_confirmation=False)


def anchor_spans(text: str, anchor: str) -> list[tuple[int, int]]:
    """Public, read-only helper used by checkpoint context capture/tests."""
    return _spans(text, anchor)
