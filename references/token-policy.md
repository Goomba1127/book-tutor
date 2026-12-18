# Token and context policy

The aim is a small, relevant *model input* each turn while the deterministic PDF work happens locally. A local script can scan/index 459 pages without sending the pages to the model. The model only receives the explicit JSON it returns and the conversation. Prompts, system context, chat history, and model output also consume tokens; local tooling cannot make the whole system free.

## Soft budgets (new input per operation)

| Operation | Target |
|---|---:|
| Resume summary | 100–250 tokens |
| Locate one target section or PDF page | 40–180 |
| Learner preference summary | 200–500 |
| Vocabulary lookup (1–few entries) | 50–300 |
| Small TOC query | 100–400 |
| Normal source excerpt | 300–800 |
| Normal study unit | 800–2,000 |
| Ordinary checkpoint confirmation | 100–300 |
| A complex proof | expand as needed |

These are soft. Never cut off a hypothesis, definition or necessary proof step to fit a number. The CLI defaults to compact JSON and caps every potentially large return. `--max-chars` applies to returned text; a JSON envelope adds a little.

## Rules for choosing tools

- On resume, call `resume`. Do not start by reading the manifest, README, all progress/history, all cards, or all vocabulary.
- If the target section is already named, call `locate --section …` for just its title and page fields; for a PDF page, `locate --pdf-page … --limit 5` returns a few candidate sections. Use `toc --chapter` only when choosing while browsing; omit `--chapter` for the small chapter list. Never load full `toc.md`. To locate a term call `search --query … --limit 2`, not page-by-page reading.
- Use `read --section … --max-chars 1000–1500`; continue with the returned `next_start_char` only if needed, stopping when it is null. Read a single page with `page` when the target is a page. `continue` resumes the real saved position (section or page); a Confirmation-required anchor returns no text, so stop and confirm instead of retrying or skipping. Read results save only `last_shown` by default, never comprehension or a new current position. Prefer a smaller semantic unit over the whole section.
- Check `boundary_precision` when citing a section range: `heading` means the anchor matched; `page` means only page boundaries were available, so exclude obvious neighboring-section text. If `partial_structure` is true, fetch the next chunk before presenting a definition/proof as complete; never trim away its conditions.
- Visual checking is a targeted fallback: `render` returns only a PNG path, not image data in JSON. Open the image via your image-reading tool, one page/clip at a time. Don't render the entire book or pre-generate pages.
- Limit `search`, vocabulary lists, concept lists, misconceptions, cards, and history with `--limit`. Prefer one relevant section's card. Never run `sqlite3`/`cat` to dump the database or full manifest. Never load an entire history file.
- Save returned JSON mentally during a session instead of retrieving the same unchanged text again. If a write changes state, re-read only the relevant small summary. Do not report token counts each time; track them only if asked.
- In Companion mode read `resume` and optionally `locate`, not the source passage. When the learner later names a new page/section, prefer that explicit target over the old cursor.
- For an unknown/oversized task, use local `stats` or `cache status` for summary numbers. Write large output to a file and return a path/summary; normal teaching uses bounded JSON directly.

## Model-output discipline

Answer the current question first. Default to brief; skip repetition of already understood ideas and skip translating every English sentence. Do not automatically produce a full summary, exercises, an elaborate bilingual table, or print saved records after each turn. Do not narrate internal tool use unless the learner asks. When they ask for a detailed/complete derivation, teaching completeness takes priority over these defaults.

## What is local vs. sent

- **Local only:** PDF bytes, cache text, full manifest/index, SQLite tables, search index, image files — unless a command's returned snippet or the image you inspect contains part of them.
- **Sent to the model:** system/user instructions, visible chat history, command output JSON, any rendered image you read, and your own response.
- The book is parsed locally, but sending a quoted passage to the AI still follows the AI platform's data rules. Do not call it an entirely offline tutor.

Avoid tool-debug noise. The PDF adapter suppresses the noisy pypdf/fontTools logs without suppressing real exceptions. `doctor` reports concise dependency/data health. Never fabricate character/token savings or disk numbers; if reporting an estimate, label the estimator and that it is approximate.
