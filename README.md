# Provenance Lens — local AI-text checker

A fully local web GUI for the Mesmer 4B sentence detector already installed in
`~/mesmer` (Apple silicon, MLX). Paste text or drop in a document and get an
overall verdict plus every sentence highlighted: red/AI (solid underline),
amber/AI-edited (dashed), green/Human, grey/Uncertain (dotted).

## Start

```bash
~/mesmer/gui/start.sh
```

Starts the server on `127.0.0.1:8765` (or the next free port), waits until it
is ready, and opens your browser. Ctrl+C stops it cleanly. The detector model
loads once at startup (a few seconds); the page shows a loading state until
then. Inference runs one request at a time on a single dedicated thread, so
the page stays responsive during long checks (elapsed time is shown).

## Input

- Paste text, drag-and-drop, or use the file picker: `.txt`, `.md`, `.tex`,
  `.pdf`, `.docx`. Extracted document text lands in the text box so you can
  edit it before checking. Check with the button or Cmd/Ctrl+Enter; Clear resets.
- `.tex`: body only — comments, preamble, citations, refs, labels, figures,
  tables, captions, display equations and bibliography removed; formatting
  commands unwrapped; list items kept; `\section` etc. become headings.
- `.pdf` (PyMuPDF): two-column reading order, hyphenated line-break words
  rejoined, page numbers/captions/tables/equations/references dropped where
  heuristics allow. PDF/TeX lines are joined within paragraphs (blank line
  between paragraphs) because the detector treats line breaks as sentence ends.
- Under 50 words: “Too short to judge” (no verdict). Empty input is refused.

## Results

- Overall verdict with the three document probabilities, plus a **share of
  text** bar (words per sentence category — explicitly *not* a probability of
  AI authorship).
- Four display categories: AI, AI-edited, Human, Uncertain. “Uncertain” =
  raw label `human` with human probability < 0.5 (same rule for the verdict).
  The human sentence label is cautious (flagged only around p_human ≤ 0.13),
  which the UI explains.
- If the document verdict and the sentence majority disagree, both are shown
  with a one-line explanation (they come from separate parts of the model).
- Every sentence highlighted inline (built server-side, gaps included; joining
  the segments reproduces the input exactly). Shading deepens with the
  relevant probability; underline style + legend give a non-colour cue.
  Hover/tab a sentence for its three probabilities; click to pin them in the
  side panel (bars + raw label).
- Filters (All/AI/AI-edited/Uncertain/Human), previous/next flagged buttons
  (Alt+↑/↓ or P/N when not typing), section list with flagged-word share and
  click-to-jump (markdown/`##` headings from documents; headings are shown
  unhighlighted and excluded from totals).
- Export the report as Markdown or JSON (every sentence, with probabilities).

Document text is always inserted as plain text, never HTML. The server binds
`127.0.0.1` only, rejects unexpected `Host`/`Origin`, uses no CDNs/fonts/
external calls, and does not write submitted text to disk or logs (access log
off) — except files you explicitly export.

## Layout

- `app.py` — FastAPI server, single inference thread, Host/Origin guard.
- `segments.py` — categories, heading detection, exact segment building.
- `extract.py` — `.tex` cleaning, PDF extraction (PyMuPDF), `.docx`.
- `static/index.html` — the whole UI (system fonts, light/dark, keyboard).

Extra packages were added to the existing venv only
(`uv pip install --python ~/mesmer/venv/bin/python fastapi uvicorn python-multipart PyMuPDF python-docx pytest httpx`);
MLX/mlx-lm versions, the model and thresholds are unchanged.

## API for LLM / programmatic clients

Base URL (while the app is running): `http://127.0.0.1:8765`
(the port printed by `start.sh` if 8765 was busy).

- `GET /api/v1/openapi.json` — OpenAPI spec; **give this URL to an LLM** with
  API access and it can call the endpoint itself.
- `GET /api/v1/health` — `{"ready": bool, "busy": bool, "error": ...}`
- `POST /api/v1/detect` — one text or a batch:

```bash
curl -s http://127.0.0.1:8765/api/v1/detect -H 'Content-Type: application/json' \
  -d '{"text": "<at least 50 words of English text>"}'
# batch: {"texts": ["...", "..."]}  (max 20, scored sequentially in order)
```

Response per text: `verdict` (`human|ai|ai_edited`), `category` (same plus
`uncertain`), `probs` `{human, ai, ai_edited}`, `words`, `flagged_fraction`,
`share_of_text` (per-category word share — not an authorship probability),
`mismatch_note`, and `sentences[]` each with `text`, raw `label`, `category`,
`p` and `probs`. Texts under 50 words return
`{"status": "too_short", "reliable": false, ...}` with no verdict.
Requests run one at a time on the single inference thread (a 2,700-word text
takes ~12s; allow generous client timeouts). Host/Origin guards apply.

## Tests

```bash
cd ~/mesmer/gui && MESMER_GUI_FAKE_MODEL=1 ~/mesmer/venv/bin/python -m pytest tests -q
```

Covers LaTeX cleaning, PDF line joining/two-column order, segment building
(including heading exclusion and Unicode), the Uncertain rule, and API guards.

## Known limitations

- English only; unreliable below ~50 words. Sentence scores depend on
  surrounding text, so they are not independent judgements.
- The detector's splitter occasionally breaks at abbreviations such as
  “et al.” — inherited from the original model, left as-is.
- PDF/TeX cleanup is heuristic: complex tables/equations may leave fragments
  (edit the extracted text before checking); scanned PDFs without a text
  layer are reported as such.
- “Share of text” counts words in sentences of each category; headings and
  inter-sentence gaps are excluded.
