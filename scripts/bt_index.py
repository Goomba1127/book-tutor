"""Portable textbook registration metadata and TOC/page mapping.

No chapter names, page offsets, or book structure are hard-coded here.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Any

from bt_common import (
    SCHEMA_VERSION,
    Store,
    UserError,
    atomic_write_json,
    atomic_write_text,
    key_text,
    sha256_file,
    slugify,
    source_stat,
    utcnow,
)
from bt_pdf import PDFDocument, detect_printed_page, normalize_toc_line

ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
LEADER_RE = re.compile(
    r"^(?P<number>\d+(?:\.\d+){1,4})\s*(?P<title>.+?)\s*"
    r"(?:\.\s*){2,}\s*(?P<page>\d{1,3})\s*$"
)
CHAPTER_RE = re.compile(r"^(?P<number>\d+)\s+(?P<title>.+?)\s+(?P<page>\d{1,3})\s*$")
PART_RE = re.compile(r"^(?:Part\s+)?(?P<roman>[IVXLCDM]+)\s+(?P<title>\S.+?)\s*$")


def roman_to_int(value: str) -> int:
    value = value.strip().lower()
    if not value or any(char not in ROMAN_VALUES for char in value):
        raise ValueError("not a Roman numeral")
    total = 0
    previous = 0
    for char in reversed(value):
        current = ROMAN_VALUES[char]
        if current < previous:
            total -= current
        else:
            total += current
            previous = current
    return total


def int_to_roman(value: int) -> str:
    if value <= 0:
        raise ValueError("Roman numerals need a positive integer")
    pairs = (
        (1000, "m"),
        (900, "cm"),
        (500, "d"),
        (400, "cd"),
        (100, "c"),
        (90, "xc"),
        (50, "l"),
        (40, "xl"),
        (10, "x"),
        (9, "ix"),
        (5, "v"),
        (4, "iv"),
        (1, "i"),
    )
    out: list[str] = []
    for amount, numeral in pairs:
        while value >= amount:
            out.append(numeral)
            value -= amount
    return "".join(out)


def parse_page_spec(spec: str, page_count: int | None = None) -> list[int]:
    pages: set[int] = set()
    for token in spec.replace(" ", "").split(","):
        if not token:
            continue
        match = re.fullmatch(r"(\d+)(?:-(\d+))?", token)
        if not match:
            raise UserError(f"Invalid page range: {token!r}. Use forms such as 10-16,20.")
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if start > end:
            raise UserError(f"Page range starts after it ends: {token}")
        pages.update(range(start, end + 1))
    if not pages:
        raise UserError("No pages were selected.")
    if page_count is not None and (min(pages) < 1 or max(pages) > page_count):
        raise UserError(f"Page selection is outside 1–{page_count}.")
    return sorted(pages)


def _headerish(line: str) -> bool:
    short = re.sub(r"\s+", " ", normalize_toc_line(line)).strip()
    return (
        not short
        or bool(re.fullmatch(r"(?i)this is page(?:\s+\S+)?", short))
        or bool(re.fullmatch(r"(?i)printer:\s*opaque this", short))
        or bool(re.fullmatch(r"(?i)contents(?:\s+[ivxlcdm]+)?", short))
        or bool(re.fullmatch(r"(?i)[ivxlcdm]+\s+contents", short))
    )


def parse_toc_lines(pages: list[tuple[int, str]]) -> dict[str, Any]:
    """Parse a printed TOC without assuming a particular page offset."""
    parsed: list[dict[str, Any]] = []
    unknown: list[str] = []
    for pdf_page, raw_text in pages:
        for raw in raw_text.splitlines():
            line = normalize_toc_line(raw)
            if not line or _headerish(line):
                continue
            leader = LEADER_RE.match(line)
            chapter = None if leader else CHAPTER_RE.match(line)
            part = None if (leader or chapter) else PART_RE.match(line)
            if leader:
                number, title, page = (
                    leader.group("number"),
                    leader.group("title"),
                    int(leader.group("page")),
                )
                level = number.count(".") + 1
                kind = "section"
            elif chapter:
                number, title, page = (
                    chapter.group("number"),
                    chapter.group("title"),
                    int(chapter.group("page")),
                )
                level = 1
                kind = "chapter"
            elif part:
                number, title, page = (
                    f"part-{part.group('roman').lower()}",
                    part.group("title"),
                    None,
                )
                level = 0
                kind = "part"
            else:
                if len(line) >= 3 and not re.fullmatch(r"(?i)index", line):
                    unknown.append(f"PDF {pdf_page}: {line[:120]}")
                continue
            parsed.append(
                {
                    "id": number,
                    "number": number,
                    "title": title.strip(),
                    "type": kind,
                    "level": level,
                    "printed_page_start": page,
                    "toc_pdf_page": pdf_page,
                }
            )
    # Attach parents in TOC order. Part numbers are identifiers, not arithmetic.
    current_part: str | None = None
    by_id: dict[str, dict[str, Any]] = {}
    for entry in parsed:
        if entry["type"] == "part":
            current_part = entry["id"]
            entry["parent_id"] = None
        elif entry["type"] == "chapter":
            entry["parent_id"] = current_part
        else:
            parent_number = str(entry["number"]).rsplit(".", 1)[0]
            parent = by_id.get(parent_number)
            entry["parent_id"] = parent["id"] if parent else current_part
        by_id[entry["id"]] = entry
    return {"entries": parsed, "unknown": unknown}


def _detect_label(text: str) -> tuple[str, int, str] | None:
    """Return (printed label, comparable value, numbering) for a page header."""
    lines = [normalize_toc_line(line) for line in text.splitlines() if line.strip()]
    if not lines:
        return None
    for line in lines[:3]:
        match = re.fullmatch(r"(?i)this is page\s+([ivxlcdm]+)", line)
        if match:
            label = match.group(1).lower()
            return label, roman_to_int(label), "roman"
        match = re.fullmatch(r"(?i)this is page\s+(\d{1,4})", line)
        if match:
            return match.group(1), int(match.group(1)), "arabic"
    value = detect_printed_page(text)
    if value is not None:
        return str(value), value, "arabic"
    return None


def _scan_pages(doc: PDFDocument) -> dict[str, Any]:
    observations: list[dict[str, Any]] = []
    part_pages: dict[str, int] = {}
    for pdf_page in range(1, doc.page_count + 1):
        text = doc.text(pdf_page, "plain")
        first = normalize_toc_line(text.lstrip().splitlines()[0]) if text.strip() else ""
        found = re.match(r"(?i)^part\s+([ivxlcdm]+)\b", first)
        if found:
            part_pages.setdefault(found.group(1).lower(), pdf_page)
        detected = _detect_label(text)
        if detected is not None:
            label, value, numbering = detected
            observations.append(
                {
                    "pdf_page": pdf_page,
                    "printed_label": label,
                    "printed_value": value,
                    "numbering": numbering,
                    "offset": pdf_page - value,
                }
            )
    return {"observations": observations, "part_pages": part_pages}


def build_page_mappings(observations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group page-label evidence into conservative constant-offset segments."""
    groups: list[list[dict[str, Any]]] = []
    for observation in sorted(observations, key=lambda o: o["pdf_page"]):
        if groups:
            group = groups[-1]
            previous = group[-1]
            if (
                observation["numbering"] == previous["numbering"]
                and observation["offset"] == previous["offset"]
                and observation["pdf_page"] > previous["pdf_page"]
                and (observation["pdf_page"] - previous["pdf_page"])
                == (observation["printed_value"] - previous["printed_value"])
            ):
                group.append(observation)
                continue
        groups.append([observation])

    segments: list[dict[str, Any]] = []
    for group in groups:
        first, last = group[0], group[-1]
        span = last["pdf_page"] - first["pdf_page"] + 1
        coverage = len(group) / span if span else 0.0
        numbering = first["numbering"]
        start_label = first["printed_label"]
        end_label = last["printed_label"]
        segments.append(
            {
                "numbering": numbering,
                "pdf_page_start": first["pdf_page"],
                "pdf_page_end": last["pdf_page"],
                "printed_page_start": start_label,
                "printed_page_end": end_label,
                "printed_value_start": first["printed_value"],
                "printed_value_end": last["printed_value"],
                "offset": first["offset"],
                "observed_pages": len(group),
                "inferred_pages": span - len(group),
                "coverage": round(coverage, 3),
                "confidence": "high" if coverage >= 0.8 else "medium",
            }
        )
    return segments


def pdf_for_printed(manifest: dict[str, Any], printed: str | int) -> int | None:
    raw = str(printed).strip()
    for segment in manifest.get("page_mappings", []):
        numbering = segment.get("numbering")
        if numbering == "arabic":
            if not raw.isdigit():
                continue
            value = int(raw)
        else:
            try:
                value = roman_to_int(raw)
            except ValueError:
                continue
        low, high = segment["printed_value_start"], segment["printed_value_end"]
        if low <= value <= high:
            page = value + int(segment["offset"])
            if segment["pdf_page_start"] <= page <= segment["pdf_page_end"]:
                return page
    return None


def printed_label_for_pdf(manifest: dict[str, Any], pdf_page: int) -> str | None:
    for segment in manifest.get("page_mappings", []):
        if segment["pdf_page_start"] <= pdf_page <= segment["pdf_page_end"]:
            value = pdf_page - int(segment["offset"])
            if segment.get("numbering") == "roman":
                return int_to_roman(value)
            return str(value)
    return None


def mapping_for_pdf(manifest: dict[str, Any], pdf_page: int) -> dict[str, Any] | None:
    for segment in manifest.get("page_mappings", []):
        if segment["pdf_page_start"] <= pdf_page <= segment["pdf_page_end"]:
            return segment
    return None


def _guess_toc_pages(doc: PDFDocument) -> list[int]:
    candidates: list[int] = []
    for pdf_page in range(1, min(80, doc.page_count) + 1):
        text = doc.text(pdf_page, "plain")
        dotted = sum(
            1
            for line in text.splitlines()
            if re.search(r"(?:\.\s*){3,}\s*\d{1,3}\s*$", line)
        )
        low = text[:200].lower()
        if dotted >= 3 or ("contents" in low and dotted > 0):
            candidates.append(pdf_page)
    if not candidates:
        return []
    # Printed TOCs are normally contiguous. Keep the longest contiguous run.
    runs: list[list[int]] = []
    for page in candidates:
        if runs and page == runs[-1][-1] + 1:
            runs[-1].append(page)
        else:
            runs.append([page])
    return max(runs, key=len)


def _title_found(entry: dict[str, Any], page_text: str) -> bool:
    haystack = key_text(page_text)
    needle = key_text(entry["title"])
    if needle and needle in haystack:
        return True
    # Very long wrapped titles can extract with punctuation or hyphen artifacts.
    words = [word for word in re.findall(r"[A-Za-z]{4,}", entry["title"]) if word]
    return len(words) >= 3 and all(word.casefold() in haystack for word in words)


def _validate_entry_starts(
    doc: PDFDocument, entries: list[dict[str, Any]]
) -> tuple[int, list[str]]:
    cache: dict[int, str] = {}
    verified = 0
    unresolved: list[str] = []
    for entry in entries:
        if entry["type"] == "part":
            continue
        page = entry.get("pdf_page_start")
        if page is None:
            entry["validation_status"] = "unverified"
            entry["confidence"] = "low"
            unresolved.append(entry["id"])
            continue
        if page not in cache:
            cache[page] = doc.text(page, "plain")
        matched = _title_found(entry, cache[page])
        entry["start_anchor"] = f"{entry['number']} {entry['title']}"
        entry["validation_status"] = "verified" if matched else "unverified"
        entry["confidence"] = "high" if matched else "medium"
        if matched:
            verified += 1
        else:
            unresolved.append(entry["id"])
    return verified, unresolved


def _write_toc_markdown(manifest: dict[str, Any], path: Path) -> None:
    lines = [
        f"# {manifest.get('title') or manifest['book_id']} — 目录索引",
        "",
        f"- 书籍 ID：`{manifest['book_id']}`",
        f"- PDF 页数：{manifest['page_count']}",
        "- 页码格式：印刷页（PDF 页）；目录页没有印刷页码时只标 PDF 页。",
        "- `verified` 只表示在该起始页找到了标题，不代表整节边界已逐页核对。",
        "",
    ]
    for entry in manifest.get("entries", []):
        indent = "  " * int(entry.get("level", 0))
        page_bits: list[str] = []
        if entry.get("printed_page_start") is not None:
            page_bits.append(f"印刷 p. {entry['printed_page_start']}")
        if entry.get("pdf_page_start") is not None:
            page_bits.append(f"PDF p. {entry['pdf_page_start']}")
        pages = "；".join(page_bits) if page_bits else "页码未确认"
        if entry["type"] == "part":
            lines.append(f"{indent}- **{entry['title']}** — {pages}")
        else:
            status = entry.get("validation_status", "unverified")
            lines.append(
                f"{indent}- **{entry['number']} {entry['title']}** — {pages} [{status}]"
            )
    atomic_write_text(path, "\n".join(lines) + "\n")


def register_book(
    store: Store,
    pdf_path: str,
    *,
    book_id: str | None = None,
    title: str | None = None,
    author: str | None = None,
    force_hash: bool = True,
) -> dict[str, Any]:
    path = Path(pdf_path).expanduser().resolve()
    stat = source_stat(path)
    doc = PDFDocument(path)
    base = slugify(title or path.stem)
    candidate = book_id or base
    candidate = slugify(candidate)
    if store.book_dir(candidate).exists() and store.book_manifest_path(candidate).exists():
        raise UserError(
            f"Book id {candidate!r} already exists. Use it directly or choose another id."
        )
    metadata = doc.metadata
    chosen_title = (
        title
        or metadata.get("title")
        or path.stem.replace("_", " ").replace("-", " ").strip()
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "book_id": candidate,
        "title": chosen_title,
        "author": author or metadata.get("author"),
        "edition": None,
        **stat,
        "file_hash": sha256_file(path) if force_hash else None,
        "page_count": doc.page_count,
        "indexing_method": None,
        "indexing_status": "not_indexed",
        "confidence": "unknown",
        "validation_status": "unverified",
        "page_mappings": [],
        "parts": [],
        "chapters": [],
        "sections": [],
        "entries": [],
        "created_at": utcnow(),
        "updated_at": utcnow(),
    }
    if metadata.get("title") and title is None:
        manifest["title_metadata"] = metadata["title"]
    book_dir = store.book_dir(candidate)
    for sub in ("concepts", "mistakes", "cards", "notes", "history", "backups", "cache"):
        (book_dir / sub).mkdir(parents=True, exist_ok=True)
    atomic_write_json(store.book_manifest_path(candidate), manifest)
    return {
        "book_id": candidate,
        "title": chosen_title,
        "page_count": manifest["page_count"],
        "file_size": manifest["file_size"],
        "next": f"index --book {candidate} --toc-pages PDF_TOC_RANGE",
    }


def index_book(
    store: Store,
    book_id: str,
    *,
    toc_pages: str | None = None,
    body_end_pdf: int | None = None,
    require_high_confidence: bool = False,
) -> dict[str, Any]:
    manifest = store.load_manifest(book_id)
    pdf_path = manifest["source_path"]
    if not Path(pdf_path).is_file():
        raise UserError(f"Original PDF not found: {pdf_path}")
    stat = source_stat(pdf_path)
    if stat["file_size"] != manifest.get("file_size") or stat["file_mtime_ns"] != manifest.get(
        "file_mtime_ns"
    ):
        raise UserError("PDF size or modification time changed; verify its version before indexing.")
    with PDFDocument(pdf_path) as doc:
        if doc.page_count != manifest["page_count"]:
            raise UserError("PDF page count changed since registration; register the new version.")
        scan = _scan_pages(doc)
        if toc_pages:
            toc_page_numbers = parse_page_spec(toc_pages, doc.page_count)
        else:
            toc_page_numbers = _guess_toc_pages(doc)
        if not toc_page_numbers:
            raise UserError(
                "No printed table of contents was detected. Supply --toc-pages PDF_PAGE_RANGE."
            )
        parsed = parse_toc_lines(
            [(page, doc.text(page, "plain")) for page in toc_page_numbers]
        )
        entries: list[dict[str, Any]] = parsed["entries"]
        if not entries:
            raise UserError("No TOC entries could be parsed from the selected pages.")
        segments = build_page_mappings(scan["observations"])
        arabic = [s for s in segments if s["numbering"] == "arabic"]
        if not arabic:
            raise UserError("No Arabic printed-page labels were verified; cannot map body pages.")
        working = dict(manifest)
        working["page_mappings"] = segments
        # Page-based reading spans stop at the last verified Arabic page unless told otherwise.
        body_end = int(body_end_pdf or arabic[-1]["pdf_page_end"])
        body_start = arabic[0]["pdf_page_start"]
        if not body_start <= body_end <= doc.page_count:
            raise UserError(f"body-end PDF page must lie between {body_start} and {doc.page_count}.")
        working["body_start_pdf_page"] = body_start
        working["body_end_pdf_page"] = body_end
        last_printed = printed_label_for_pdf(working, body_end)
        try:
            last_printed_int = int(last_printed) if last_printed is not None else None
        except ValueError:
            last_printed_int = None

        # Start pages come only from real TOC page labels. If the mapping cannot
        # resolve an entry, leave the PDF page null rather than guessing.
        for entry in entries:
            if entry["type"] == "part":
                entry["pdf_page_start"] = None
                entry["confidence"] = "low"
            else:
                entry["pdf_page_start"] = pdf_for_printed(
                    working, entry["printed_page_start"]
                )

        # A chapter may begin after its TOC page reference; these are coarse,
        # page-level end bounds only. Intra-page anchors are a separate feature.
        for index, entry in enumerate(entries):
            if entry["type"] == "part":
                continue
            start = entry["printed_page_start"]
            end = last_printed_int if last_printed_int is not None else start
            for later in entries[index + 1 :]:
                if later["type"] == "part" or later.get("printed_page_start") is None:
                    continue
                if later["level"] <= entry["level"]:
                    end = max(start, int(later["printed_page_start"]) - 1)
                    break
            entry["printed_page_end"] = int(end)
            entry["pdf_page_end"] = pdf_for_printed(working, int(end))
            entry["end_anchor"] = None

        # Part titles exist as separate divider pages. Link they by scanning the
        # actual beginning-of-page text, never by applying a fixed offset.
        part_entries = [entry for entry in entries if entry["type"] == "part"]
        for number, entry in enumerate(part_entries):
            roman = str(entry["number"]).removeprefix("part-")
            entry["pdf_page_start"] = scan["part_pages"].get(roman)
            next_part_pdf = (
                scan["part_pages"].get(
                    str(part_entries[number + 1]["number"]).removeprefix("part-")
                )
                if number + 1 < len(part_entries)
                else None
            )
            entry["pdf_page_end"] = (
                next_part_pdf - 1 if next_part_pdf and entry["pdf_page_start"] else None
            )
            children = []
            parent_seen = False
            for candidate in entries:
                if candidate is entry:
                    parent_seen = True
                    continue
                if parent_seen and candidate["type"] == "part":
                    break
                if parent_seen and candidate["type"] != "part":
                    children.append(candidate)
            starts = [c["printed_page_start"] for c in children if c.get("printed_page_start")]
            ends = [c.get("printed_page_end") for c in children if c.get("printed_page_end")]
            child_pdf_ends = [
                c.get("pdf_page_end")
                for c in children
                if isinstance(c.get("pdf_page_end"), int)
            ]
            entry["printed_page_start"] = min(starts) if starts else None
            entry["printed_page_end"] = max(ends) if ends else None
            if entry.get("pdf_page_end") is None and child_pdf_ends:
                entry["pdf_page_end"] = max(child_pdf_ends)
            entry["validation_status"] = (
                "verified" if entry["pdf_page_start"] is not None else "unverified"
            )
            entry["confidence"] = "high" if entry["pdf_page_start"] is not None else "low"

        verified, unresolved = _validate_entry_starts(doc, entries)
        numeric = [e for e in entries if e["type"] != "part"]
        if numeric:
            ratio = verified / len(numeric)
        else:
            ratio = 0.0
        top_parts = [e for e in entries if e["type"] == "part"]
        chapters = [e for e in entries if e["type"] == "chapter"]
        sections = [e for e in entries if e["type"] == "section"]

        # Verify both ends of every inferred page mapping segment locally.
        segment_checks: list[str] = []
        for segment in segments:
            for pdf_page in (segment["pdf_page_start"], segment["pdf_page_end"]):
                actual = _detect_label(doc.text(pdf_page, "plain"))
                expected = printed_label_for_pdf(working, pdf_page)
                if actual is None or actual[0].lower() != str(expected).lower():
                    segment_checks.append(
                        f"PDF {pdf_page}: expected {expected!r}, detected {actual[0] if actual else None!r}"
                    )
        status = (
            "verified"
            if (not segment_checks and verified == len(numeric) and ratio >= 0.98)
            else "partial"
        )
        if require_high_confidence and status != "verified":
            raise UserError(
                f"Index validation is {status}: {verified}/{len(numeric)} starts confirmed; "
                f"unresolved={unresolved[:20]}; mapping checks={segment_checks[:5]}"
            )

        manifest.update(
            {
                "title": manifest.get("title") or working.get("title"),
                "author": manifest.get("author") or working.get("author"),
                "page_count": doc.page_count,
                "indexing_method": "printed_toc",
                "indexing_status": "indexed" if status == "verified" else "needs_review",
                "indexing_confidence": round(ratio, 3),
                "confidence": "high" if status == "verified" else "medium",
                "validation_status": status,
                "toc_pages": toc_page_numbers,
                "toc_unparsed_lines": parsed["unknown"],
                "page_mappings": segments,
                "body_start_pdf_page": body_start,
                "body_end_pdf_page": body_end,
                "parts": top_parts,
                "chapters": chapters,
                "sections": sections,
                "entries": entries,
                "validation_summary": {
                    "toc_entries": len(entries),
                    "start_titles_verified": verified,
                    "numeric_entries": len(numeric),
                    "start_title_ratio": round(ratio, 3),
                    "unresolved_start_ids": unresolved,
                    "segment_label_checks": segment_checks,
                    "page_mapping_method": "page-header/page-label evidence grouped into offsets",
                },
                "updated_at": utcnow(),
                "indexed_at": utcnow(),
            }
        )
        atomic_write_json(store.book_manifest_path(book_id), manifest)
        _write_toc_markdown(manifest, store.book_dir(book_id) / "toc.md")
        # A valid backup for schema and reindex operations.
        backup = store.book_dir(book_id) / "backups" / "manifest.last.json"
        atomic_write_json(backup, manifest)
    return {
        "book_id": book_id,
        "title": manifest.get("title"),
        "page_count": doc.page_count,
        "toc_pages": toc_page_numbers,
        "parts": len(top_parts),
        "chapters": len(chapters),
        "sections": len(sections),
        "entries": len(entries),
        "validation_status": status,
        "verified_start_titles": verified,
        "numeric_entries": len(numeric),
        "unresolved_start_ids": unresolved[:20],
        "unresolved_start_count": len(unresolved),
        "unparsed_toc_lines": parsed["unknown"][:5],
        "page_mappings": [
            {
                "numbering": s["numbering"],
                "pdf": [s["pdf_page_start"], s["pdf_page_end"]],
                "printed": [s["printed_page_start"], s["printed_page_end"]],
                "offset": s["offset"],
                "confidence": s["confidence"],
                "inferred_pages": s["inferred_pages"],
            }
            for s in segments
        ],
        "segment_label_checks": segment_checks[:5],
        "files": {"toc": str(store.book_dir(book_id) / "toc.md")},
    }


def validate_book(store: Store, book_id: str) -> dict[str, Any]:
    manifest = store.load_manifest(book_id)
    path = Path(manifest["source_path"])
    problems: list[str] = []
    if not path.is_file():
        problems.append("original PDF is missing")
        stat = None
    else:
        stat = source_stat(path)
        if stat["file_size"] != manifest.get("file_size"):
            problems.append("file size changed")
        if stat["file_mtime_ns"] != manifest.get("file_mtime_ns"):
            problems.append("file modification time changed")
        if manifest.get("file_hash"):
            # A full hash is intentionally not computed on every session; validate is explicit.
            current_hash = sha256_file(path)
            if current_hash != manifest["file_hash"]:
                problems.append("file sha256 changed")
    checked = 0
    mismatch: list[str] = []
    with PDFDocument(path) as doc:
        if doc.page_count != manifest["page_count"]:
            problems.append("page count changed")
        for segment in manifest.get("page_mappings", []):
            for pdf_page in (
                segment["pdf_page_start"],
                (segment["pdf_page_start"] + segment["pdf_page_end"]) // 2,
                segment["pdf_page_end"],
            ):
                actual = _detect_label(doc.text(pdf_page, "plain"))
                expected = printed_label_for_pdf(manifest, pdf_page)
                checked += 1
                if actual is None or actual[0].lower() != str(expected).lower():
                    mismatch.append(f"PDF {pdf_page}: expected {expected}, detected {actual[0] if actual else None}")
    valid = not problems and not mismatch
    manifest["last_validated"] = utcnow()
    manifest["validation_status"] = "verified" if valid else "needs_review"
    manifest.setdefault("validation_summary", {})["last_check"] = {
        "checked_pages": checked,
        "mismatches": mismatch[:20],
    }
    atomic_write_json(store.book_manifest_path(book_id), manifest)
    return {
        "book_id": book_id,
        "valid": valid,
        "problems": problems,
        "mapping_pages_checked": checked,
        "mapping_mismatches": mismatch[:20],
        "page_count": manifest.get("page_count"),
        "indexing_status": manifest.get("indexing_status"),
    }


def list_books(store: Store) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for book_id in store.list_book_ids():
        manifest = store.load_manifest(book_id)
        rows.append(
            {
                "book_id": book_id,
                "title": manifest.get("title"),
                "page_count": manifest.get("page_count"),
                "indexing_status": manifest.get("indexing_status"),
                "validation_status": manifest.get("validation_status"),
                "chapters": len(manifest.get("chapters", [])),
            }
        )
    return rows
