"""Self-contained tests for book-tutor. No real learner data is touched."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

from bt_common import Store, UserError, file_lock, sha256_file  # noqa: E402
from bt_index import (  # noqa: E402
    build_page_mappings,
    index_book,
    int_to_roman,
    parse_page_spec,
    parse_toc_lines,
    pdf_for_printed,
    printed_label_for_pdf,
    register_book,
    roman_to_int,
    validate_book,
)
from bt_learning import (  # noqa: E402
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
from bt_reader import (  # noqa: E402
    cache_stats,
    clean_cache,
    continue_reading,
    get_section_text,
    next_leaf_after,
    read_page,
    read_section,
    render_cache,
    search_book,
)
from bt_state import (  # noqa: E402
    checkpoint,
    ensure_learner_documents,
    load_state,
    pop_supplement,
    push_supplement,
    record_last_shown,
    resume_summary,
)


def make_pdf(path: Path) -> None:
    """Create a five-page book with roman + arabic labels and no outline."""
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()

    def page(lines: list[str]) -> None:
        pdf_page = doc.new_page()
        y = 72
        for line in lines:
            pdf_page.insert_text((72, y), line, fontsize=13)
            y += 24

    page(["Synthetic Textbook"])
    page(
        [
            "This is page i",
            "Contents",
            "1 First Chapter 1",
            "1.1 First Topic ...... 1",
            "1.2 Second Topic ...... 1",
            "2 Next Chapter 3",
            "2.1 Final Topic ...... 3",
        ]
    )
    page(
        [
            "This is page 1",
            "1 First Chapter",
            "1.1 First Topic",
            "Alpha one. Beta two.",
            "1.2 Second Topic",
            "Gamma three.",
        ]
    )
    page(["This is page 2", "Delta four."])
    page(["This is page 3", "2 Next Chapter", "2.1 Final Topic", "Epsilon five."])
    doc.save(path)
    doc.close()


class BaseCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="bt-unittest-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.pdf = self.tmp / "source 材料" / "小书 test.pdf"
        make_pdf(self.pdf)
        self.store = Store(self.tmp / "学习 数据")
        self.store.init()
        ensure_learner_documents(self.store)
        registered = register_book(
            self.store, str(self.pdf), book_id="synthetic-textbook", title="Synthetic Textbook"
        )
        self.book_id = registered["book_id"]
        index_book(self.store, self.book_id, toc_pages="2")

    def cli(self, *args: str, expect: int = 0) -> dict:
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "book_tutor.py"), "--data-dir", str(self.store.root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, expect, completed.stderr[:1200])
        if expect == 0:
            self.assertEqual(completed.stderr, "")
            return json.loads(completed.stdout)
        return json.loads(completed.stderr)


class NumberingAndParsingTests(unittest.TestCase):
    def test_roman_roundtrip(self) -> None:
        for number in (1, 4, 9, 14, 40, 90, 199, 444):
            self.assertEqual(roman_to_int(int_to_roman(number)), number)
        self.assertEqual(roman_to_int("XIX"), 19)
        with self.assertRaises(ValueError):
            roman_to_int("not roman")

    def test_page_spec_and_boundaries(self) -> None:
        self.assertEqual(parse_page_spec("3-4, 6, 4"), [3, 4, 6])
        with self.assertRaises(UserError):
            parse_page_spec("10-2")
        with self.assertRaises(UserError):
            parse_page_spec("2-99", page_count=5)

    def test_toc_parsing_parts_glued_numbers_and_parents(self) -> None:
        parsed = parse_toc_lines(
            [
                (
                    2,
                    "Contents\nPart I Probability\n1 Probability 1\n"
                    "1.1 Introduction ...... 3\n1.2 Sample Spaces ...... 4\n"
                    "1.10Bibliographic ...... 9\nPart II Models\n"
                    "2 Statistical Models 10\n2.1Parametric Models ...... 11\n"
                    "2.13Exercises ...... 20\nUnreadable front matter line",
                )
            ]
        )
        entries = parsed["entries"]
        ids = [entry["id"] for entry in entries]
        self.assertEqual(
            ids,
            ["part-i", "1", "1.1", "1.2", "1.10", "part-ii", "2", "2.1", "2.13"],
        )
        by_id = {entry["id"]: entry for entry in entries}
        self.assertEqual(by_id["1"]["parent_id"], "part-i")
        self.assertEqual(by_id["1.1"]["parent_id"], "1")
        self.assertEqual(by_id["1.10"]["title"], "Bibliographic")
        self.assertEqual(by_id["2.13"]["parent_id"], "2")
        self.assertEqual(by_id["1.2"]["type"], "section")
        self.assertEqual(by_id["1"]["type"], "chapter")
        self.assertIn("Unreadable front matter line", parsed["unknown"][0])

    def test_mapping_groups_numbering_and_gaps(self) -> None:
        observations = [
            {"pdf_page": 2, "printed_label": "i", "printed_value": 1, "numbering": "roman", "offset": 1},
            {"pdf_page": 3, "printed_label": "1", "printed_value": 1, "numbering": "arabic", "offset": 2},
            {"pdf_page": 4, "printed_label": "2", "printed_value": 2, "numbering": "arabic", "offset": 2},
            {"pdf_page": 7, "printed_label": "3", "printed_value": 3, "numbering": "arabic", "offset": 4},
        ]
        segments = build_page_mappings(observations)
        self.assertEqual(len(segments), 3)
        self.assertEqual(segments[0]["numbering"], "roman")
        self.assertEqual(segments[1]["pdf_page_start"], 3)
        self.assertEqual(segments[1]["pdf_page_end"], 4)
        manifest = {"page_mappings": segments}
        self.assertEqual(pdf_for_printed(manifest, "i"), 2)
        self.assertEqual(pdf_for_printed(manifest, 2), 4)
        self.assertEqual(printed_label_for_pdf(manifest, 4), "2")
        self.assertEqual(printed_label_for_pdf(manifest, 7), "3")
        self.assertIsNone(pdf_for_printed(manifest, "iv"))

    def test_lock_contention_reports_clean_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bt-lock-") as folder:
            lock = Path(folder) / "state.lock"
            errors: list[BaseException] = []
            with file_lock(lock):
                def worker() -> None:
                    try:
                        with file_lock(lock, timeout=0.15):
                            pass
                    except BaseException as exc:  # record for assertion below
                        errors.append(exc)

                thread = threading.Thread(target=worker)
                thread.start()
                thread.join(timeout=2)
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], UserError)
            self.assertIn("being updated", str(errors[0]))


class SyntheticBookTests(BaseCase):
    def test_registration_index_and_validation(self) -> None:
        manifest = self.store.load_manifest(self.book_id)
        self.assertEqual(manifest["page_count"], 5)
        self.assertEqual(len(manifest["parts"]), 0)
        self.assertEqual([item["id"] for item in manifest["chapters"]], ["1", "2"])
        self.assertEqual(
            [item["id"] for item in manifest["sections"]], ["1.1", "1.2", "2.1"]
        )
        self.assertEqual(manifest["toc_pages"], [2])
        self.assertEqual(manifest["body_start_pdf_page"], 3)
        self.assertEqual(manifest["body_end_pdf_page"], 5)
        self.assertEqual(
            [(item["numbering"], item["pdf_page_start"], item["pdf_page_end"]) for item in manifest["page_mappings"]],
            [("roman", 2, 2), ("arabic", 3, 5)],
        )
        self.assertEqual(manifest["validation_status"], "verified")
        self.assertTrue(validate_book(self.store, self.book_id)["valid"])

    def test_pdf_matches_toc_and_titles(self) -> None:
        manifest = self.store.load_manifest(self.book_id)
        by_id = {entry["id"]: entry for entry in manifest["entries"]}
        self.assertEqual(by_id["1.1"]["pdf_page_start"], 3)
        self.assertEqual(by_id["1.2"]["pdf_page_start"], 3)
        self.assertEqual(by_id["2.1"]["pdf_page_start"], 5)
        self.assertEqual(manifest["entries"][1]["validation_status"], "verified")

    def test_section_trim_keeps_same_page_boundaries(self) -> None:
        _, _, first = get_section_text(self.store, self.book_id, "1.1")
        _, _, second = get_section_text(self.store, self.book_id, "1.2")
        self.assertIn("1.1 First Topic", first)
        self.assertIn("Alpha one", first)
        self.assertNotIn("1.2 Second Topic", first)
        self.assertNotIn("1 First Chapter", first)
        self.assertIn("1.2 Second Topic", second)
        self.assertIn("Gamma three", second)
        self.assertIn("Delta four", second)
        self.assertNotIn("2 Next Chapter", second)

    def test_read_section_paging_and_limits(self) -> None:
        whole = read_section(self.store, self.book_id, "1.2", max_chars=5000)
        self.assertLessEqual(whole["total_chars"], 5000)
        self.assertTrue(whole["at_end"])
        pieces = []
        offset = 0
        while True:
            piece = read_section(
                self.store, self.book_id, "1.2", start_char=offset, max_chars=23
            )
            self.assertLessEqual(len(piece["text"]), 23)
            pieces.append(piece["text"])
            if not piece["has_more"]:
                break
            offset = piece["end_char"]
        self.assertEqual("".join(pieces), whole["text"])
        with self.assertRaises(UserError):
            read_section(self.store, self.book_id, "1.2", max_chars=0)
        with self.assertRaises(UserError):
            read_section(self.store, self.book_id, "1.2", max_chars=20001)
        with self.assertRaises(UserError):
            read_section(self.store, self.book_id, "1.2", start_char=-1)

    def test_page_reading_plain_and_layout(self) -> None:
        page = read_page(self.store, self.book_id, 4, max_chars=1000)
        self.assertEqual(page["printed_page"], "2")
        self.assertIn("Delta four", page["text"])
        layout = read_page(self.store, self.book_id, 4, max_chars=1000, mode="layout")
        self.assertIn("Delta four", layout["text"])
        with self.assertRaises(UserError):
            read_page(self.store, self.book_id, 999)

    def test_continue_starts_and_advances_to_a_leaf(self) -> None:
        first = continue_reading(self.store, self.book_id, max_chars=50)
        self.assertEqual(first["section_id"], "1")
        checkpoint(
            self.store,
            self.book_id,
            {"section_id": "1.2", "offset_chars": read_section(self.store, self.book_id, "1.2")["total_chars"], "status": "reading"},
        )
        second = continue_reading(self.store, self.book_id, max_chars=50)
        self.assertEqual(second["section_id"], "2.1")
        manifest = self.store.load_manifest(self.book_id)
        self.assertEqual(next_leaf_after(manifest, "1.2"), "2.1")
        self.assertIsNone(next_leaf_after(manifest, "2.1"))

    def test_search_is_bounded_and_skips_toc(self) -> None:
        result = search_book(self.store, self.book_id, "Second Topic", limit=2, context_chars=70)
        self.assertLessEqual(result["returned"], 2)
        self.assertTrue(result["results"])
        self.assertTrue(all(item["pdf_page"] != 2 for item in result["results"]))
        self.assertEqual(result["toc_pages_excluded"], [2])
        self.assertEqual(search_book(self.store, self.book_id, "Contents")["returned"], 0)
        with self.assertRaises(UserError):
            search_book(self.store, self.book_id, "   ")

    def test_render_on_demand_and_cache(self) -> None:
        first = render_cache(self.store, self.book_id, 4, dpi=72)
        image = Path(first["path"])
        self.assertTrue(image.is_file())
        self.assertGreater(image.stat().st_size, 100)
        self.assertFalse(first["cached"])
        second = render_cache(self.store, self.book_id, 4, dpi=72)
        self.assertTrue(second["cached"])
        self.assertEqual(image, Path(second["path"]))
        self.assertIn("png", image.suffix)

    def test_cache_clean_is_safe(self) -> None:
        read_section(self.store, self.book_id, "1.1", max_chars=100)
        render_cache(self.store, self.book_id, 4, dpi=72)
        search_book(self.store, self.book_id, "Alpha", limit=1)
        checkpoint(self.store, self.book_id, {"section_id": "1.1", "offset_chars": 7})
        save_card(self.store, self.book_id, "1.1", "Card survives cleanup")
        save_note(self.store, self.book_id, "1.1", "Note survives cleanup")
        before_state = (self.store.book_dir(self.book_id) / "state.json").read_bytes()
        before_card = (self.store.book_dir(self.book_id) / "cards" / "1.1.md").read_bytes()
        before_hash = sha256_file(self.pdf)
        self.assertGreater(cache_stats(self.store, self.book_id)["total_bytes"], 0)
        dry = clean_cache(self.store, self.book_id, dry_run=True)
        self.assertTrue(dry["dry_run"])
        self.assertGreater(cache_stats(self.store, self.book_id)["total_bytes"], 0)
        applied = clean_cache(self.store, self.book_id, dry_run=False)
        self.assertFalse(applied["dry_run"])
        self.assertEqual(cache_stats(self.store, self.book_id)["total_bytes"], 0)
        self.assertEqual((self.store.book_dir(self.book_id) / "state.json").read_bytes(), before_state)
        self.assertEqual((self.store.book_dir(self.book_id) / "cards" / "1.1.md").read_bytes(), before_card)
        self.assertEqual(sha256_file(self.pdf), before_hash)

    def test_changed_pdf_is_refused_and_then_restored(self) -> None:
        manifest = self.store.load_manifest(self.book_id)
        original_mtime = self.pdf.stat().st_mtime_ns
        os.utime(self.pdf, ns=(original_mtime + 2_000_000_000, original_mtime + 2_000_000_000))
        try:
            with self.assertRaisesRegex(UserError, "changed since it was registered"):
                read_section(self.store, self.book_id, "1.1")
        finally:
            os.utime(self.pdf, ns=(manifest["file_mtime_ns"], manifest["file_mtime_ns"]))

    def test_manifest_does_not_modify_source_pdf(self) -> None:
        before = sha256_file(self.pdf)
        self.assertEqual(self.store.load_manifest(self.book_id)["file_hash"], hashlib.sha256(self.pdf.read_bytes()).hexdigest())
        self.assertEqual(sha256_file(self.pdf), before)


class StateTests(BaseCase):
    def test_checkpoint_resume_and_last_shown_are_distinct(self) -> None:
        saved = checkpoint(
            self.store,
            self.book_id,
            {
                "section_id": "1.2",
                "offset_chars": 12,
                "anchor_type": "definition",
                "anchor_id": "1.7",
                "text_anchor": "Gamma three",
                "position": "after",
                "status": "paused",
                "mode": "tutor",
                "language_support": "C",
                "last_understood": ["sample space"],
                "unresolved": ["Why does this hold?"],
                "next_action": "Resume after the definition.",
            },
        )
        self.assertTrue(saved["saved"])
        state = load_state(self.store, self.book_id)
        self.assertEqual(state["current"]["offset_chars"], 12)
        state_before = json.dumps(state["current"], sort_keys=True)
        record_last_shown(self.store, self.book_id, section_id="1.1", pdf_page=3, end_char=50)
        after = load_state(self.store, self.book_id)
        self.assertEqual(json.dumps(after["current"], sort_keys=True), state_before)
        self.assertEqual(after["last_shown"]["end_char"], 50)
        summary = resume_summary(self.store, self.book_id)
        self.assertEqual(summary["current"]["section_id"], "1.2")
        self.assertEqual(summary["current"]["anchor_id"], "1.7")
        self.assertEqual(summary["current"]["unresolved"], ["Why does this hold?"])
        self.assertEqual(summary["mode"], "tutor")
        self.assertEqual(summary["language_support"], "C")

    def test_new_section_resets_old_context(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {"section_id": "1.1", "unresolved": ["old"], "last_understood": ["old"], "status": "completed"},
        )
        checkpoint(self.store, self.book_id, {"section_id": "1.2"})
        current = load_state(self.store, self.book_id)["current"]
        self.assertEqual(current["section_id"], "1.2")
        self.assertEqual(current["unresolved"], [])
        self.assertEqual(current["last_understood"], [])
        self.assertEqual(current["offset_chars"], 0)
        self.assertEqual(current["status"], "reading")
        self.assertEqual(current["pdf_page"], 3)  # printed page 1 of the fixture

    def test_invalid_checkpoint_values(self) -> None:
        with self.assertRaises(UserError):
            checkpoint(self.store, self.book_id, {"section_id": "does-not-exist"})
        with self.assertRaises(UserError):
            checkpoint(self.store, self.book_id, {"offset_chars": -3})
        with self.assertRaises(UserError):
            checkpoint(self.store, self.book_id, {"mode": "lecture"})
        with self.assertRaises(UserError):
            checkpoint(self.store, self.book_id, {"language_support": "Z"})

    def test_corrupt_state_recovers_from_last_valid_backup(self) -> None:
        checkpoint(self.store, self.book_id, {"section_id": "1.1", "offset_chars": 5})
        checkpoint(self.store, self.book_id, {"offset_chars": 11})
        path = self.store.book_dir(self.book_id) / "state.json"
        path.write_text("{not json", encoding="utf-8")
        recovered = load_state(self.store, self.book_id)
        self.assertEqual(recovered["current"]["offset_chars"], 5)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["current"]["offset_chars"], 5)

    def test_corrupt_state_without_backup_is_not_overwritten(self) -> None:
        path = self.store.book_dir(self.book_id) / "state.json"
        path.write_text("{bad", encoding="utf-8")
        with self.assertRaisesRegex(UserError, "no valid backup"):
            load_state(self.store, self.book_id)
        self.assertEqual(path.read_text(encoding="utf-8"), "{bad")

    def test_supplement_stack_returns_exact_main_position(self) -> None:
        checkpoint(
            self.store,
            self.book_id,
            {"section_id": "1.2", "offset_chars": 17, "text_anchor": "Gamma", "unresolved": ["main question"]},
        )
        pushed = push_supplement(self.store, self.book_id, question="What is a logarithm?")
        self.assertEqual(pushed["depth"], 1)
        self.assertEqual(load_state(self.store, self.book_id)["current"]["offset_chars"], 17)
        pushed2 = push_supplement(self.store, self.book_id, question="A nested prerequisite")
        self.assertEqual(pushed2["depth"], 2)
        popped = pop_supplement(self.store, self.book_id)
        self.assertEqual(popped["depth"], 1)
        restored = pop_supplement(self.store, self.book_id)
        self.assertEqual(restored["section_id"], "1.2")
        self.assertEqual(restored["offset_chars"], 17)
        current = load_state(self.store, self.book_id)["current"]
        self.assertEqual(current["unresolved"], ["main question"])
        self.assertEqual(current["text_anchor"], "Gamma")
        with self.assertRaisesRegex(UserError, "stack is empty"):
            pop_supplement(self.store, self.book_id)


class LearningTests(BaseCase):
    def test_vocabulary_upsert_lookup_and_pagination(self) -> None:
        first = vocab_upsert(
            self.store,
            {
                "term": "Likelihood",
                "category": "domain",
                "simple_english": "A function used to compare parameter values.",
                "chinese_hint": "似然",
                "source_section": "1.1",
            },
        )
        self.assertEqual(first["action"], "created")
        self.assertEqual(first["record"]["encounter_count"], 1)
        again = vocab_upsert(self.store, {"term": " likelihood ", "category": "domain"})
        self.assertEqual(again["action"], "updated")
        self.assertEqual(again["record"]["encounter_count"], 1)
        counted = vocab_upsert(
            self.store, {"term": "LIKELIHOOD", "category": "domain"}, count_encounter=True
        )
        self.assertEqual(counted["record"]["encounter_count"], 2)
        second = vocab_upsert(
            self.store,
            {"term": "likelihood", "category": "domain", "domain": "statistics", "sense": "statistical"},
        )
        self.assertNotEqual(second["record"]["id"], first["record"]["id"])
        lookup = vocab_lookup(self.store, "LIKELIHOOD", limit=1)
        self.assertEqual(lookup["count"], 1)
        self.assertEqual(len(lookup["matches"]), 1)
        listed = vocab_list(self.store, limit=1)
        self.assertEqual(listed["count"], 1)
        self.assertEqual(listed["total"], 2)
        self.assertTrue(listed["has_more"])

    def test_vocabulary_update_validation_and_export(self) -> None:
        record = vocab_upsert(
            self.store, {"term": "estimator", "category": "domain", "domain": "statistics"}
        )["record"]
        updated = vocab_update(
            self.store,
            record["id"],
            status="familiar",
            evidence="Recognized it in a worked example.",
            count_encounter=True,
        )["record"]
        self.assertEqual(updated["status"], "familiar")
        self.assertEqual(updated["encounter_count"], 2)
        with self.assertRaises(UserError):
            vocab_upsert(self.store, {"term": "x", "category": "unknown"})
        with self.assertRaises(UserError):
            vocab_update(self.store, record["id"], status="perfect")
        self.assertEqual(vocab_stats(self.store)["total"], 1)
        json_target = self.tmp / "导出 files" / "vocab.json"
        self.assertEqual(vocab_export(self.store, str(json_target))["count"], 1)
        self.assertEqual(json.loads(json_target.read_text(encoding="utf-8"))[0]["term"], "estimator")
        csv_target = self.tmp / "导出 files" / "vocab.csv"
        vocab_export(self.store, str(csv_target), fmt="csv")
        with csv_target.open(encoding="utf-8", newline="") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual(rows[0]["chinese_hint"], "")

    def test_concepts_and_misconceptions(self) -> None:
        first = concept_record(
            self.store, self.book_id, "sample space", "introduced", source_section="1.1"
        )
        second = concept_record(
            self.store,
            self.book_id,
            "Sample Space",
            "understood",
            evidence="Explained all possible outcomes in their own words.",
            source_section="1.1",
        )
        self.assertEqual(first["first_recorded"], second["first_recorded"])
        listed = concept_list(self.store, self.book_id)
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["concepts"][0]["status"], "understood")
        with self.assertRaises(UserError):
            concept_record(self.store, self.book_id, "bad concept", "expert")
        mistake = misconception_add(
            self.store,
            self.book_id,
            "independence",
            "Mutually exclusive means independent.",
            correction="For positive-probability events, mutual exclusivity implies dependence.",
        )
        self.assertEqual(mistake["status"], "needs_verification")
        self.assertEqual(len(misconception_list(self.store, self.book_id)["misconceptions"]), 1)

    def test_cards_and_notes_are_compact_and_replaceable(self) -> None:
        save_card(self.store, self.book_id, "1.1", "first card")
        save_card(self.store, self.book_id, "1.1", "second card")
        self.assertEqual(len(list_cards(self.store, self.book_id)["cards"]), 1)
        self.assertEqual(get_card(self.store, self.book_id, "1.1")["content"], "second card")
        with self.assertRaises(UserError):
            save_card(self.store, self.book_id, "1.1", "   ")
        with self.assertRaisesRegex(UserError, "No saved card"):
            get_card(self.store, self.book_id, "9.9")
        save_note(self.store, self.book_id, "1.1", "own note Ω")
        self.assertEqual(get_note(self.store, self.book_id, "1.1")["content"], "own note Ω")
        with self.assertRaisesRegex(UserError, "No note"):
            get_note(self.store, self.book_id, "9.9")

    def test_learning_data_lives_outside_skill(self) -> None:
        vocab_upsert(self.store, {"term": "sample space"})
        self.assertTrue((self.store.root / "learner" / "vocabulary.sqlite").is_file())
        self.assertTrue((self.store.root / "books" / self.book_id / "manifest.json").is_file())
        self.assertFalse((ROOT / "learner").exists())
        self.assertFalse((ROOT / "books").exists())


class CliTests(BaseCase):
    def test_doctor_and_no_warning_noise(self) -> None:
        result = self.cli("doctor")
        self.assertEqual(result["registered_books"], 1)
        self.assertEqual(result["pypdf"], "6.21.4")
        self.assertTrue(result["data_writable"])

    def test_cli_toc_is_bounded(self) -> None:
        chapters = self.cli("toc", "--book", self.book_id)
        self.assertEqual(chapters["chapters_count"], 2)
        self.assertEqual(chapters["returned"], 2)
        children = self.cli("toc", "--book", self.book_id, "--chapter", "1")
        self.assertEqual([item["id"] for item in children["children"]], ["1.1", "1.2"])
        self.assertEqual(len(children["children"]), 2)

    def test_cli_checkpoint_resume_and_read(self) -> None:
        saved = self.cli(
            "checkpoint",
            "--book",
            self.book_id,
            "--section",
            "1.2",
            "--offset",
            "6",
            "--anchor-type",
            "text_anchor",
            "--text-anchor",
            "Gamma three",
            "--position",
            "before",
            "--next-action",
            "Read the second sentence.",
            "--understood",
            "sample space",
            "--unresolved",
            "An open question?",
        )
        self.assertTrue(saved["saved"])
        summary = self.cli("resume", "--book", self.book_id)
        self.assertEqual(summary["current"]["offset_chars"], 6)
        self.assertEqual(summary["current"]["text_anchor"], "Gamma three")
        self.assertEqual(summary["current"]["next_action"], "Read the second sentence.")
        result = self.cli("read", "--book", self.book_id, "--section", "1.2", "--max-chars", "80")
        self.assertLessEqual(len(result["text"]), 80)

    def test_cli_errors_are_concise_and_nonzero(self) -> None:
        bad_read = self.cli(
            "read", "--book", self.book_id, "--section", "1.2", "--max-chars", "0", expect=2
        )
        self.assertIn("max_chars", bad_read["error"])
        bad_book = self.cli("toc", "--book", "absent-book", expect=2)
        self.assertIn("Unknown book", bad_book["error"])
        completed = subprocess.run(
            [sys.executable, str(SCRIPTS / "book_tutor.py"), "--data-dir", str(self.store.root), "read", "--book", self.book_id],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 2)
        self.assertIn("required", completed.stderr)

    def test_cli_rebind_moved_pdf_with_unicode_and_space_path(self) -> None:
        moved = self.tmp / "移动后 的书" / "another copy.pdf"
        moved.parent.mkdir(parents=True)
        shutil.copy2(self.pdf, moved)
        result = self.cli("rebind", "--book", self.book_id, "--pdf", str(moved))
        self.assertTrue(result["same_hash"])
        self.assertTrue(Path(result["source_path"]).is_file())
        self.assertEqual(read_section(self.store, self.book_id, "1.1")["section_id"], "1.1")
        # The previous source was not deleted by rebind.
        self.assertTrue(self.pdf.is_file())
        manifest = self.store.load_manifest(self.book_id)
        self.assertEqual(Path(manifest["source_path"]), moved.resolve())
        os.utime(moved, ns=(manifest["file_mtime_ns"], manifest["file_mtime_ns"]))
        self.assertIn("Alpha one", read_section(self.store, self.book_id, "1.1")["text"])

    def test_cli_rebind_refuses_different_content(self) -> None:
        other = self.tmp / "different.pdf"
        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "Different document")
        doc.save(other)
        doc.close()
        error = self.cli("rebind", "--book", self.book_id, "--pdf", str(other), expect=2)
        self.assertIn("hash differs", error["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
