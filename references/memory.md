# Memory, records, and recovery

## Separation and layout

Program files live in the skill directory; personal learning data lives in `BOOKTUTOR_HOME` (default `~/Documents/BookTutor`). Nothing you learn about the user belongs in `SKILL.md`, templates, or scripts.

```text
BookTutor/
  config.json                      # defaults, schema
  learner/
    preferences.json               # preferences + learner models/evidence
    PROFILE.md                     # readable overview (created once, not canonical)
    english.md                     # observed English evidence
    vocabulary.sqlite              # cross-book vocabulary database
    .vocabulary.lock
  books/<book_id>/
    manifest.json                  # source identity, mappings, toc entries
    toc.md                         # human-readable generated index (not auto-loaded)
    state.json                     # canonical current position / mode / stack
    .state.lock
    backups/state.last.json        # previous valid state
    concepts.json                  # per-book concept status + evidence
    mistakes.jsonl                 # actual misconceptions
    cards/<section>.md              # one compact card per section
    notes/<section>.md
    history/YYYY-MM.jsonl           # append-only checkpoint/learning events
    cache/                         # regenerable: sections, pages, search, images
```

`state.json` is the single machine source of truth. `CURRENT.md` and `PROGRESS.md` templates are optional human planning notes, never a second source to overwrite from. `resume` computes the small current summary from canonical files. Preferences may be read from `preferences.json`; don't synchronise them by hand into multiple state copies.

## Four layers — read from the top only

- **L0 current position (100–250 tokens)**: book, section, PDF and printed page, character offset, anchor, last understood, unresolved, next action, mode and language support. Read `resume` at the start of a study turn.
- **L1 long-term learner (200–500 tokens)**: English support level, self-report, teaching preferences, observed evidence and unknown professional background. Load on demand; a first look at `preferences.json`/`PROFILE.md` is optional. Never assume maths/programming skill from IELTS level. Update only upon new evidence or the user's explicit preference.
- **L2 current context (300–1,000 tokens)**: the relevant section excerpt, one or a few recent cards, a handful of terms and unresolved questions. Fetch by section/term; don't dump lists.
- **L3 long history**: all completed sections, cards, vocabulary, history, notes, errors. Default: do not load. Query a bounded slice or one exact record when it genuinely matters (review, a recurring error, migration).

## exact-ish checkpoint fields

`current` contains `location_type` (`section` or `page`), `section_id` (null for a page-only position), `pdf_page` (1-based), `printed_page` (a string or null), `offset_chars`, `anchor_type`, `text_anchor`, `anchor_id`, `position` (`at|before|after`), `context_before`, `context_after`, `text_fingerprint`, `status`, `last_understood[]`, `unresolved[]`, `next_action`, `updated_at`. `offset_chars` is measured in the cleaned text of the named section when `location_type=section`, or of the PDF page when `location_type=page`; use the corresponding read result and never apply a page offset to a section or vice versa. The state also has `mode` (`reading`, `tutor`, `deep_dive`, `english`, `companion`, `practice`, `review`, `socratic`), `language_support` (`A|B|C|D` or null), `resume_stack[]`, per-section summaries, `last_shown`, and timestamps. `resume` returns only a small projection: no full context fields or long lists.

Checkpoint operations are atomic: a temporary file is written then replaced; the previous valid state goes to `backups/state.last.json`; an exclusive per-book lock prevents concurrent writers; append-only history records events. After a successful readable result, `read`, `page` and `continue` update only `last_shown`; they do not move `current`, and neither display nor `last_shown` is comprehension. Pass `--no-mark-shown` for a truly read-only call. An ambiguous `continue` returns no text and makes no `last_shown` write. Only a successful `checkpoint` or stack operation changes the real position. A new section starts at offset 0 with fresh anchor/context fields so old unresolved items don't leak into it. Repeated checkpointing the same place does not create a new card.

`resume_stack` stores the main position, `mode` and `language_support` before a supplement. `push-supplement` optionally switches to a section or PDF page for the detour; `pop-supplement` restores the exact saved main position, mode and language support. It does not delete the supplement's own notes unless intended. On invalid `state.json`, `resume`/reads/commands recover the last valid backup and log recovery; if no backup is valid, they stop and report instead of overwriting. Never manually fabricate recovery. Separate from state-file recovery, an anchor failure in `continue` returns `needs_confirmation` / `recovery_status` (`exact`, `relocated`, `ambiguous` or `invalid_offset`) and must not be auto-stepped.

Checkpoints are precise to the returned cleaned text character offset, but that offset is tied to the extraction version. Manifest stores indexing/provenance; after reindexing, `continue` checks the saved anchor. An unchanged offset or a safely shifted unique anchor can recover (`exact` or `relocated`); an offset with no anchor must still be in range; a missing, invalid or ambiguous anchor returns `needs_confirmation` with no text. Never treat a recovery as a new reading position automatically. A file hash + size/mtime detects a changed PDF: use `validate`; moving a file with the same hash is supported through `rebind`; do not silently reuse stale page mappings for a different edition.

## Vocabulary (cross-book)

SQLite table `vocabulary`, key idea `(normalized term, category, domain, sense)`. `category`: `general_academic`, `mathematical_english`, `domain` (shared selection/evidence; term identity includes context). Status: `introduced`, `familiar`, `understood`, `mastered`, `needs_review`. Fields include simple English, Chinese hint, example, source book/section, first/last seen, encounter count and evidence. `encounter_count` is only a count, never mastery. Only record useful academic/technical terms, requested words, repeated unfamiliar expressions, not every ordinary word. `vocab export` supports JSON/CSV.

## Concepts and misconceptions (per book)

`concepts.json` holds concept, status (`unseen`, `introduced`, `understood`, `applied`, `mastered`, `needs_review`), evidence, source section, first recorded/updated time. AI explanation or “continue” is not mastery; use actual evidence, no invented percentages. Only record a misconception when the learner expressed it: concept, their wording, correction, source, status `needs_verification`, created time. Review some day only if useful; never force it.

## Cards and notes

One card per section, short (~100–300 tokens normally); saving again replaces that section's card. Template fields are optional: one-sentence summary, key concepts, vocabulary/expression, formula, misconception, self-check, unresolved, source pages. Do not paste whole passages or chat history. Notes are user-owned and survive cache cleanup.

## Persistence and housekeeping

- Stop any teaching when the user asks; save a trustworthy checkpoint and report what was actually saved. There is no guaranteed platform exit hook: periodic meaningful saves reduce, but cannot eliminate, interruption loss.
- Never delete or overwrite source PDFs, progress, cards, vocabulary, concepts, mistakes or notes during cache cleanup. Cache cleanup defaults to dry-run; `--apply` removes regenerable cache only.
- Back up the whole `BookTutor` folder when desired (not the PDF unless wanted); it is plain JSON/Markdown/SQLite and portable. If changing machine/platform, point `BOOKTUTOR_HOME` or `--data-dir` to that copy. Platform skill discovery format is separate from the Python core.
- After changing the schema, keep a backup; no automatic migration should silently discard data. See the project `README.md` for backup/restore/migration commands.

### v1.1.1 cursor validation

A local cursor stores `cursor_anchor=local`, a fingerprint and up to 48 characters on each side. Unchanged text permits direct resume. Changed text requires a unique literal window. Explicit text anchors use normalized matching and require unique evidence for repeated phrases. Mode-only updates preserve the cursor. A new offset invalidates prior anchors. Old records are read without rewriting the state file.
