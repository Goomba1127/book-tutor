"""Small, lazy PDF adapter. Normal output never includes parser warnings."""

from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

from bt_common import UserError

# pypdf/fontTools emit very large per-font warnings for some TeX PDFs.
# Suppressing log records keeps stderr small without catching real exceptions.
logging.getLogger("pypdf").setLevel(logging.CRITICAL)
logging.getLogger("fontTools").setLevel(logging.CRITICAL)


class PDFDocument:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise UserError(f"PDF not found: {self.path}")
        self._reader: Any = None
        self._mupdf: Any = None

    @property
    def reader(self) -> Any:
        if self._reader is None:
            from pypdf import PdfReader

            self._reader = PdfReader(str(self.path), strict=False)
        return self._reader

    @property
    def page_count(self) -> int:
        return len(self.reader.pages)

    @property
    def metadata(self) -> dict[str, Any]:
        raw = self.reader.metadata or {}
        result: dict[str, Any] = {}
        for key in ("title", "author", "subject", "creator", "producer"):
            value = getattr(raw, key, None)
            if value:
                result[key] = str(value).strip()
        return result

    def _check_page(self, pdf_page: int) -> int:
        try:
            page = int(pdf_page)
        except (TypeError, ValueError) as exc:
            raise UserError("PDF page must be an integer.") from exc
        if not 1 <= page <= self.page_count:
            raise UserError(f"PDF page out of range: {pdf_page} (1–{self.page_count}).")
        return page

    def text(self, pdf_page: int, mode: str = "plain") -> str:
        """Return Level-1 text or a Level-2 layout-preserving approximation."""
        page_number = self._check_page(pdf_page)
        if mode not in ("plain", "layout"):
            raise UserError("Text mode must be 'plain' or 'layout'.")
        if mode == "plain":
            try:
                text = self.reader.pages[page_number - 1].extract_text() or ""
                if text.strip():
                    return unicodedata.normalize("NFKC", text)
            except Exception as exc:  # fall through to the independent backend
                first_error = exc
            else:
                first_error = None
            try:
                doc = self._mupdf_doc()
                return unicodedata.normalize("NFKC", doc[page_number - 1].get_text("text"))
            except Exception as exc:
                raise UserError(
                    f"Could not extract text from PDF page {page_number}: {exc}"
                ) from (first_error or exc)

        # Level 2: block-aware text from MuPDF. It works when pypdf's layout
        # mode returns nothing for a TeX book.
        try:
            doc = self._mupdf_doc()
            blocks = doc[page_number - 1].get_text("blocks", sort=True)
            parts = [
                str(block[4]).rstrip()
                for block in blocks
                if len(block) >= 7 and block[6] == 0 and str(block[4]).strip()
            ]
            text = "\n\n".join(parts)
            if text.strip():
                return unicodedata.normalize("NFKC", text)
        except Exception as exc:
            raise UserError(
                f"Could not extract layout text from PDF page {page_number}: {exc}"
            ) from exc
        # Last resort: ordinary text is better than silently an empty page.
        return self.text(page_number, "plain")

    def page_size_points(self, pdf_page: int) -> tuple[float, float]:
        page_number = self._check_page(pdf_page)
        try:
            rect = self._mupdf_doc()[page_number - 1].rect
            return float(rect.width), float(rect.height)
        except Exception:
            box = self.reader.pages[page_number - 1].mediabox
            return float(box.width), float(box.height)

    def _mupdf_doc(self) -> Any:
        if self._mupdf is None:
            try:
                import pymupdf
            except ImportError as exc:
                raise UserError(
                    "This operation needs PyMuPDF. Install requirements.txt in the project venv."
                ) from exc
            self._mupdf = pymupdf.open(str(self.path))
        return self._mupdf

    def render(
        self,
        pdf_page: int,
        output_path: str | Path,
        dpi: int = 144,
        clip: tuple[float, float, float, float] | None = None,
    ) -> dict[str, Any]:
        page_number = self._check_page(pdf_page)
        if not 24 <= int(dpi) <= 300:
            raise UserError("dpi must be between 24 and 300.")
        try:
            import pymupdf
        except ImportError as exc:
            raise UserError(
                "Rendering needs PyMuPDF. Install requirements.txt in the project venv."
            ) from exc
        doc = self._mupdf_doc()
        page = doc[page_number - 1]
        rect = page.rect
        if clip is not None:
            if len(clip) != 4:
                raise UserError("Clip must contain x0,y0,x1,y1.")
            rect = pymupdf.Rect(*clip) & page.rect
            if rect.is_empty or rect.width <= 0 or rect.height <= 0:
                raise UserError("Clip lies outside the page or has zero area.")
        pix = page.get_pixmap(
            matrix=pymupdf.Matrix(dpi / 72.0, dpi / 72.0), clip=rect, alpha=False
        )
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(target))
        return {
            "pdf_page": page_number,
            "path": str(target),
            "width": pix.width,
            "height": pix.height,
            "dpi": int(dpi),
            "clip": [round(x, 2) for x in (rect.x0, rect.y0, rect.x1, rect.y1)],
        }

    def close(self) -> None:
        if self._mupdf is not None:
            try:
                self._mupdf.close()
            finally:
                self._mupdf = None

    def __enter__(self) -> "PDFDocument":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def _first_nonempty_lines(text: str, limit: int = 4) -> list[str]:
    lines = [
        re.sub(r"\s+", " ", unicodedata.normalize("NFKC", line)).strip()
        for line in text.splitlines()
    ]
    return [line for line in lines if line][:limit]


def detect_printed_page(text: str) -> int | None:
    """Conservatively recover an Arabic printed page number from a page header."""
    lines = _first_nonempty_lines(text, 4)
    if not lines:
        return None
    first = lines[0]
    match = re.fullmatch(r"(?i)this is page\s+(\d+)", first)
    if match:
        return int(match.group(1))
    # Right-hand running head: "1.3 Probability 5".
    match = re.match(r"^(?:\d+\.)+\d+\b.*?\s(\d{1,3})$", first)
    if match:
        return int(match.group(1))
    # Left-hand running head: "420 24. Simulation Methods".
    match = re.match(r"^(\d{1,3})\s+\d+\.\d*\s+\S", first)
    if match:
        return int(match.group(1))
    # Leading page number followed by a word or chapter number.
    match = re.match(r"^(\d{1,3})\s+\D", first)
    if match and len(first) < 130:
        return int(match.group(1))
    return None


def strip_running_lines(text: str, printed_page: str | int | None) -> str:
    """Drop pypdf artifacts and an obvious matching running head, keep all else."""
    lines = text.splitlines()
    cleaned: list[str] = []
    for index, line in enumerate(lines):
        short = re.sub(r"\s+", " ", line).strip()
        if re.fullmatch(r"(?i)this is page(?:\s+\S+)?", short):
            continue
        if short.casefold() == "printer: opaque this":
            continue
        if index <= 1 and printed_page is not None and short:
            try:
                expected = int(str(printed_page))
            except ValueError:
                expected = None
            if expected is not None and detect_printed_page(short) == expected:
                continue
        cleaned.append(line)
    return "\n".join(cleaned).strip()


def normalize_toc_line(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()
