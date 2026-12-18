"""v1.1 regressions: recovery, chunk contracts, modes, CLI boundaries.

All tests use the isolated synthetic textbook from BaseCase.
"""

from __future__ import annotations

import json
import shutil
import unittest

from test_book_tutor import BaseCase

from bt_common import UserError
from bt_index import register_book
from bt_reader import (
    _find_heading,
    _chunk,
    _sentence_boundaries,
    continue_reading,
    get_page_text,
    get_section_text,
    read_page,
    read_section,
)
from bt_recovery import recover_position
from bt_state import (
    checkpoint,
    default_state,
    load_state,
    pop_supplement,
    push_supplement,
    resume_summary,
    state_path,
)


class PageCheckpointTests(BaseCase):
    def test_page_five_offset_ten_restores_exactly(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {"location_type": "page", "pdf_page": 5, "offset_chars": 10},
        )
        state = load_state(self.store, self.book_id)
        self.assertEqual(state["current"]["location_type"], "page")
        self.assertEqual(state["current"]["section_id"], None)
        result = continue_reading(self.store, self.book_id, max_chars=500)
        self.assertEqual(result["location_type"], "page")
        self.assertEqual(result["pdf_page"], 5)
        self.assertEqual(result["start_char"], 10)
        self.assertTrue(result["resumed_from_checkpoint"])

    def test_page_zero_offset_and_unindexed_book(self) -> None:
        other = self.tmp / "no-toc.pdf"
        shutil.copy2(self.pdf, other)
        registered = register_book(
            self.store, str(other), book_id="unindexed-book", title="Unindexed"
        )
        book_id = registered["book_id"]
        checkpoint(
            self.store,
            book_id,
            {"location_type": "page", "pdf_page": 4, "offset_chars": 3},
        )
        result = continue_reading(self.store, book_id, max_chars=100)
        self.assertEqual((result["pdf_page"], result["start_char"]), (4, 3))
        checkpoint(
            self.store,
            book_id,
            {"location_type": "page", "pdf_page": 4, "offset_chars": 0},
        )
        self.assertEqual(continue_reading(self.store, book_id)["start_char"], 0)

    def test_section_page_switches_reset_incompatible_offsets(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {"section_id": "1.2", "offset_chars": 20, "text_anchor": "Gamma"},
        )
        checkpoint(
            self.store,
            self.book_id,
            {"location_type": "page", "pdf_page": 4, "offset_chars": 4},
        )
        current = load_state(self.store, self.book_id)["current"]
        self.assertIsNone(current["section_id"])
        self.assertEqual(current["text_anchor"], "")
        self.assertEqual(current["offset_chars"], 4)
        self.assertEqual(current["location_type"], "page")
        checkpoint(self.store, self.book_id, {"section_id": "1.1"})
        current = load_state(self.store, self.book_id)["current"]
        self.assertEqual(current["location_type"], "section")
        self.assertEqual(current["section_id"], "1.1")
        self.assertEqual(current["offset_chars"], 0)

    def test_page_mode_advances_at_page_end_and_completes_last_page(self) -> None:
        _, text = get_page_text(self.store, self.book_id, 4)
        checkpoint(
            self.store,
            self.book_id,
            {"location_type": "page", "pdf_page": 4, "offset_chars": len(text)},
        )
        result = continue_reading(self.store, self.book_id, max_chars=50)
        self.assertEqual((result["pdf_page"], result["start_char"]), (5, 0))
        self.assertIn("Epsilon five", result["text"])
        _, last = get_page_text(self.store, self.book_id, 5)
        checkpoint(
            self.store,
            self.book_id,
            {"location_type": "page", "pdf_page": 5, "offset_chars": len(last)},
        )
        result = continue_reading(self.store, self.book_id)
        self.assertTrue(result["book_completed"])
        self.assertTrue(result["at_end"])
        self.assertEqual(result["text"], "")

    def test_invalid_page_values_do_not_overwrite_state(self) -> None:
        checkpoint(self.store, self.book_id, {"section_id": "1.2", "offset_chars": 6})
        before = state_path(self.store, self.book_id).read_bytes()
        with self.assertRaises(UserError):
            checkpoint(
                self.store,
                self.book_id,
                {"location_type": "page", "pdf_page": 99, "offset_chars": 0},
            )
        with self.assertRaises(UserError):
            checkpoint(
                self.store,
                self.book_id,
                {"location_type": "page", "pdf_page": 4, "offset_chars": -1},
            )
        self.assertEqual(state_path(self.store, self.book_id).read_bytes(), before)

    def test_missing_location_type_in_old_state_is_inferred_without_loss(self) -> None:
        state = default_state(self.book_id)
        current = state["current"]
        current.pop("location_type")
        current.update(
            {"section_id": "1.2", "pdf_page": 3, "offset_chars": 9, "status": "paused"}
        )
        path = state_path(self.store, self.book_id)
        old_bytes = json.dumps(state).encode("utf-8")
        path.write_bytes(old_bytes)
        loaded = load_state(self.store, self.book_id)
        self.assertEqual(loaded["current"]["location_type"], "section")
        self.assertEqual(loaded["current"]["offset_chars"], 9)
        # Reading an old state is non-destructive; a write migrates additively.
        self.assertEqual(path.read_bytes(), old_bytes)
        result = continue_reading(self.store, self.book_id, max_chars=30)
        self.assertEqual(result["section_id"], "1.2")
        self.assertEqual(result["start_char"], 9)

        page_state = default_state(self.book_id)
        page_current = page_state["current"]
        page_current.pop("location_type")
        page_current.update(
            {"section_id": None, "pdf_page": 4, "offset_chars": 5, "status": "reading"}
        )
        path.write_text(json.dumps(page_state), encoding="utf-8")
        p = continue_reading(self.store, self.book_id)
        self.assertEqual((p["location_type"], p["pdf_page"], p["start_char"]), ("page", 4, 5))


class AnchorRecoveryTests(BaseCase):
    def setUp(self) -> None:
        super().setUp()
        self.section = read_section(self.store, self.book_id, "1.2", max_chars=5000)
        self.text = self.section["text"]
        self.anchor = "Gamma three."
        self.anchor_end = self.text.index(self.anchor) + len(self.anchor)

    def test_exact_anchor_and_auto_context(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {
                "section_id": "1.2",
                "offset_chars": self.anchor_end,
                "anchor_type": "text_anchor",
                "text_anchor": self.anchor,
                "position": "after",
            },
        )
        current = load_state(self.store, self.book_id)["current"]
        self.assertTrue(current["context_before"])
        self.assertTrue(current["context_after"])
        self.assertEqual(len(current["text_fingerprint"]), 16)
        result = continue_reading(self.store, self.book_id, max_chars=5000)
        self.assertEqual(result["start_char"], self.anchor_end)
        self.assertEqual(result["recovery_method"], "offset")
        self.assertEqual(result["recovery_status"], "exact")

    def test_shifted_text_relocates_by_literal_anchor(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {
                "section_id": "1.2",
                "offset_chars": self.anchor_end,
                "anchor_type": "text_anchor",
                "text_anchor": self.anchor,
                "position": "after",
            },
        )
        caches = list(
            (self.store.book_dir(self.book_id) / "cache" / "sections").rglob("1.2.txt")
        )
        self.assertEqual(len(caches), 1)
        prefix = "A newly extracted preface. "
        caches[0].write_text(prefix + self.text, encoding="utf-8")
        result = continue_reading(self.store, self.book_id, max_chars=100)
        self.assertEqual(result["recovery_method"], "text_anchor")
        self.assertEqual(result["recovery_status"], "relocated")
        self.assertIn("Delta four.", result["text"])
        self.assertGreater(result["start_char"], self.anchor_end + len(prefix))
        self.assertEqual(load_state(self.store, self.book_id)["current"]["offset_chars"], self.anchor_end)

    def test_whitespace_newlines_and_ligatures_are_normalized(self) -> None:
        anchor = "Alpha one."
        mutated = "Alpha   one.\nBeta two."
        result = recover_position(
            mutated,
            {"offset_chars": len(anchor), "anchor_type": "text_anchor",
             "text_anchor": anchor, "position": "after"},
        )
        self.assertEqual(result["recovery_status"], "relocated")
        self.assertTrue(mutated[result["offset_chars"]:].lstrip().startswith("Beta"))
        ligature = recover_position(
            "The deﬁnition is clear.",
            {"offset_chars": 40, "anchor_type": "text_anchor",
             "text_anchor": "definition", "position": "at"},
        )
        self.assertEqual(ligature["recovery_status"], "relocated")
        self.assertEqual(ligature["offset_chars"], 4)

    def test_repeated_anchor_context_disambiguates_and_ties_are_ambiguous(self) -> None:
        text = "same. middle. same. end."
        first = text.index("same.")
        second = text.index("same.", first + 1)
        ambiguous = recover_position(
            text,
            {"offset_chars": (first + second) // 2, "anchor_type": "text_anchor",
             "text_anchor": "same.", "position": "at"},
        )
        self.assertTrue(ambiguous["needs_confirmation"])
        self.assertEqual(ambiguous["recovery_status"], "ambiguous")
        nearer = recover_position(
            text,
            {"offset_chars": second + 1, "anchor_type": "text_anchor",
             "text_anchor": "same.", "position": "at"},
        )
        self.assertTrue(nearer["needs_confirmation"])
        contextual = recover_position(
            text,
            {"offset_chars": 1, "anchor_type": "text_anchor", "text_anchor": "same.",
             "position": "at", "context_before": "middle."},
        )
        self.assertEqual(contextual["offset_chars"], second)

    def test_missing_anchor_is_ambiguous_and_does_not_change_state(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {"section_id": "1.2", "offset_chars": 5, "anchor_type": "sentence",
             "text_anchor": "This text does not exist anywhere.", "position": "after"},
        )
        before = state_path(self.store, self.book_id).read_bytes()
        result = continue_reading(self.store, self.book_id)
        self.assertTrue(result["needs_confirmation"])
        self.assertEqual(result["recovery_status"], "ambiguous")
        self.assertNotIn("text", result)
        self.assertEqual(state_path(self.store, self.book_id).read_bytes(), before)

    def test_page_mode_anchor_relocates(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {"location_type": "page", "pdf_page": 5, "offset_chars": 0,
             "anchor_type": "sentence", "text_anchor": "Epsilon five.", "position": "after"},
        )
        result = continue_reading(self.store, self.book_id, max_chars=100)
        self.assertEqual(result["recovery_method"], "text_anchor")
        self.assertEqual(result["recovery_status"], "relocated")
        self.assertTrue(result["book_completed"])

    def test_unique_anchor_relocates_after_text_before_offset_is_deleted(self) -> None:
        text = read_section(self.store, self.book_id, "1.2", max_chars=5000)["text"]
        anchor_start = text.index("Gamma three.")
        checkpoint(
            self.store,
            self.book_id,
            {"section_id": "1.2", "offset_chars": anchor_start,
             "anchor_type": "sentence", "text_anchor": "Gamma three.",
             "position": "before"},
        )
        caches = list(
            (self.store.book_dir(self.book_id) / "cache" / "sections").rglob("1.2.txt")
        )
        original = caches[0].read_text(encoding="utf-8")
        removed = "1.2 Second Topic\n"
        caches[0].write_text(original.replace(removed, "", 1), encoding="utf-8")
        result = continue_reading(self.store, self.book_id, max_chars=40)
        self.assertEqual(result["recovery_status"], "relocated")
        self.assertEqual(result["recovery_method"], "text_anchor")
        self.assertEqual(result["start_char"], anchor_start - len(removed))
        self.assertTrue(result["text"].startswith("Gamma three."))


class SemanticChunkTests(unittest.TestCase):
    @staticmethod
    def collect(text: str, max_chars: int) -> list[dict]:
        pieces = []
        start = 0
        seen = set()
        while True:
            if start in seen:
                raise AssertionError("chunk cursor loop")
            seen.add(start)
            piece = _chunk(text, start_char=start, max_chars=max_chars)
            pieces.append(piece)
            if not piece["has_more"]:
                break
            start = piece["next_start_char"]
        return pieces

    def test_all_fragments_are_lossless_and_bounded(self) -> None:
        fixtures = [
            "Ordinary paragraphs are separated by blank lines.\n\nSecond paragraph here.",
            "Abbreviations e.g. and i.e. should not cut here. The next sentence is long.",
            "The value 0.05 is small. The next value is 11.10 in section 1.2.",
            "Definition 1.1. A random variable is a function. More explanation follows.",
            "Theorem 1.2. Under these conditions the claim holds. Proof. Consider each step.",
            "Proposition 2.1: café θ ∈ Ω — Greek symbols must survive intact.",
            "mixed 中文 and English sentence. Keep combined text unchanged.",
            "abcdefghijklmnopqrstuvwxyz" * 3,
            "Very long sentence " + "with words " * 40 + "and an ending.",
        ]
        for text in fixtures:
            with self.subTest(text=text[:30]):
                for max_chars in (1, 2, 9, 23, 47, 1000):
                    pieces = self.collect(text, max_chars)
                    self.assertEqual("".join(piece["text"] for piece in pieces), text)
                    self.assertTrue(all(len(piece["text"]) <= max_chars for piece in pieces))
                    cursor = 0
                    for index, piece in enumerate(pieces):
                        self.assertEqual(piece["start_char"], cursor)
                        self.assertEqual(piece["end_char"], cursor + len(piece["text"]))
                        cursor = piece["end_char"]
                        if index + 1 < len(pieces):
                            self.assertEqual(piece["next_start_char"], piece["end_char"])
                            self.assertTrue(piece["has_more"])
                            self.assertFalse(piece["at_end"])
                        else:
                            self.assertIsNone(piece["next_start_char"])
                            self.assertFalse(piece["has_more"])
                            self.assertTrue(piece["at_end"])

    def test_boundaries_prefer_structure_sentence_not_abbreviation_or_decimal(self) -> None:
        intro = "This is a complete paragraph giving some background before a definition. " * 2
        text = intro + "\n\nDefinition 1.2. The term means this. More body text follows.\n\n" + "tail " * 50
        first = _chunk(text, start_char=0, max_chars=len(intro) + 40)
        self.assertEqual(first["boundary_type"], "structure")
        self.assertEqual(first["end_char"], text.index("Definition"))
        abbr = "Use e.g. this example. Then next sentence continues for a while."
        cut = len("Use e.g. this")
        piece = _chunk(abbr, start_char=0, max_chars=cut)
        self.assertNotEqual(piece["text"], "Use e.g.")
        self.assertNotEqual(piece["boundary_type"], "sentence")
        decimal = "The value is 0.05 and it matters. More follows after."
        cut = len("The value is 0.")
        piece = _chunk(decimal, start_char=0, max_chars=cut)
        self.assertNotEqual(piece["text"], "The value is 0.")

    def test_spaced_ellipsis_is_not_a_sentence_boundary(self) -> None:
        # Found on the real book's §1.2: the old heuristic treated "." in
        # "A1, A2, . . ." as a safe sentence ending.
        text = (
            "If A1, A2, . . . is a sequence of sets which continues for a while. "
            "Another sentence follows."
        )
        boundaries = _sentence_boundaries(text, 0, len(text))
        self.assertEqual(len(boundaries), 1)
        self.assertTrue(text.endswith("follows."))
        cut = text.index("which continues") + 6
        piece = _chunk(text, start_char=0, max_chars=cut)
        self.assertNotEqual(piece["boundary_type"], "sentence")
        self.assertFalse(piece["text"].rstrip().endswith("."))

    def test_long_structure_is_flagged_partial(self) -> None:
        text = "Definition 1.1. " + "This definition continues with many explanatory words. " * 20
        piece = _chunk(text, start_char=0, max_chars=80)
        self.assertLessEqual(len(piece["text"]), 80)
        self.assertTrue(piece["has_more"])
        self.assertTrue(piece.get("partial_structure"))


class SectionBoundaryTests(BaseCase):
    def test_heading_recognizes_glued_numbers_but_not_math_references(self) -> None:
        entry = {"id": "1.2", "title": "Probability Spaces"}
        self.assertGreaterEqual(
            _find_heading("text\n1.2Probability Spaces\nbody", entry), 0
        )
        self.assertEqual(
            _find_heading("1.2 Probability   Spaces", entry), 0
        )
        wrong = (
            "Theorem 1.2 Probability Spaces\nDefinition 1.2 Probability Spaces\n"
            "Equation (1.2) Probability Spaces\nSee Section 1.2 Probability Spaces\n"
            "Example 1.2 Probability Spaces\n1.20 Probability Spaces"
        )
        self.assertEqual(_find_heading(wrong, entry), -1)

    def test_read_section_exposes_heading_precision(self) -> None:
        result = read_section(self.store, self.book_id, "1.2", max_chars=5000)
        self.assertEqual(result["boundary_precision"], "heading")
        self.assertNotIn("Alpha one", result["text"])
        self.assertNotIn("1.1 First Topic", result["text"])

    def test_glued_heading_is_trimmed_and_precision_is_safe(self) -> None:
        read_section(self.store, self.book_id, "1.2", max_chars=5000)
        cache = list(
            (self.store.book_dir(self.book_id) / "cache" / "sections").rglob("1.2.txt")
        )[0]
        original = cache.read_text(encoding="utf-8")
        cache.write_text(original.replace("1.2 Second Topic", "1.2Second Topic"), encoding="utf-8")
        result = read_section(self.store, self.book_id, "1.2", max_chars=5000)
        self.assertIn("Gamma three", result["text"])
        self.assertNotIn("1.1 First Topic", result["text"])
        result = read_section(self.store, self.book_id, "1.2", max_chars=1)
        self.assertEqual(len(result["text"]), 1)
        self.assertTrue(result["has_more"])

    def test_missing_section_is_a_clean_user_error(self) -> None:
        with self.assertRaises(UserError) as caught:
            read_section(self.store, self.book_id, "9.9")
        self.assertIn("Unknown section id", str(caught.exception))

    def test_continuing_at_end_of_last_section_completes_the_book(self) -> None:
        checkpoint(self.store, self.book_id, {"section_id": "2.1", "offset_chars": read_section(self.store, self.book_id, "2.1")["total_chars"]})
        result = continue_reading(self.store, self.book_id, max_chars=40)
        self.assertEqual(result["section_id"], "2.1")
        self.assertTrue(result["book_completed"])
        self.assertTrue(result["at_end"])
        self.assertEqual(result["text"], "")

    def test_legacy_invalid_saved_page_fails_cleanly(self) -> None:
        state = load_state(self.store, self.book_id)
        state["current"].update(
            {"location_type": "page", "section_id": None, "pdf_page": 999,
             "offset_chars": 0}
        )
        state_path(self.store, self.book_id).write_text(
            json.dumps(state), encoding="utf-8"
        )
        with self.assertRaises(UserError) as caught:
            continue_reading(self.store, self.book_id)
        self.assertIn("invalid pdf_page", str(caught.exception))


class CompanionModeTests(BaseCase):
    def test_companion_mode_cli_roundtrip_and_supplement_stack(self) -> None:
        saved = self.cli(
            "checkpoint", "--book", self.book_id, "--section", "1.2",
            "--offset", "12", "--mode", "companion",
        )
        self.assertEqual(saved["mode"], "companion")
        # A fresh process sees the persisted mode.
        resumed = self.cli("resume", "--book", self.book_id)
        self.assertEqual(resumed["mode"], "companion")
        self.assertEqual(load_state(self.store, self.book_id)["mode"], "companion")

        pushed = push_supplement(self.store, self.book_id, question="What is this prerequisite?")
        checkpoint(self.store, self.book_id, {"mode": "deep_dive"})
        pushed_deep = push_supplement(self.store, self.book_id, question="And this one?")
        checkpoint(self.store, self.book_id, {"mode": "english"})
        popped = pop_supplement(self.store, self.book_id)
        self.assertEqual(popped["mode"], "deep_dive")
        self.assertEqual(load_state(self.store, self.book_id)["mode"], "deep_dive")
        self.assertEqual(load_state(self.store, self.book_id)["current"]["offset_chars"], 12)
        self.assertEqual(pushed_deep["depth"], 2)
        popped = pop_supplement(self.store, self.book_id)
        self.assertEqual(popped["mode"], "companion")
        self.assertEqual(load_state(self.store, self.book_id)["mode"], "companion")
        self.assertEqual(load_state(self.store, self.book_id)["current"]["offset_chars"], 12)
        self.assertEqual(pushed["depth"], 1)

    def test_unknown_mode_still_rejected(self) -> None:
        with self.assertRaises(UserError):
            checkpoint(self.store, self.book_id, {"mode": "silent_lecture"})


class CliContractTests(BaseCase):
    def test_locate_returns_only_small_metadata(self) -> None:
        located = self.cli("locate", "--book", self.book_id, "--section", "1.2")
        self.assertEqual(located["section_id"], "1.2")
        self.assertEqual(located["title"], "Second Topic")
        self.assertEqual(located["pdf_pages"], [3, 4])
        self.assertEqual(located["printed_pages"], [1, 2])
        self.assertEqual(located["parent_id"], "1")
        self.assertNotIn("children", located)
        self.assertLess(len(json.dumps(located)), 220)

        by_page = self.cli("locate", "--book", self.book_id, "--pdf-page", "4")
        self.assertEqual(by_page["matches"][0]["section_id"], "1.2")
        self.assertEqual(by_page["pdf_page"], 4)

        missing = self.cli(
            "locate", "--book", self.book_id, "--section", "99.9", expect=2
        )
        self.assertIn("Unknown TOC id", missing["error"])

    def test_read_cli_has_real_continuation_fields_and_no_advance(self) -> None:
        checkpoint(self.store, self.book_id, {"section_id": "1.2", "offset_chars": 0})
        before = state_path(self.store, self.book_id).read_bytes()
        offset = 0
        parts = []
        for _ in range(100):
            piece = self.cli(
                "read", "--book", self.book_id, "--section", "1.2",
                "--start-char", str(offset), "--max-chars", "23", "--no-mark-shown",
            )
            self.assertEqual(piece["start_char"], offset)
            self.assertEqual(piece["has_more"], piece["end_char"] < piece["total_chars"])
            self.assertEqual(piece["at_end"], not piece["has_more"])
            parts.append(piece["text"])
            if piece["at_end"]:
                self.assertIsNone(piece["next_start_char"])
                break
            self.assertEqual(piece["next_start_char"], piece["end_char"])
            offset = piece["next_start_char"]
        else:
            self.fail("reading did not reach at_end")
        whole = read_section(self.store, self.book_id, "1.2", max_chars=5000)
        self.assertEqual("".join(parts), whole["text"])
        self.assertEqual(state_path(self.store, self.book_id).read_bytes(), before)

    def test_continue_no_mark_shown_is_truly_read_only_for_state(self) -> None:
        checkpoint(self.store, self.book_id, {"section_id": "1.2", "offset_chars": 0})
        before = state_path(self.store, self.book_id).read_bytes()
        result = self.cli(
            "continue", "--book", self.book_id, "--max-chars", "50", "--no-mark-shown"
        )
        self.assertEqual(state_path(self.store, self.book_id).read_bytes(), before)
        self.assertNotIn("shown_recorded", result)
        # Default continue updates only last_shown; the real checkpoint stays put.
        state_before = load_state(self.store, self.book_id)["current"]
        shown = self.cli("continue", "--book", self.book_id, "--max-chars", "50")
        self.assertTrue(shown["shown_recorded"])
        state_after = load_state(self.store, self.book_id)
        self.assertEqual(state_after["current"], state_before)
        self.assertEqual(state_after["last_shown"]["location_type"], "section")

    def test_ambiguous_continue_returns_no_text_and_marks_nothing(self) -> None:
        self.cli(
            "checkpoint", "--book", self.book_id, "--section", "1.2", "--offset", "3",
            "--anchor-type", "sentence", "--text-anchor", "a missing anchor phrase",
        )
        before = state_path(self.store, self.book_id).read_bytes()
        result = self.cli("continue", "--book", self.book_id)
        self.assertTrue(result["needs_confirmation"])
        self.assertNotIn("text", result)
        self.assertNotIn("shown_recorded", result)
        self.assertEqual(state_path(self.store, self.book_id).read_bytes(), before)

    def test_cli_checkpoint_adds_captured_context(self) -> None:
        saved = self.cli(
            "checkpoint", "--book", self.book_id, "--section", "1.2", "--offset", "90",
            "--anchor-type", "sentence", "--text-anchor", "Gamma three", "--position", "after",
        )
        self.assertTrue(saved["saved"])
        current = load_state(self.store, self.book_id)["current"]
        self.assertTrue(current["context_before"] or current["context_after"])
        self.assertEqual(len(current["text_fingerprint"]), 16)

    def test_cli_page_checkpoint_roundtrip(self) -> None:
        saved = self.cli(
            "checkpoint", "--book", self.book_id, "--location-type", "page",
            "--pdf-page", "4", "--offset", "2",
        )
        self.assertEqual(saved["offset_chars"], 2)
        continued = self.cli("continue", "--book", self.book_id)

        # persist a precisely known page cursor again because the default continue
        # only updates last_shown and should not have advanced the checkpoint.
        self.assertEqual(continued["pdf_page"], 4)
        self.assertEqual(continued["start_char"], 2)


if __name__ == "__main__":
    unittest.main()
