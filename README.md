# InkEquate

InkEquate reviews handwritten mathematics against its original pen strokes. Its offline geometry adapter classifies small pen shapes and uses two-dimensional position to infer fractions, square roots, and superscripts and subscripts. Open any rendered part or source stroke to see the connection. Teacher corrections and partial confirmations are saved with the board.

## Start

Use Python 3.11 or later. Run from the repository root:

```bash
python3 -m inkequate.web --port 8765
```

Open http://127.0.0.1:8765 in a browser. No package installation, external fonts, model downloads, or remote services are needed. By default SQLite uses `var/boards.sqlite3`. Use `--db` to choose another database. The HTTP service is intended for local use.

## Review

1. Load **Nested board** and select **Suggest structure**. You should see a fraction with a superscript above the bar and a subscript inside the square root below the bar.
2. Select a stroke, a part of the typeset expression, or a role from **Expression part**. Change an atom or operator, swap a fraction's operands, or move a single script between roles. Use **Confirm part** to protect a selected subtree. Release the confirmation on a subtree before changing its contents.
3. Reopen the board from **Saved boards**. The visible revision, teacher edits, original strokes, and confirmation markers survive the reopen.
4. Save both **x + y** and **y + x**. Compare them using **Compare saved expressions**. Their trees differ and their exact polynomial coefficients agree.

You can also start a blank board and draw directly. Keep each digit in one stroke except that `1` may be a vertical line. Draw `x` and `+` with two crossing strokes and `y` in one stroke. Use a short tap or dot for multiplication. For fractions, keep operands within the horizontal span of the bar. Draw the square-root hook and roof as one stroke. Keep script glyphs smaller than their base and place them diagonally above or below the right edge. Recognition is intentionally limited to clear, separated glyphs in this vocabulary. An unsupported arrangement returns an explanation and leaves the drawing in the editor.

A saved node owns a unique set of raw stroke IDs. Structural groups aggregate descendant evidence. Comparison ignores IDs and checks structural equality first. For differing structures it supports exact rational coefficients, addition, subtraction, multiplication, division by a nonzero constant, and bounded positive integral powers, within a bounded polynomial size. Roots, general rational functions, and indexed symbols may return unknown. The synthetic samples contain only pen coordinates and display titles.

## Two-teacher joint corrections

Two teachers may correct different places on the same board revision. The original revision entry accepts a pair of local corrections sharing one common start revision: in the editor use the **Two-teacher joint correction** panel and choose one part and one change per teacher, or POST the same `/api/boards/<id>/review` route with `{"revision": N, "corrections": [spec, spec]}` (the `edits`/`changes`/`items` list keys, a `pair` object, or top-level `first`/`second` spellings and the `/review-pair`, `/review-batch`, `/review-two`, `/merge` alias routes are accepted too). Each spec is `{"node", "operation": "label"|"swap"|"move-script", "value"?, "actor"?}`; an optional client `id` gives the correction its own stable identity.

The pair is planned and validated before any write. Corrections whose real stroke evidence and structure do not collide are adopted together in one transaction and one revision increment, with both records appended to the board's `corrections` ledger (each with its own id, common `base_revision`, resulting `revision`, actor, path, before/after description, and exact stroke ids). Overlapping evidence is still merged when the two transformations commute (for example swapping a fraction while relabelling one of its operands). If two changes cite the same original stroke and cannot both apply, the whole pair is rejected with HTTP 409 and a body naming the shared `strokes` (and the nested `conflict.corrections` slots); nothing is saved — the board stays at the common revision and the confirmed classroom card is untouched.

A lesson card freezes the board revision that was attached, so later joint corrections never rewrite the confirmed classroom draft. Opening the card's evidence still shows the frozen expression, while the payload carries `provenance.corrections` and `provenance.links` (`by_node`, `by_stroke`) joining the frozen evidence to each real correction. The lesson page lists every correction with its strokes and a locate action that highlights the exact original pens; **Open this correction in board review** links to `/?board=<id>&correction=<cid>`, which opens the original revision entry and focuses that one correction in the correction trail. The printable handout includes a correction trail for cards attached at a merged revision.

## Public tests

```bash
python3 -B -m unittest discover -s tests -v
```

The adapter boundary is `Reviews(database, adapter=...)`. An adapter exposes `name` and `suggest(strokes)` and returns a tree that satisfies the same ownership and role rules.

## Classroom lesson review

From the main board editor, open **Lesson review**. Create a marking packet with a brief and one or more criteria. Save boards through the usual suggestion tool, then attach the selected revision to a packet. The original pen strokes and reviewed expression still correspond after the saved board is edited elsewhere.

Open a card to mark each criterion and optionally link evidence to a part of the expression. **Marking overview** compares results across cards. **Review queue** lists unfinished and follow-up items and opens the correct evidence and criterion. **Teaching examples** compares complete frozen expressions using the standard conservative polynomial comparison.

Download the criterion totals or individual marks as CSV, or download the self-contained printable lesson with the original pen strokes and typeset expressions. Close the packet after every criterion has a result. Open the same packet again to resume or reopen it for marking.

Run `node checks/browser.mjs` on a machine with Node.js 22 or newer and Chromium. Set `CHROMIUM_BIN` to the path to Edge or Chromium if appropriate.
