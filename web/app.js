"use strict";

const byId = id => document.getElementById(id);
const paper = byId("paper");
const typeset = byId("typeset");
const svgNS = "http://www.w3.org/2000/svg";
const titles = {atom: "Symbol", binary: "Operation", frac: "Fraction", root: "Square root", scripts: "Scripts"};
const state = {board: null, parts: [], selected: null, drafts: [], drawing: null, line: null, busy: false,
               merge: {boardId: null, slots: null}, focusCorrection: null};
let examples = [];

async function api(path, data) {
  const options = data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data)
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

function status(message, error = false) {
  const target = byId("status");
  target.textContent = message;
  target.classList.toggle("error", error);
}

async function act(work) {
  if (state.busy) return;
  state.busy = true;
  const controls = [...document.querySelectorAll("button, select, input")].filter(item => !item.disabled);
  controls.forEach(item => { item.disabled = true; });
  status("");
  try {
    await work();
  } catch (error) {
    status(error.message, true);
  } finally {
    controls.forEach(item => { item.disabled = false; });
    state.busy = false;
  }
}

function options(select, list, placeholder) {
  select.replaceChildren(new Option(placeholder, ""));
  for (const [value, label] of list) select.add(new Option(label, value));
}

function paint(strokes) {
  paper.replaceChildren();
  for (const entry of strokes) drawStroke(entry.points, entry.id);
}

function drawStroke(points, identity) {
  const line = document.createElementNS(svgNS, "polyline");
  line.setAttribute("class", "ink-line");
  if (identity) line.dataset.stroke = identity;
  updateLine(line, points);
  paper.append(line);
  return line;
}

function updateLine(line, points) {
  const vertices = points.map(point => point.join(","));
  if (vertices.every(vertex => vertex === vertices[0])) vertices.push([points[0][0] + 0.1, points[0][1]].join(","));
  line.setAttribute("points", vertices.join(" "));
}

function pointAt(event) {
  const transform = paper.getScreenCTM().inverse();
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(transform);
  return [Math.round(Math.min(640, Math.max(0, point.x)) * 10) / 10,
          Math.round(Math.min(300, Math.max(0, point.y)) * 10) / 10];
}

paper.addEventListener("pointerdown", event => {
  if (state.busy || event.button !== 0) return;
  if (state.board) {
    const stroke = event.target.dataset.stroke;
    const owner = state.parts.find(({part}) => part.ink.includes(stroke));
    if (owner) selectNode(owner.part.id);
    return;
  }
  if (state.drawing !== null) return;
  if (state.drafts.length >= 180) {
    status("The board has reached 180 strokes.", true);
    return;
  }
  paper.setPointerCapture(event.pointerId);
  state.drawing = event.pointerId;
  const points = [pointAt(event)];
  state.drafts.push(points);
  state.line = drawStroke(points);
});

paper.addEventListener("pointermove", event => {
  if (event.pointerId !== state.drawing) return;
  const points = state.drafts.at(-1);
  if (points.length >= 499) return;
  points.push(pointAt(event));
  updateLine(state.line, points);
});

paper.addEventListener("pointerup", event => {
  if (event.pointerId !== state.drawing) return;
  const points = state.drafts.at(-1);
  points.push(pointAt(event));
  updateLine(state.line, points);
  state.drawing = null;
  state.line = null;
});

paper.addEventListener("lostpointercapture", event => {
  if (event.pointerId === state.drawing) {
    state.drafts.pop();
    state.line.remove();
    state.drawing = null;
    state.line = null;
  }
});

function draft(example) {
  state.board = null;
  state.selected = null;
  state.parts = [];
  state.drawing = null;
  state.focusCorrection = null;
  state.merge = {boardId: null, slots: null};
  byId("merge-box").hidden = true;
  byId("correction-trail").hidden = true;
  byId("correction-trail").replaceChildren();
  clearConflictHighlights();
  byId("merge-conflict").hidden = true;
  byId("merge-conflict").replaceChildren();
  byId("merge-note").textContent = "";
  state.drafts = example ? structuredClone(example.strokes) : [];
  byId("title").value = example?.title ?? "Untitled board";
  byId("sample").value = example?.id ?? "";
  byId("archive").value = "";
  byId("draft-tools").hidden = false;
  byId("node-tools").hidden = true;
  byId("comparison").hidden = true;
  byId("compare-result").textContent = "";
  byId("revision").textContent = "";
  byId("ink-help").textContent = "Draw on the board or start with a sample. Use a dot for multiplication.";
  const empty = document.createElement("p");
  empty.className = "empty";
  empty.textContent = "Run the suggestion to see the expression here.";
  typeset.replaceChildren(empty);
  paper.classList.remove("reviewing");
  paint(state.drafts.map(points => ({points})));
  status("");
}

function enumerate(part, path = "Expression") {
  return [{part, path}, ...Object.entries(part.children).flatMap(([role, child]) => enumerate(child, path + " / " + role))];
}

function showBoard(board, selected = board.tree.id) {
  state.board = board;
  state.parts = enumerate(board.tree);
  byId("sample").value = "";
  byId("archive").value = board.id;
  byId("draft-tools").hidden = true;
  byId("node-tools").hidden = false;
  byId("comparison").hidden = false;
  byId("compare-result").textContent = "";
  byId("revision").textContent = board.title + " · r" + board.revision;
  byId("ink-help").textContent = "Suggestion by " + board.adapter + ". Select any saved stroke to find its owner.";
  paper.classList.add("reviewing");
  paint(board.strokes);
  typeset.innerHTML = board.svg;
  const select = byId("parts");
  select.replaceChildren(...state.parts.map(({part, path}) => new Option(
    path + " · " + (part.value ?? titles[part.kind]) + (board.confirmed.includes(part.id) ? " ✓" : ""), part.id)));
  selectNode(selected);
  byId("merge-box").hidden = false;
  showMergePanel();
  renderCorrectionTrail();
}

function changeButton(label, operation, value) {
  const button = document.createElement("button");
  button.textContent = label;
  button.addEventListener("click", () => act(async () => {
    const {id, revision} = state.board;
    const next = await api("/api/boards/" + id + "/review", {revision, node: state.selected, operation, value});
    showBoard(next, state.selected);
    status("Saved revision " + next.revision + ".");
  }));
  return button;
}

function selectNode(identity) {
  const board = state.board;
  const selection = state.parts.find(({part}) => part.id === identity);
  if (!selection) return;
  state.selected = identity;
  byId("parts").value = identity;
  for (const group of typeset.querySelectorAll("[data-node]")) {
    group.classList.toggle("active", group.dataset.node === identity);
    group.classList.toggle("confirmed", board.confirmed.includes(group.dataset.node));
  }
  for (const stroke of paper.querySelectorAll("[data-stroke]")) {
    stroke.classList.toggle("active", board.evidence[identity].includes(stroke.dataset.stroke));
  }
  const part = selection.part;
  const controls = byId("corrections");
  controls.replaceChildren();
  if (part.kind === "atom" || part.kind === "binary") {
    const labels = part.kind === "atom" ? "0123456789xy" : "+-*";
    const label = document.createElement("select");
    label.setAttribute("aria-label", "Corrected symbol");
    label.replaceChildren(...[...labels].map(value => new Option(value, value)));
    label.value = part.value;
    const apply = document.createElement("button");
    apply.textContent = "Correct";
    apply.addEventListener("click", () => act(async () => {
      const {id, revision} = state.board;
      const next = await api("/api/boards/" + id + "/review", {revision, node: identity, operation: "label", value: label.value});
      showBoard(next, identity);
      status("Saved revision " + next.revision + ".");
    }));
    controls.append(label, apply);
  }
  if (part.kind === "frac") controls.append(changeButton("Swap fraction", "swap"));
  if (part.kind === "scripts" && Object.keys(part.children).length === 2) {
    controls.append(changeButton("Move script", "move-script"));
  }
  const confirmed = board.confirmed.includes(identity);
  controls.append(changeButton(confirmed ? "Release confirmation" : "Confirm part", confirmed ? "unconfirm" : "confirm"));
}

// ---- Two-teacher joint revision entry ---------------------------------

const SCRIPT_ROLE_NAMES = {sub: "subscript", sup: "superscript", base: "base"};

function mergeLabel(caption, control) {
  const label = document.createElement("label");
  label.textContent = caption;
  label.append(control);
  return label;
}

function supportedOperations(part) {
  if (part.kind === "atom" || part.kind === "binary") return [["label", "Correct symbol"]];
  if (part.kind === "frac") return [["swap", "Swap numerator and denominator"]];
  if (part.kind === "scripts" && Object.keys(part.children).length === 2) {
    return [["move-script", "Move script between roles"]];
  }
  return [];
}

function correctionText(record) {
  if (record.operation === "label") return `Symbol ${record.before} → ${record.after}`;
  if (record.operation === "swap") {
    const b = record.before ?? {}, a = record.after ?? {};
    return `Swap roles: numerator ${b.top} / denominator ${b.bottom} → numerator ${a.top} / denominator ${a.bottom}`;
  }
  if (record.operation === "move-script") {
    return `Move ${SCRIPT_ROLE_NAMES[record.before] ?? record.before} to ${SCRIPT_ROLE_NAMES[record.after] ?? record.after}`;
  }
  return record.operation;
}

function evidenceSet(part) {
  return new Set(state.board.evidence[part.id] ?? []);
}

function setsDisjoint(first, second) {
  for (const stroke of first) if (second.has(stroke)) return false;
  return true;
}

function defaultMergeSlots() {
  const targets = state.parts.filter(({part}) => supportedOperations(part).length > 0);
  const fracs = targets.filter(({part}) => part.kind === "frac");
  let pair = null;
  for (let i = 0; i < fracs.length && !pair; i++) {
    for (let j = i + 1; j < fracs.length; j++) {
      if (setsDisjoint(evidenceSet(fracs[i].part), evidenceSet(fracs[j].part))) {
        pair = [fracs[i], fracs[j]];
        break;
      }
    }
  }
  if (!pair) {
    for (let i = 0; i < targets.length && !pair; i++) {
      for (let j = i + 1; j < targets.length; j++) {
        if (setsDisjoint(evidenceSet(targets[i].part), evidenceSet(targets[j].part))) {
          pair = [targets[i], targets[j]];
          break;
        }
      }
    }
  }
  pair ??= [targets[0], targets[1] ?? targets[0]];
  return pair.map(({part}) => {
    const ops = supportedOperations(part);
    return {actor: "", node: part.id, operation: ops[0]?.[0] ?? "", value: null};
  });
}

function showMergePanel() {
  if (!state.board) return;
  byId("merge-base").textContent = `Common start: ${state.board.title} · r${state.board.revision}`;
  if (state.merge.boardId !== state.board.id || !state.merge.slots) {
    state.merge.boardId = state.board.id;
    state.merge.slots = defaultMergeSlots();
  }
  renderMergeRows();
}

function renderMergeRows() {
  const host = byId("merge-rows");
  host.replaceChildren();
  state.merge.slots.forEach((draft, slot) => host.append(buildMergeRow(draft, slot)));
}

function buildMergeRow(draft, slot) {
  const row = document.createElement("div");
  row.className = "merge-row";
  row.dataset.slot = String(slot);

  const actor = document.createElement("input");
  actor.className = "merge-actor";
  actor.type = "text";
  actor.maxLength = 40;
  actor.placeholder = `Teacher ${slot + 1} (optional name)`;
  actor.value = draft.actor || "";
  actor.setAttribute("aria-label", `Teacher name for correction ${slot + 1}`);
  actor.addEventListener("input", () => { draft.actor = actor.value; });
  row.append(mergeLabel("Teacher", actor));

  const nodeSelect = document.createElement("select");
  nodeSelect.className = "merge-node";
  nodeSelect.setAttribute("aria-label", `Expression part for correction ${slot + 1}`);
  nodeSelect.replaceChildren(...state.parts.map(({part, path}) => new Option(
    path + " · " + (part.value ?? titles[part.kind]) +
    (state.board.confirmed.includes(part.id) ? " ✓" : ""), part.id)));
  if (state.parts.some(({part}) => part.id === draft.node)) nodeSelect.value = draft.node;
  draft.node = nodeSelect.value;
  nodeSelect.addEventListener("change", () => {
    draft.node = nodeSelect.value;
    draft.operation = supportedOperations(mergePart(draft.node)).at(0)?.[0] ?? "";
    draft.value = null;
    renderMergeRows();
  });
  row.append(mergeLabel("Expression part", nodeSelect));

  const part = mergePart(draft.node);
  const ops = part ? supportedOperations(part) : [];
  const opSelect = document.createElement("select");
  opSelect.className = "merge-op";
  opSelect.setAttribute("aria-label", `Change for correction ${slot + 1}`);
  if (!ops.length) {
    opSelect.add(new Option("No local correction here", ""));
  } else {
    for (const [value, label] of ops) opSelect.add(new Option(label, value));
    if (!ops.some(([value]) => value === draft.operation)) draft.operation = ops[0][0];
    opSelect.value = draft.operation;
  }
  opSelect.addEventListener("change", () => {
    draft.operation = opSelect.value;
    draft.value = null;
    renderMergeRows();
  });
  row.append(mergeLabel("Correction", opSelect));

  if (draft.operation === "label" && (part.kind === "atom" || part.kind === "binary")) {
    const labels = part.kind === "atom" ? "0123456789xy" : "+-*";
    const valueSelect = document.createElement("select");
    valueSelect.className = "merge-value";
    valueSelect.setAttribute("aria-label", `Corrected symbol for correction ${slot + 1}`);
    for (const value of labels) valueSelect.add(new Option(value, value));
    valueSelect.value = draft.value && labels.includes(draft.value) ? draft.value : part.value;
    draft.value = valueSelect.value;
    valueSelect.addEventListener("change", () => { draft.value = valueSelect.value; });
    row.append(mergeLabel("New symbol", valueSelect));
  }

  const evidence = document.createElement("p");
  evidence.className = "merge-evidence quiet";
  const strokes = state.board.evidence[draft.node] ?? [];
  evidence.append("Actual original evidence: ");
  if (strokes.length) {
    for (const stroke of strokes) {
      const chip = document.createElement("code");
      chip.className = "stroke-chip";
      chip.textContent = stroke;
      evidence.append(chip);
    }
  } else {
    evidence.append("no direct strokes");
  }
  row.append(evidence);
  return row;
}

function mergePart(identity) {
  return state.parts.find(({part}) => part.id === identity)?.part ?? null;
}

function clearConflictHighlights() {
  for (const line of paper.querySelectorAll("[data-stroke].stroke-conflict")) {
    line.classList.remove("stroke-conflict");
  }
}

function highlightConflictStrokes(strokes) {
  const wanted = new Set(strokes);
  for (const line of paper.querySelectorAll("[data-stroke]")) {
    line.classList.toggle("stroke-conflict", wanted.has(line.dataset.stroke));
  }
}

function showMergeConflict(error) {
  const box = byId("merge-conflict");
  const details = error.details || {};
  const strokes = details.strokes || details.conflict?.strokes || [];
  box.hidden = false;
  box.replaceChildren();
  const heading = document.createElement("strong");
  heading.textContent = "Pair rejected — neither correction was saved";
  const message = document.createElement("p");
  message.textContent = error.message;
  box.append(heading, message);
  if (strokes.length) {
    const list = document.createElement("p");
    list.className = "conflict-stroke-list";
    list.append("Pointed original stroke" + (strokes.length > 1 ? "s" : "") + ": ");
    for (const stroke of strokes) {
      const chip = document.createElement("code");
      chip.className = "stroke-chip conflict-chip";
      chip.textContent = stroke;
      list.append(chip);
    }
    box.append(list);
    highlightConflictStrokes(strokes);
  }
  const preserved = document.createElement("p");
  preserved.className = "quiet";
  preserved.textContent = `The board and its confirmed classroom draft remain at r${state.board.revision}. Reload after another teacher's save if the base moved.`;
  box.append(preserved);
  byId("merge-note").textContent = "";
}

function clearMergeConflict() {
  byId("merge-conflict").hidden = true;
  byId("merge-conflict").replaceChildren();
  clearConflictHighlights();
}

byId("merge-apply").addEventListener("click", () => { void submitMergePair(); });

async function submitMergePair() {
  if (state.busy || !state.board) return;
  const drafts = state.merge.slots ?? [];
  const specs = drafts.map(draft => {
    const spec = {node: draft.node, operation: draft.operation};
    if (draft.operation === "label") spec.value = draft.value;
    if (draft.actor.trim()) spec.actor = draft.actor.trim();
    return spec;
  });
  if (specs.length !== 2 || specs.some(spec => !spec.node || !spec.operation)) {
    showMergeConflict(new Error("Choose a part and a correction for both teacher slots before adopting."));
    return;
  }
  state.busy = true;
  const button = byId("merge-apply");
  button.disabled = true;
  clearMergeConflict();
  try {
    const response = await fetch("/api/boards/" + state.board.id + "/review", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({revision: state.board.revision, corrections: specs}),
    });
    const result = await response.json().catch(() => null);
    if (!response.ok) {
      const error = new Error(result?.error ?? `The revision entry returned HTTP ${response.status}.`);
      error.status = response.status;
      error.details = result || {};
      throw error;
    }
    state.focusCorrection = result.applied_corrections?.[0]?.id ?? null;
    const focusNode = result.applied_corrections?.[0]?.node ?? state.selected;
    showBoard(result, focusNode);
    const count = result.merge?.correction_ids?.length ?? result.corrections?.length ?? 2;
    byId("merge-note").textContent =
      `Adopted both corrections together as revision ${result.revision} (${count} correction records).`;
    status(`Joint corrections saved together as revision ${result.revision}.`);
  } catch (error) {
    showMergeConflict(error);
    status(error.message, true);
  } finally {
    button.disabled = false;
    state.busy = false;
  }
}

function renderCorrectionTrail(board = state.board) {
  const box = byId("correction-trail");
  const records = board?.corrections ?? [];
  if (!board || !records.length) {
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  box.hidden = false;
  box.replaceChildren();
  const heading = document.createElement("h3");
  heading.id = "correction-trail-title";
  heading.textContent = `Correction trail · ${records.length} real correction${records.length === 1 ? "" : "s"}`;
  box.append(heading);
  const list = document.createElement("ol");
  list.className = "correction-record-list";
  for (const record of records) {
    const item = document.createElement("li");
    item.className = "correction-record";
    item.dataset.correctionId = record.id;
    if (record.id === state.focusCorrection) item.classList.add("flash");
    const head = document.createElement("div");
    head.className = "correction-record-head";
    const actor = document.createElement("strong");
    actor.textContent = record.actor || "Reviewer";
    const meta = document.createElement("span");
    meta.className = "quiet";
    meta.textContent = `saved r${record.revision} · common start r${record.base_revision} · ${record.operation}`;
    head.append(actor, meta);
    const path = document.createElement("p");
    path.className = "quiet correction-path";
    path.textContent = record.role_path || record.path;
    const change = document.createElement("p");
    change.className = "correction-change";
    change.textContent = correctionText(record);
    const ink = document.createElement("p");
    ink.className = "correction-strokes";
    ink.append("Original strokes ");
    for (const stroke of record.strokes ?? []) {
      const chip = document.createElement("code");
      chip.className = "stroke-chip";
      chip.textContent = stroke;
      ink.append(chip);
    }
    const locate = document.createElement("button");
    locate.type = "button";
    locate.className = "quiet-button";
    locate.textContent = "Locate this evidence on the board";
    locate.addEventListener("click", () => {
      if (state.parts.some(({part}) => part.id === record.node)) selectNode(record.node);
      for (const line of paper.querySelectorAll("[data-stroke]")) {
        line.classList.toggle("record-focus", (record.strokes ?? []).includes(line.dataset.stroke));
      }
      item.classList.add("flash");
    });
    item.append(head, path, change, ink, locate);
    list.append(item);
  }
  box.append(list);
  if (state.focusCorrection) {
    const row = box.querySelector(`[data-correction-id="${CSS.escape(state.focusCorrection)}"]`);
    row?.scrollIntoView({block: "nearest", behavior: "smooth"});
    state.focusCorrection = null;
  }
}

function focusCorrectionDeepLink(cid) {
  const record = state.board?.corrections?.find(item => item.id === cid);
  if (!record) return false;
  state.focusCorrection = record.id;
  renderCorrectionTrail();
  if (state.parts.some(({part}) => part.id === record.node)) selectNode(record.node);
  return true;
}

async function refreshArchive(identity) {
  const boards = await api("/api/boards");
  options(byId("archive"), boards.map(board => [board.id, board.title]), "Open a board");
  byId("archive").value = identity;
  options(byId("compare-to"), boards.filter(board => board.id !== identity).map(board => [board.id, board.title]), "Choose a saved board");
}

byId("sample").addEventListener("change", event => draft(examples.find(sample => sample.id === event.target.value)));
byId("new-draft").addEventListener("click", () => draft());
byId("undo").addEventListener("click", () => {
  if (state.drawing !== null || !state.drafts.length) return;
  state.drafts.pop();
  paper.lastElementChild.remove();
});
byId("suggest").addEventListener("click", () => act(async () => {
  const board = await api("/api/boards", {strokes: state.drafts, title: byId("title").value});
  showBoard(board);
  await refreshArchive(board.id);
  status("Suggestion saved. Select the part you want to review.");
}));
byId("archive").addEventListener("change", event => {
  const identity = event.target.value;
  if (!identity) return;
  act(async () => {
    const board = await api("/api/boards/" + identity);
    showBoard(board);
    await refreshArchive(identity);
    status("Opened " + board.title + ".");
  });
});
byId("parts").addEventListener("change", event => selectNode(event.target.value));
typeset.addEventListener("click", event => {
  const group = event.target.closest("[data-node]");
  if (group && !state.busy) selectNode(group.dataset.node);
});
byId("compare").addEventListener("click", () => act(async () => {
  const other = byId("compare-to").value;
  if (!other) throw new Error("Choose a saved board to compare.");
  const result = await api("/api/compare", {left: state.board.id, right: other});
  byId("compare-result").textContent = result.detail + " (r" + result.revisions.join(" and r") + ")";
}));

act(async () => {
  const configuration = await api("/api/samples");
  examples = configuration.samples;
  options(byId("sample"), examples.map(sample => [sample.id, sample.title]), "Load a sample");
  const params = new URLSearchParams(location.search);
  const linkedBoard = params.get("board");
  const linkedCorrection = params.get("correction") || null;
  if (linkedBoard && /^[A-Za-z0-9_-]{1,64}$/.test(linkedBoard)) {
    const board = await api("/api/boards/" + encodeURIComponent(linkedBoard));
    state.focusCorrection = linkedCorrection;
    showBoard(board);
    await refreshArchive(linkedBoard);
    if (linkedCorrection) focusCorrectionDeepLink(linkedCorrection);
    status("Opened the board linked from the classroom evidence.");
  } else {
    await refreshArchive("");
  }
});
