"""Checkpoint transitions on temporary synthetic books only."""
import random
from test_book_tutor import BaseCase
from bt_common import UserError
from bt_state import checkpoint, load_state, push_supplement, pop_supplement
from bt_reader import continue_reading, get_section_text, get_page_text
from bt_recovery import recover_position


class CursorTests(BaseCase):
    def save(self, **patch):
        return checkpoint(self.store, self.book_id, patch)

    def current(self):
        return load_state(self.store, self.book_id)["current"]

    def resume(self):
        return continue_reading(self.store, self.book_id)

    def section(self, key):
        return get_section_text(self.store, self.book_id, key)[2]

    def test_legacy_cli(self):
        self.cli("checkpoint", "--book", self.book_id, "--pdf-page", "5", "--offset", "10")
        r = self.cli("continue", "--book", self.book_id)
        self.assertEqual((r.get("pdf_page"), r["start_char"]), (5, 10))
        self.assertEqual(self.current()["status"], "reading")

    def test_move_in_section(self):
        text = self.section("1.1")
        self.save(section_id="1.1", offset_chars=text.index("Alpha"),
                  text_anchor="Alpha", anchor_type="text_anchor")
        self.save(section_id="1.1", offset_chars=text.index("Beta"))
        self.assertEqual(self.resume()["start_char"], text.index("Beta"))

    def test_new_page(self):
        self.save(location_type="page", pdf_page=5, offset_chars=10)
        self.save(location_type="page", pdf_page=4)
        self.assertEqual(self.resume()["start_char"], 0)

    def test_missing_literal(self):
        self.save(location_type="page", pdf_page=3, text_anchor="DOESNOTEXIST")
        self.assertTrue(self.resume()["needs_confirmation"])

    def test_overflow_preserves_cursor(self):
        self.save(section_id="1.1", offset_chars=2)
        old = self.current()
        for target in (dict(section_id="1.1"), dict(pdf_page=5)):
            with self.assertRaises(UserError):
                self.save(**target, offset_chars=999999)
            self.assertEqual(old, self.current())

    def test_finished_parent(self):
        self.save(section_id="1", offset_chars=len(self.section("1")))
        self.assertEqual(self.resume()["section_id"], "2.1")

    def test_auto_anchor_reextract(self):
        self.save(section_id="1.1", offset_chars=54)
        c = self.current()
        self.assertTrue(c["text_fingerprint"])
        self.assertEqual(recover_position(self.section("1.1"), c)["recovery_status"], "exact")
        moved = recover_position("prefix " + self.section("1.1"), c)
        self.assertEqual(moved["offset_chars"], 61)
        self.assertTrue(recover_position("unrelated text"*10, c)["needs_confirmation"])

    def test_mode_only(self):
        self.save(pdf_page=5, offset_chars=10)
        c = self.current()
        self.save(mode="companion")
        for key in ("cursor_anchor", "text_fingerprint", "offset_chars"):
            self.assertEqual(c[key], self.current()[key])

    def test_unequal_distance(self):
        for offset in (0, 1, 7):
            r = recover_position("same then same", dict(offset_chars=offset, text_anchor="same"))
            self.assertTrue(r["needs_confirmation"])

    def test_stack_cursor(self):
        self.save(pdf_page=5, offset_chars=10)
        push_supplement(self.store, self.book_id, question="why?", section_id="1.2", offset_chars=3)
        self.assertEqual(self.resume()["start_char"], 3)
        pop_supplement(self.store, self.book_id)
        self.assertEqual(self.resume()["start_char"], 10)

    def test_random_transitions(self):
        rng = random.Random(111)
        for _ in range(50):
            if rng.randrange(2):
                key = rng.choice(["1.1", "1.2", "2.1"])
                target = {"section_id": key}
                text = self.section(key)
            else:
                page = rng.choice([3, 4, 5])
                target = {"pdf_page": page}
                text = get_page_text(self.store, self.book_id, page)[1]
            offset = rng.randrange(len(text))
            self.save(**target, offset_chars=offset)
            r = self.resume()
            self.assertEqual(r["start_char"], offset)
            self.assertEqual(r["text"], text[offset:])

    def test_old_mislabeled_page_is_read_without_rewrite(self):
        import json
        from bt_state import default_state, state_path
        old = default_state(self.book_id)
        old["current"].update(pdf_page=5, offset_chars=10)
        path = state_path(self.store, self.book_id)
        data = json.dumps(old).encode()
        path.write_bytes(data)
        r = self.resume()
        self.assertEqual((r["pdf_page"], r["start_char"]), (5, 10))
        self.assertEqual(path.read_bytes(), data)

    def test_explicit_anchor_inferred(self):
        self.save(section_id="1.1", text_anchor="Beta")
        self.assertEqual(self.resume()["start_char"], self.section("1.1").index("Beta"))

    def test_duplicate_without_matching_context(self):
        r = recover_position("Beta Alpha Beta", dict(offset_chars=0, text_anchor="Beta",
                                                     context_before="absent"))
        self.assertTrue(r["needs_confirmation"])

    def test_fingerprint_disambiguates_unchanged_local_window(self):
        import hashlib
        text = "a" * 200
        pos = dict(cursor_anchor="local", context_before="a"*48, context_after="a"*48,
                   offset_chars=50, text_fingerprint=hashlib.sha256(text.encode()).hexdigest()[:16])
        self.assertEqual(recover_position(text, pos)["offset_chars"], 50)
        self.assertTrue(recover_position("b" + text, pos)["needs_confirmation"])

    def test_same_section_mode_update_keeps_page(self):
        self.save(section_id="1.2", pdf_page=4, offset_chars=5)
        self.save(section_id="1.2", mode="companion")
        self.assertEqual(self.current()["pdf_page"], 4)
