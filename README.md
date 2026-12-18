# Book Tutor

[简体中文](README.zh-CN.md) · [CLI guide](references/commands.md) · [Changelog](CHANGELOG.md)

Read an English textbook in your own PDF viewer. Ask your AI tutor about a sentence, a definition or a proof, then pick up at the same passage in a later session. **Book Tutor** is an agent skill for Codex and DeepSeek Harness (DSH) with a standalone Python CLI.

> “I’m reading the PDF myself. Explain *provided that* in this definition, then let me try the proof.”

In **Companion** mode the tutor looks up the passage only when needed. In **Deep Dive** it can walk through a derivation. English terms come first, with optional Chinese support. A displayed passage and a confirmed checkpoint are tracked separately.

## Quick start

Use Python 3.12 on macOS or Linux. Run these commands from the repository root. The PDF stays at its original path.

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
bt() { .venv/bin/python scripts/book_tutor.py "$@"; }
bt doctor
```

Replace the sample path with your own PDF. Choose an unused book ID.

```bash
bt register --book-id demo --pdf "/path/to/textbook.pdf"
bt page --book demo --pdf-page 5 --max-chars 600 --no-mark-shown
bt checkpoint --book demo --location-type page --pdf-page 5 --offset 0
bt resume --book demo
bt continue --book demo --max-chars 600 --no-mark-shown
```

PDF pages start at 1. Offsets start at 0 within the cleaned page or section text. For bookmarks, run `bt index --book demo`. For a printed contents table, supply its PDF page range, e.g. `bt index --book demo --toc-pages 4-7`. Verify the resulting headings. Page mode works without an index.

## Connect an agent

With the virtual environment above, link this trusted checkout into either or both skill directories. Skip any existing installation. These commands will not replace an existing path.

```bash
for root in "$HOME/.codex/skills" "$HOME/.dsh/skills"; do
  mkdir -p "$root"
  target="$root/book-tutor"
  if [ ! -e "$target" ] && [ ! -L "$target" ]; then
    ln -s "$PWD" "$target"
  fi
done
```

Start a fresh session and ask “Use book-tutor to resume demo in Companion mode.” If the host does not follow links, install a copy and set `BOOKTUTOR_PY` to the absolute path of the virtual environment's Python. Review code before updating a linked checkout.

## Privacy and recovery

- Both agents default to `~/Documents/BookTutor`. Set the same `BOOKTUTOR_HOME` in both environments to move storage. A single CLI call can override it with `--data-dir` before the command. Use one writer per book at a time.
- Keep this directory outside Git. Back it up with both agents idle. It includes preferences, vocabulary, checkpoints, notes and cached passages. The CLI parses locally. Text and images passed to a model are subject to the host's data rules.
- A changed passage needs a unique match. If recovery requests confirmation, check the PDF before saving a new position. Scanned pages need external OCR. Inspect rendered math when extraction drops symbols.
- The CLI has no model API key requirement. Teaching requires an agent. Actual token usage depends on the host and conversation.

## Development

Run `.venv/bin/python -m unittest discover -s tests -v`. Tests create synthetic PDFs and temporary learner profiles. See [memory](references/memory.md), [teaching](references/teaching.md) and [troubleshooting](references/troubleshooting.md). Use synthetic examples in bug reports.

## License

AGPL-3.0-only. See [LICENSE](LICENSE). Dependencies retain their own licenses, including [PyMuPDF](https://pymupdf.readthedocs.io/en/latest/about.html). Supply your own textbooks.
