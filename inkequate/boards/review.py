"""Revisioned teacher review of offline suggestions.

Besides the original single-correction entry point, this module provides an
atomic joint entry: two local corrections that share one starting revision are
planned against that common base, merged when their real pen evidence and
structure do not collide, and committed in a single transaction. A pair that
demands incompatible changes to the same original stroke raises
:class:`Conflict` naming that stroke and writes nothing at all.

Every adopted correction is appended to the board's ``corrections`` ledger with
its own identity and the exact stroke evidence it relies on, so the frozen
classroom evidence attached to a lesson card can point back to each real
correction separately.
"""

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from ..expression.expr import LABELS, OPERATORS, compare, signature, subtree_ink, validate, walk
from ..recognition.ink import read_strokes
from ..expression.layout import render
from ..recognition.suggest import OfflineSuggester


#: Local, content-only corrections accepted by the joint entry. Confirmation
#: markers stay on the original single-entry flow.
CONTENT_OPERATIONS = ("label", "swap", "move-script")
ACTOR_LIMIT = 40
MAX_JOINT_CORRECTIONS = 4

_OPERATION_ALIASES = {
    "relabel": "label", "change-label": "label", "rename": "label", "set-label": "label",
    "swap-fraction": "swap", "swap-operands": "swap", "swap-frac": "swap",
    "move_script": "move-script", "move-script": "move-script", "move": "move-script",
}

_ROLE_LABELS = {"top": "numerator", "bottom": "denominator", "sup": "superscript",
                "sub": "subscript", "body": "radicand", "left": "left operand",
                "right": "right operand", "base": "base"}


class Conflict(ValueError):
    """The requested revision cannot be applied against the stored board."""

    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details if isinstance(details, dict) else {}


class BoardNotFound(LookupError):
    pass


def iso_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def part_path(tree, target):
    """The raw role path shown by the board editor's part selector."""
    def visit(node, trail):
        if node["id"] == target:
            return "Expression" + "".join(f" / {role}" for role in trail)
        for role, child in node["children"].items():
            found = visit(child, trail + [role])
            if found is not None:
                return found
        return None

    return visit(tree, []) or "Expression"


def role_path(tree, target):
    """Human-readable role path used by the classroom evidence views."""
    def visit(node, trail):
        if node["id"] == target:
            return "Expression" + "".join(f" / {_ROLE_LABELS.get(role, role)}" for role in trail)
        for role, child in node["children"].items():
            found = visit(child, trail + [role])
            if found is not None:
                return found
        return None

    return visit(tree, []) or "Expression"


def normalize_spec(raw, index=0):
    """Normalize one correction payload, accepting the entry's spellings."""
    if not isinstance(raw, dict):
        raise ValueError(f"Correction {index + 1} must be an object naming a part and a change.")
    node = raw.get("node", raw.get("target", raw.get("part", raw.get("node_id"))))
    operation = raw.get("operation", raw.get("op", raw.get("action")))
    if not isinstance(node, str) or not node.strip():
        raise ValueError(f"Choose an expression part for correction {index + 1}.")
    if not isinstance(operation, str) or not operation.strip():
        raise ValueError(f"Choose a correction for part {node}.")
    operation = _OPERATION_ALIASES.get(operation.strip(), operation.strip())
    if operation not in CONTENT_OPERATIONS:
        raise ValueError(
            "The joint revision entry accepts label, swap, and move-script corrections.")
    value = raw.get("value", raw.get("label", raw.get("to")))
    if operation != "label":
        value = None
    elif value is not None and not isinstance(value, str):
        raise ValueError("The corrected symbol must be written as text.")
    actor = ""
    for key in ("actor", "teacher", "author", "by", "name"):
        candidate = raw.get(key)
        if isinstance(candidate, str) and candidate.strip():
            actor = candidate
            break
    actor = " ".join(actor.split())[:ACTOR_LIMIT]
    spec = {"node": node.strip(), "operation": operation, "value": value, "actor": actor}
    client_id = raw.get("id", raw.get("correction_id", raw.get("cid")))
    if isinstance(client_id, str) and 1 <= len(client_id) <= 64 and all(
            char.isascii() and (char.isalnum() or char in "-_") for char in client_id):
        spec["client_id"] = client_id
    return spec


def correction_effect(part, operation, value):
    """Return ``(before, after)`` descriptions of a correction's effect.

    The description is computed from the part's current (common-base) state,
    so it stays valid for the ledger even though the tree is mutated in place.
    """
    kind, children = part["kind"], part["children"]
    if operation == "label":
        return part.get("value"), value
    if operation == "swap":
        if kind != "frac" or "top" not in children or "bottom" not in children:
            raise ValueError("This correction does not apply to the selected node.")
        top, bottom = children["top"], children["bottom"]

        def description(child):
            return child.get("value") or child["kind"]

        before = {"top": description(top), "bottom": description(bottom)}
        after = {"top": description(bottom), "bottom": description(top)}
        return before, after
    if kind != "scripts" or not ({"sub", "sup"} & set(children)):
        raise ValueError("This correction does not apply to the selected node.")
    source = "sub" if "sub" in children else "sup"
    destination = "sup" if source == "sub" else "sub"
    return source, destination


def make_record(spec, seq, base_revision, result_revision, path, readable_path,
                evidence, before, after, created):
    record_id = spec.get("client_id") or uuid4().hex
    return {
        "id": record_id,
        "seq": seq,
        "base_revision": base_revision,
        "revision": result_revision,
        "actor": spec["actor"],
        "node": spec["node"],
        "path": path,
        "role_path": readable_path,
        "kind": None,  # filled by the caller when the base part is available
        "operation": spec["operation"],
        "value": spec["value"] if spec["operation"] == "label" else None,
        "before": before,
        "after": after,
        "strokes": sorted(evidence),
        "created": created,
    }


def correction_index(records):
    """Map board node ids and original stroke ids to correction record ids."""
    by_node, by_stroke = {}, {}
    for record in records or []:
        by_node.setdefault(record["node"], []).append(record["id"])
        for stroke in record.get("strokes", []):
            by_stroke.setdefault(stroke, []).append(record["id"])
    return {"by_node": by_node, "by_stroke": by_stroke}


class Reviews:
    def __init__(self, database, adapter=None):
        self.database = database
        self.adapter = adapter if adapter is not None else OfflineSuggester()
        with closing(self.connect()) as connection, connection:
            connection.execute("""CREATE TABLE IF NOT EXISTS boards (
                id TEXT PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL
            )""")

    def connect(self):
        return sqlite3.connect(self.database)

    def create(self, rows, title):
        if not isinstance(title, str) or not title.strip() or len(title) > 80:
            raise ValueError("A title needs 1 to 80 characters.")
        strokes = read_strokes(rows)
        tree = self.adapter.suggest(strokes)
        validate(tree, {stroke.id for stroke in strokes})
        payload = {"title": title.strip(), "adapter": self.adapter.name,
                   "strokes": [stroke.record() for stroke in strokes],
                   "tree": tree, "confirmed": [], "corrections": []}
        identity = uuid4().hex
        with closing(self.connect()) as connection, connection:
            connection.execute("INSERT INTO boards VALUES (?, 1, ?)", (identity, json.dumps(payload)))
        return self.get(identity)

    def load(self, connection, identity):
        row = connection.execute("SELECT revision, payload FROM boards WHERE id = ?", (identity,)).fetchone()
        if row is None:
            raise BoardNotFound("Board not found.")
        return row[0], json.loads(row[1])

    def get(self, identity):
        with closing(self.connect()) as connection:
            revision, payload = self.load(connection, identity)
        return self.present(identity, revision, payload)

    def list(self):
        with closing(self.connect()) as connection:
            return [{"id": identity, "revision": revision, "title": json.loads(payload)["title"]}
                    for identity, revision, payload in connection.execute(
                        "SELECT id, revision, payload FROM boards ORDER BY rowid DESC")]

    def corrections(self, identity):
        """Return the append-only correction ledger of a stored board."""
        with closing(self.connect()) as connection:
            _, payload = self.load(connection, identity)
        return payload.get("corrections", [])

    def present(self, identity, revision, payload):
        data = dict(payload)
        data.setdefault("corrections", [])
        return dict(data, id=identity, revision=revision, svg=render(payload["tree"]),
                    evidence={part["id"]: subtree_ink(part) for part in walk(payload["tree"])})

    def revise(self, identity, revision, target, operation, value=None, *, actor=""):
        if type(revision) is not int:
            raise ValueError("Provide the revision visible in the review.")
        if operation not in ("confirm", "unconfirm") and operation not in CONTENT_OPERATIONS:
            raise ValueError("This correction does not apply to the selected node.")
        created = iso_now()
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            current, payload = self.load(connection, identity)
            if revision != current:
                raise Conflict("This board was changed. Reopen it before saving another correction.")
            tree = payload["tree"]
            part = next((item for item in walk(tree) if item["id"] == target), None)
            if part is None:
                raise ValueError("Choose a node in the board.")
            confirmed = set(payload["confirmed"])
            record = None
            if operation == "confirm":
                confirmed.add(target)
            elif operation == "unconfirm":
                confirmed.discard(target)
            else:
                for ancestor in walk(tree):
                    if ancestor["id"] in confirmed and any(item is part for item in walk(ancestor)):
                        raise Conflict("Release the confirmation containing this node before editing it.")
                evidence = sorted(set(subtree_ink(part)))
                path = part_path(tree, target)
                readable = role_path(tree, target)
                # Prove the operation/value fits this node before computing the
                # ledger effect, so a kind mismatch is a friendly 422 rather
                # than a KeyError while reading missing child roles.
                probe = deepcopy(tree)
                probe_part = next(item for item in walk(probe) if item["id"] == target)
                self.correct(probe_part, operation, value)
                before, after = correction_effect(part, operation, value)
                self.correct(part, operation, value)
                ledger = payload.setdefault("corrections", [])
                record = make_record(
                    {"node": target, "operation": operation, "value": value, "actor": actor or ""},
                    len(ledger) + 1, current, current + 1, path, readable,
                    evidence, before, after, created)
                record["kind"] = part["kind"]
                ledger.append(record)
            validate(tree, {stroke["id"] for stroke in payload["strokes"]})
            payload["confirmed"] = sorted(confirmed)
            connection.execute("UPDATE boards SET revision = ?, payload = ? WHERE id = ?",
                               (current + 1, json.dumps(payload), identity))
        result = self.present(identity, current + 1, payload)
        if record is not None:
            result["applied_corrections"] = [record]
            result["merge"] = {"count": 1, "base_revision": current, "revision": current + 1}
        return result

    # -- Joint entry -------------------------------------------------------

    def revise_pair(self, identity, revision, first, second=None):
        """Adopt two corrections sharing one base revision atomically.

        The two corrections may be passed as two spec mappings/tuples or as a
        single list/tuple of two specs.
        """
        if second is None:
            changes = first
        else:
            changes = [first, second]
        return self.revise_many(identity, revision, changes)

    #: Descriptive aliases for callers that think in terms of two teachers.
    revise_two = revise_pair
    merge_pair = revise_pair

    def revise_many(self, identity, revision, changes):
        """Validate and commit one atomic batch of local corrections.

        All planning and conflict analysis happens before the single write, so
        a rejected pair never leaves either correction half-saved.
        """
        if type(revision) is not int:
            raise ValueError("Provide the revision visible in the review.")
        if isinstance(changes, dict):
            changes = [changes]
        if not isinstance(changes, (list, tuple)) or not 1 <= len(changes) <= MAX_JOINT_CORRECTIONS:
            raise ValueError("Send the two local corrections together as a list.")
        specs = [normalize_spec(raw, index) for index, raw in enumerate(changes)]
        created = iso_now()
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            current, payload = self.load(connection, identity)
            if revision != current:
                raise Conflict("This board was changed. Reopen it before saving another correction.")
            tree = payload["tree"]
            confirmed = set(payload.get("confirmed", []))
            ledger = payload.setdefault("corrections", [])

            # Plan every correction against the common base: locate its part,
            # respect confirmations, and prove the operation/value is valid.
            plans = []
            for index, spec in enumerate(specs):
                part = next((item for item in walk(tree) if item["id"] == spec["node"]), None)
                if part is None:
                    raise ValueError("Choose a node in the board.")
                for ancestor in walk(tree):
                    if ancestor["id"] in confirmed and any(item is part for item in walk(ancestor)):
                        raise Conflict(
                            "Release the confirmation containing this node before editing it.")
                probe = deepcopy(tree)
                probe_part = next(item for item in walk(probe) if item["id"] == spec["node"])
                self.correct(probe_part, spec["operation"], spec["value"])
                before, after = correction_effect(part, spec["operation"], spec["value"])
                plans.append({
                    "spec": spec,
                    "kind": part["kind"],
                    "evidence": sorted(set(subtree_ink(part))),
                    "path": part_path(tree, spec["node"]),
                    "role_path": role_path(tree, spec["node"]),
                    "before": before,
                    "after": after,
                })

            # The required two-correction collision gate.
            if len(plans) == 2:
                self.check_pair_conflict(plans, tree)

            # Apply the accepted corrections to one tree and write once.
            records = []
            for offset, plan in enumerate(plans):
                spec = plan["spec"]
                part = next(item for item in walk(tree) if item["id"] == spec["node"])
                self.correct(part, spec["operation"], spec["value"])
                record = make_record(
                    spec, len(ledger) + offset + 1, current, current + 1,
                    plan["path"], plan["role_path"], plan["evidence"],
                    plan["before"], plan["after"], created)
                record["kind"] = plan["kind"]
                ledger.append(record)
                records.append(record)

            validate(tree, {stroke["id"] for stroke in payload["strokes"]})
            payload["confirmed"] = sorted(confirmed)
            connection.execute("UPDATE boards SET revision = ?, payload = ? WHERE id = ?",
                               (current + 1, json.dumps(payload), identity))

        result = self.present(identity, current + 1, payload)
        result["applied_corrections"] = records
        result["merge"] = {
            "count": len(records),
            "pair": len(records) == 2,
            "base_revision": current,
            "revision": current + 1,
            "correction_ids": [record["id"] for record in records],
        }
        return result

    def check_pair_conflict(self, plans, base_tree):
        """Raise :class:`Conflict` naming the shared original stroke(s).

        Disjoint evidence and structure always merge. Overlapping evidence is
        safe when the two transformations commute (for example swapping a
        fraction while relabelling an operand inside it); a non-commuting pair
        is a genuine disagreement on the same original pen and is rejected
        wholesale.
        """
        first, second = plans
        shared = sorted(set(first["evidence"]) & set(second["evidence"]))

        def signature_in_order(order):
            staged = deepcopy(base_tree)
            for index in order:
                spec = plans[index]["spec"]
                part = next(item for item in walk(staged) if item["id"] == spec["node"])
                self.correct(part, spec["operation"], spec["value"])
            return signature(staged)

        try:
            commutes = signature_in_order((0, 1)) == signature_in_order((1, 0))
        except ValueError:
            commutes = False
        if commutes:
            return

        brief = lambda plan, slot: {
            "slot": slot, "actor": plan["spec"]["actor"], "node": plan["spec"]["node"],
            "path": plan["role_path"], "operation": plan["spec"]["operation"],
            "value": plan["spec"]["value"], "strokes": plan["evidence"],
        }
        details = {
            "code": "correction-stroke-conflict",
            "saved": False,
            "strokes": shared,
            "nodes": sorted({first["spec"]["node"], second["spec"]["node"]}),
            "conflict": {"code": "correction-stroke-conflict", "strokes": shared,
                         "corrections": [brief(first, 0), brief(second, 1)]},
        }
        if shared:
            named = ", ".join(shared)
            stroke_word = "stroke" if len(shared) == 1 else "strokes"
            message = (
                f"The two corrections conflict on the same original pen {stroke_word} "
                f"{named}: their requested changes cannot both be adopted. "
                "Neither correction was saved, so the confirmed classroom draft is unchanged."
            )
        else:
            message = (
                "The two local corrections ask for incompatible changes to the same expression "
                "part. Neither correction was saved, so the confirmed classroom draft is unchanged."
            )
        raise Conflict(message, details)

    def correct(self, part, operation, value):
        kind, children = part["kind"], part["children"]
        if operation == "label" and kind in ("atom", "binary"):
            labels = LABELS if kind == "atom" else OPERATORS
            if not isinstance(value, str) or value not in labels:
                raise ValueError("Choose a label valid for the selected node.")
            part["value"] = value
        elif operation == "swap" and kind == "frac":
            children["top"], children["bottom"] = children["bottom"], children["top"]
        elif operation == "move-script" and kind == "scripts" and len(children) == 2:
            source = "sub" if "sub" in children else "sup"
            destination = "sup" if source == "sub" else "sub"
            children[destination] = children.pop(source)
        else:
            raise ValueError("This correction does not apply to the selected node.")

    def compare(self, first, second):
        with closing(self.connect()) as connection:
            connection.execute("BEGIN")
            left_revision, left = self.load(connection, first)
            right_revision, right = self.load(connection, second)
        return dict(compare(left["tree"], right["tree"]),
                    revisions=[left_revision, right_revision])
