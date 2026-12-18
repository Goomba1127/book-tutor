# CLI recipes (for the tutor, not something the learner memorizes)

The learner uses natural language; the assistant runs these. Example setup in a shell:

```bash
SKILL="${DSH_HOME:-$HOME/.dsh}/skills/book-tutor"
PY="${BOOKTUTOR_PY:-$SKILL/.venv/bin/python}"
bt() { "$PY" "$SKILL/scripts/book_tutor.py" "$@"; }
```

`--data-dir` or `BOOKTUTOR_HOME` chooses the learning-data root. Global flags go **before** the subcommand (`bt --pretty books`). Output is compact JSON by default; `--pretty` is for humans. Commands return structured errors and a nonzero status when possible. Read only the compact fields needed.

## First run / a new book

```bash
bt doctor
bt books
bt register --pdf "/path/with spaces/教材.pdf"             # choose slug id from output
bt index --book all-of-statistics --toc-pages 10-16          # PDF page numbers, not printed pages
bt validate --book all-of-statistics
bt stats --book all-of-statistics
```

`register` reads basic PDF metadata and page count; it does not teach or index. It stores a full hash by default (optional `--fast-hash` skips the initial hash; validate detects changes later). Ask for title/author if metadata is absent; optional `--book-id`, `--title`, `--author`. If the chosen id already exists, `register` refuses to overwrite it: use the existing id (e.g. `books`/`resume`), or pass a distinct `--book-id` for another file. The source PDF remains in place.

`index` tries embedded outline/bookmarks when no TOC pages are supplied. A book without outline can use `--toc-pages` (e.g. the PDF pages where the printed contents live), then parses chapter/section patterns, identifies parts, and detects printed→PDF page mappings from observed page labels. It may also infer missing part bounds. Use `--body-end-pdf` if the body range cannot be inferred. Entries start unvalidated until observations confirm mapping; low-confidence indexes report it and `--require-high-confidence` makes that an error. Re-run without `--toc-pages` for books with usable bookmarks. Do not make the model read the book to build an index. With an unsupported layout, use page mode and report the limitation rather than trust a bad TOC.

## Find and read the smallest useful unit

```bash
bt resume --book all-of-statistics
bt toc --book all-of-statistics                         # chapter/part overview
bt toc --book all-of-statistics --chapter 1              # one chapter's child entries
bt locate --book all-of-statistics --section 1.2         # only title + page fields
bt locate --book all-of-statistics --pdf-page 27 --limit 5
bt read --book all-of-statistics --section 1.2 --max-chars 1200
bt read --book all-of-statistics --section 1.2 --start-char 1200 --max-chars 1200
bt page --book all-of-statistics --pdf-page 24 --max-chars 900
bt continue --book all-of-statistics --max-chars 900
bt search --book all-of-statistics --query "conditional probability" --limit 2 --context-chars 180
bt render --book all-of-statistics --pdf-page 24 --output /tmp/page24.png
```

`locate` is the smallest lookup: `--section ID` returns `section_id`, `title`, `type`, `pdf_pages`, `printed_pages` (plus `parent_id` when known); `--pdf-page N` returns up to `--limit` short matches, most specific first. It does not read the TOC or source text. Use it for Companion mode or a page-number question instead of loading a TOC slice.

`read` supports `--section` or `--pdf-page` (mutually exclusive; prefer `page` for a page). `page` supports a page chunk. `--mode layout` requests layout-preserving extraction when plain text is out of order (an approximation; not proof of exact formula structure). Every chunk has `start_char`, `end_char`, `next_start_char`, `total_chars`, `has_more`, `at_end` and `boundary_type`; use `next_start_char` as the next `--start-char`, and stop when it is null. `boundary_precision` (`heading` or `page`) says how trustworthy the section start is; page-level ranges may contain neighboring-section edge text. `partial_structure` warns a definition/proof block was cut across chunks. `read`/`page` default to updating only `last_shown` after success; `--no-mark-shown` makes them read-only for state.

`continue` reads the real saved `current` checkpoint, in section or page mode. It sets `resumed_from_checkpoint`; at a section/page end it advances to the next leaf/page and sets `book_completed` at the end of the book. Anchored positions are checked: an exact or safely relocated cursor returns readable text with `recovery_status`; an ambiguous/missing anchor returns `needs_confirmation: true` and no text. By default a readable continue updates only `last_shown`; the true checkpoint stays put. `--no-mark-shown` makes the call truly read-only. Only a successful `checkpoint` or stack operation changes the real position. An invalid saved page or negative offset is a clear error, not a traceback.

`search` is local over cached text, skips TOC pages for hits, returns a little context and identifiers. It is a pointer for pulling a properly bounded excerpt, not a replacement for reading a proof's surrounding assumptions. `render` writes one PNG path (dpis 24–300; optional `--clip X0 Y0 X1 Y1` in PDF points) and returns metadata, not the image; inspect that page with an image-capable tool. The default `--output` is inside a cache directory. Never render all pages.

## Save the right position

Prefer a JSON patch when several fields are involved (`--input` accepts only an object ≤100 KB):

```bash
cat > /tmp/checkpoint.json <<'JSON'
{
  "section_id": "1.2",
  "offset_chars": 1234,
  "pdf_page": 24,
  "anchor_type": "definition",
  "anchor_id": "1.5",
  "text_anchor": "Let A and B be two events",
  "position": "after",
  "status": "paused",
  "last_understood": ["conditional probability"],
  "unresolved": ["why independence is not disjointness"],
  "next_action": "continue after Definition 1.5",
  "mode": "tutor",
  "language_support": "B"
}
JSON
bt checkpoint --book all-of-statistics --input /tmp/checkpoint.json
```

The fields can instead be given as flags: `--section ID --offset N --pdf-page N --printed-page LABEL --anchor-type TYPE --text-anchor "..." --anchor-id ID --position at|before|after --status ... --next-action ... --mode MODE --language-support A|B|C|D`, with repeatable `--understood` and `--unresolved` (each supplied list replaces the previous list). Flags override the same keys from `--input`. For a new section, explicitly reset stale last_understood/unresolved/next_action using lists / an empty string if needed.

`read` is NOT a checkpoint and displaying material does NOT mean understanding. Record a pause only when the learner requests it or after a meaningful agreed segment. `location_type` is `section` (use `--section ID`) or `page` (use `--location-type page --pdf-page N`). `offset_chars` refers to the cleaned text of that section or page according to `location_type`; use `start_char`/`end_char` from that mode's read result and the same extraction version. For section checkpoints, `text_anchor` + anchor type/id/position provide a semantic fallback. A checkpoint saves nearby `context_before`/`context_after` and a short fingerprint automatically, so continue can distinguish a moved offset from a changed passage. A `needs_confirmation` result must be resolved before teaching; do not auto-step from it. `--mode`: reading, tutor, deep_dive, english, companion, practice, review, socratic. In Companion mode the learner reads their own PDF; the tutor keeps the checkpoint and uses `resume`/`locate` only, unless asked a direct question. Language support is per state; details in `teaching.md`.

Supplement (prerequisite detour) examples:

```bash
bt push-supplement --book all-of-statistics --question "logarithm derivative"
# optionally also --section SECTION --pdf-page N --offset N to move into a section/page
# teach only what is needed, with the same small-output discipline
bt pop-supplement --book all-of-statistics
```

`push-supplement` copies the current main position, mode and language support to `resume_stack`; adding section/pdf-page switches the working position to that supplement, not the main checkpoint. `pop-supplement` restores the saved frame exactly (including the mode saved just before the push). Nesting works. Don't push for an ordinary aside that needs no position change; keep supplements purposeful.

## Records and bounded queries

```bash
bt card save --book all-of-statistics --section 1.2 --file /tmp/card.md  # or --content "..."
bt card get --book all-of-statistics --section 1.2
bt card list --book all-of-statistics --limit 5
bt note save --book all-of-statistics --section 1.2 --content "..."
bt note get --book all-of-statistics --section 1.2

bt vocab lookup --term likelihood --limit 5
bt vocab list --source-book all-of-statistics --limit 10 --offset 0
bt vocab add --term "likelihood" --category domain --status introduced \
  --simple-english "..." --chinese-hint "..." --source-book all-of-statistics --source-section 1.2
bt vocab update --id 1 --status familiar --evidence "..." --count-encounter
bt vocab stats
bt vocab export --out learner-vocabulary.json --format json

bt concept record --book all-of-statistics --concept "independence" --status understood \
  --section 1.2 --evidence "Learner explained ..."
bt concept list --book all-of-statistics --limit 10
bt misconception add --book all-of-statistics --concept "independence" \
  --misconception "..." --correction "..." --section 1.2
bt misconception list --book all-of-statistics --limit 5
```

`card save` replaces that section's card. `note` is learner-owned; reading is explicit. Vocabulary categories are `general_academic`, `mathematical_english`, `domain`; statuses `introduced`, `familiar`, `understood`, `mastered`, `needs_review`. Concept statuses are `unseen`, `introduced`, `understood`, `applied`, `mastered`, `needs_review`. Only use evidence from real interaction. `vocab add --input`/other optional flags allow more fields; `--count-encounter` is a count, not mastery. Vocab lookup defaults to 10, lists to 20; keep them small. `export --out` needs a user-requested path outside caches if they want a durable backup.

## Inspection, diagnosis, and safe maintenance

```bash
bt stats --book all-of-statistics
bt cache status --book all-of-statistics
bt cache clean --book all-of-statistics           # dry run only
bt cache clean --book all-of-statistics --apply   # delete regenerable cache only
bt validate --book all-of-statistics
bt rebind --book all-of-statistics --pdf "/new/path/same.pdf"
```

`stats` reports compact counts/sizes. `cache clean` never removes state, cards, notes, vocabulary, concepts, mistakes or the source PDF. `validate` checks source size/mtime/hash and documented page mappings; it writes manifest `last_validated` and `validation_summary.last_check`, so it is not strictly read-only. `rebind` accepts a moved file only when the content hash matches the registered book; it does not rebind a different edition. Re-index after a real content change; old positions need semantic re-verification. `doctor` reports interpreter, dependencies, renderer, and writable data root; it does not send the PDF anywhere.

Inspect a command's options with `bt <command> --help` or `bt vocab <subcommand> --help`; this reference covers the common study workflow. For bookkeeping schemas and recovery see `memory.md`; for failures see `troubleshooting.md`.

### v1.1.1 checkpoint compatibility

A PDF page without a section or explicit location type selects page mode. A new page starts at zero unless given an offset. Include the section ID for section-relative offsets with page metadata. Use the exact total_chars for completion. An oversized offset fails safely, including legacy offsets whose intent cannot be verified. After a whole chapter, continue skips its descendants. A literal text anchor implies text_anchor type by default.
