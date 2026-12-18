# Mathematics: accuracy and visual checks

A small number of confidently misread symbols can destroy an explanation. Accuracy is a hard constraint; token saving never overrides it.

## Read at the right level

1. **Plain text** (`read` / `page` default): good for ordinary prose and simple inline maths. Use it first.
2. **Layout-preserving text** (`--mode layout`): when indentation, columns, displayed equations or code order matter. It is still only an approximation of a printed page; do not pretend it reconstructs every fraction/subscript exactly.
3. **Visual page**: when a formula is missing/garbled, subscripts or superscripts are unclear, a fraction's structure is ambiguous, diagram/proof conditions are unclear, multi-column or code indentation is suspect, or text conflicts with the page. Run `render --book ID --pdf-page N [--clip x0 y0 x1 y1] [--dpi 144]`; inspect the returned image and, if needed, render a tighter clip at higher dpi. Render one page at a time; no bulk images or OCR model by default.

Always keep/pass section id and printed/PDF page numbers. Do not alter or claim to alter the source. If a reliable reading cannot be obtained, say exactly what is uncertain and ask the learner to verify in the original; never invent a formula, theorem number, or condition.

## Explaining a mathematical statement

- Quote or paraphrase the relevant assumption/definition/equation with its number and page. State quantifiers and domains, so “for all x” is not quietly read as “there exists x”.
- Introduce each symbol: what it ranges over and what it represents in this context. Retain the book's notation and numbering; add a note if you switch to a supplement's notation.
- Give the formal statement before/alongside a simplified gloss. A simple-English gloss can build intuition but is not a proof or strict definition.
- For derivations: put the needed hypotheses at the top; give one justified transition at a time; name the identity, definition, theorem, conditioning, independence, etc.; show why the conclusion follows. Say which steps are your expansions of omitted textbook algebra. Never omit a hypothesis essential to a result.
- If replacing a step with a famous theorem, check its hypotheses hold here. Distinguish necessary vs sufficient conditions; correlation vs causation; mutual exclusivity vs independence.
- Use concrete examples for abstract ideas and a counterexample when a condition is likely to be forgotten. Say whether they are from the book or your own supplement.
- For statistics/probability, be especially careful with conditioning events, support, null-probability cases, dependence vs independence, and the difference between a parameter and an estimator. For asymptotics, keep “for sufficiently large n”, limits, rates and the quantity that converges attached to the claim.

## Proof depth levels

- **Sketch** only when the user wants orientation: main idea, assumptions, structure; label it as a sketch.
- **Guided proof**: numbered steps, a reason per step, pause for a learner response when appropriate.
- **Full derivation**: all non-trivial gaps, including prerequisite results; if a prerequisite is extensive, push a supplement and return. State what remains assumed and what you have not proved.

Never present an intuitive argument as a rigorous proof, or your own supplement as a quotation. If the textbook's proof has an error/sign issue/typo, do not silently “fix” it: report the observed discrepancy and where to check visually.

## Formatting

Use clear LaTeX in displayed maths (`$...$`, `$$...$$`) where the renderer supports it. Preserve equation/theorem/definition numbers from the source; if the layout is plain text, render/inspect if numbering or symbol binding matters. Keep mathematical meaning intact even if a token limit cuts your explanation: take another small chunk rather than truncating conditions. Token estimates are approximate (not a tokenizer), so report them as estimates if ever asked.
