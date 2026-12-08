"""Two-teacher joint corrections on one common board revision.

Covers the requirement that the original revision entry accepts two local
corrections with a shared starting point, merges non-colliding evidence and
structure atomically, rejects same-stroke disagreements while naming the stroke
and preserving the confirmed classroom draft, and lets classroom evidence
point back to each real correction.
"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from http.server import ThreadingHTTPServer

from inkequate.expr import node, walk
from inkequate.classroom.packets import Lessons
from inkequate.classroom.report import html_report
from inkequate.review import Conflict, Reviews
from inkequate.web import handler_for


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = {row["id"]: row for row in json.loads((ROOT / "samples/boards.json").read_bytes())}


class TwoFractionAdapter:
    """A board with two independent fractions and eight owned pen strokes."""

    name = "Two fraction stub adapter"

    def suggest(self, strokes):
        return node("binary", value="+",
                    left=node("frac", ink=["s1"],
                              top=node("atom", value="x", ink=["s2", "s3"]),
                              bottom=node("atom", value="2", ink=["s4"])),
                    right=node("frac", ink=["s5"],
                               top=node("atom", value="y", ink=["s6", "s7"]),
                               bottom=node("atom", value="3", ink=["s8"])))


def two_fraction_strokes():
    return [[[10 + index * 7, 20 + index], [14 + index * 7, 26 + index]]
            for index in range(8)]


class JointMergeTest(TestCase):
    def setUp(self):
        self.files = TemporaryDirectory()
        self.addCleanup(self.files.cleanup)
        self.db = Path(self.files.name) / "joint.sqlite3"
        self.reviews = Reviews(self.db, TwoFractionAdapter())
        self.lessons = Lessons(self.reviews)
        self.board = self.reviews.create(two_fraction_strokes(), "Two fractions")
        self.tree = self.board["tree"]
        self.left = self.tree["children"]["left"]
        self.right = self.tree["children"]["right"]
        self.left_top = self.left["children"]["top"]
        self.left_bottom = self.left["children"]["bottom"]
        self.right_top = self.right["children"]["top"]
        self.right_bottom = self.right["children"]["bottom"]
        self.lesson = self.lessons.create(
            {"title": "Joint marking", "criteria": [{"label": "Fractions", "weight": 2}]})

    def attach_draft(self, board=None, revision=None, label="Confirmed classroom draft"):
        board = board or self.board
        revision = board["revision"] if revision is None else revision
        result = self.lessons.edit(self.lesson["id"], {
            "action": "attach", "revision": self.lesson["revision"],
            "board": board["id"], "board_revision": revision, "label": label})
        self.lesson = result
        return result["cards"][-1]

    def pair(self, first, second, revision=1):
        return self.reviews.revise_pair(self.board["id"], revision, first, second)

    # -- happy path -------------------------------------------------------

    def test_two_disjoint_fraction_corrections_are_adopted_together(self):
        result = self.pair(
            {"node": self.left_top["id"], "operation": "label", "value": "y", "actor": "Teacher A"},
            {"node": self.right_bottom["id"], "operation": "label", "value": "4", "actor": "Teacher B"},
        )
        self.assertEqual(result["revision"], 2)
        # Both local corrections are visible in the one merged board.
        self.assertEqual(result["tree"]["children"]["left"]["children"]["top"]["value"], "y")
        self.assertEqual(result["tree"]["children"]["right"]["children"]["bottom"]["value"], "4")
        # The untouched fraction and its evidence survive.
        self.assertEqual(result["tree"]["children"]["left"]["children"]["bottom"]["value"], "2")
        self.assertEqual(result["tree"]["children"]["right"]["children"]["top"]["value"], "y")

        records = result["corrections"]
        self.assertEqual(len(records), 2)
        self.assertEqual(len({record["id"] for record in records}), 2)
        self.assertEqual([record["actor"] for record in records], ["Teacher A", "Teacher B"])
        self.assertEqual([record["base_revision"] for record in records], [1, 1])
        self.assertEqual([record["revision"] for record in records], [2, 2])
        # Each record points at the real original strokes of its own correction.
        by_node = {record["node"]: record for record in records}
        self.assertEqual(by_node[self.left_top["id"]]["strokes"], ["s2", "s3"])
        self.assertEqual(by_node[self.right_bottom["id"]]["strokes"], ["s8"])
        self.assertEqual(by_node[self.left_top["id"]]["before"], "x")
        self.assertEqual(by_node[self.left_top["id"]]["after"], "y")
        self.assertEqual(by_node[self.right_bottom["id"]]["before"], "3")
        self.assertEqual(by_node[self.right_bottom["id"]]["after"], "4")
        self.assertEqual(result["merge"]["correction_ids"], [record["id"] for record in records])

        # Persisted reopen shows the same merged revision and ledger.
        reopened = Reviews(self.db).get(self.board["id"])
        self.assertEqual(reopened["revision"], 2)
        self.assertEqual(len(reopened["corrections"]), 2)
        self.assertEqual(reopened["evidence"][self.left_top["id"]], ["s2", "s3"])
        self.assertCountEqual([stroke["id"] for stroke in reopened["strokes"]],
                              [f"s{i}" for i in range(1, 9)])

    def test_two_fraction_level_operations_on_separate_fractions_merge(self):
        result = self.pair(
            {"node": self.left["id"], "operation": "swap", "actor": "Teacher A"},
            {"node": self.right["id"], "operation": "swap", "actor": "Teacher B"},
        )
        self.assertEqual(result["revision"], 2)
        self.assertEqual(result["tree"]["children"]["left"]["children"]["top"]["value"], "2")
        self.assertEqual(result["tree"]["children"]["left"]["children"]["bottom"]["value"], "x")
        self.assertEqual(result["tree"]["children"]["right"]["children"]["top"]["value"], "3")
        self.assertEqual(result["tree"]["children"]["right"]["children"]["bottom"]["value"], "y")
        records = result["corrections"]
        self.assertEqual({tuple(record["strokes"]) for record in records},
                         {("s1", "s2", "s3", "s4"), ("s5", "s6", "s7", "s8")})

    def test_commuting_overlapping_evidence_is_merged(self):
        # Swapping a fraction and relabelling an operand inside it compose:
        # the relabelled atom keeps its new value wherever the swap moves it.
        result = self.pair(
            {"node": self.left["id"], "operation": "swap"},
            {"node": self.left_top["id"], "operation": "label", "value": "7"},
        )
        self.assertEqual(result["revision"], 2)
        left = result["tree"]["children"]["left"]
        self.assertEqual(left["children"]["top"]["value"], "2")  # old denominator moved up
        moved_atom = next(p for p in walk(result["tree"]) if p["id"] == self.left_top["id"])
        self.assertEqual(moved_atom["value"], "7")
        self.assertIs(left["children"]["bottom"], moved_atom)  # relabelled numerator moved down

    # -- conflict path ----------------------------------------------------

    def test_same_stroke_disagreement_names_the_stroke_and_saves_nothing(self):
        card = self.attach_draft()
        lesson_revision_before = self.lesson["revision"]
        with self.assertRaises(Conflict) as raised:
            self.pair(
                {"node": self.left_top["id"], "operation": "label", "value": "3", "actor": "Teacher A"},
                {"node": self.left_top["id"], "operation": "label", "value": "9", "actor": "Teacher B"},
            )
        error = raised.exception
        self.assertIn("s2", str(error))
        self.assertIn("s3", str(error))
        self.assertEqual(error.details["code"], "correction-stroke-conflict")
        self.assertEqual(error.details["strokes"], ["s2", "s3"])
        self.assertFalse(error.details["saved"])
        self.assertEqual([c["slot"] for c in error.details["conflict"]["corrections"]], [0, 1])

        # No half: the board stays at the common base revision with the old value.
        stored = self.reviews.get(self.board["id"])
        self.assertEqual(stored["revision"], 1)
        self.assertEqual(stored["tree"]["children"]["left"]["children"]["top"]["value"], "x")
        self.assertEqual(stored["corrections"], [])

        # The originally confirmed classroom draft (frozen card + packet) is intact.
        reopened_lessons = Lessons(self.reviews)
        packet_revision, packet = reopened_lessons.bundle(self.lesson["id"])
        self.assertEqual(packet_revision, lesson_revision_before)
        stored_card = packet["cards"][-1]
        self.assertEqual(stored_card["id"], card["id"])
        self.assertEqual(stored_card["board_revision"], 1)
        self.assertEqual(stored_card["board"]["tree"]["children"]["left"]["children"]["top"]["value"], "x")
        evidence = reopened_lessons.evidence(self.lesson["id"], card["id"])
        self.assertEqual(evidence["revision"], 1)
        self.assertEqual(evidence["tree"]["children"]["left"]["children"]["top"]["value"], "x")
        self.assertEqual(evidence["provenance"]["corrections"], [])

    def test_invalid_second_correction_rolls_back_the_whole_pair(self):
        with self.assertRaises(ValueError):
            self.pair(
                {"node": self.right_bottom["id"], "operation": "label", "value": "4"},
                {"node": self.left["id"], "operation": "label", "value": "x"},  # frac cannot label
            )
        stored = self.reviews.get(self.board["id"])
        self.assertEqual(stored["revision"], 1)
        self.assertEqual(stored["tree"]["children"]["right"]["children"]["bottom"]["value"], "3")
        self.assertEqual(stored["corrections"], [])

    def test_stale_common_revision_is_rejected_without_write(self):
        with self.assertRaisesRegex(Conflict, "changed"):
            self.pair(
                {"node": self.left_top["id"], "operation": "label", "value": "3"},
                {"node": self.right_bottom["id"], "operation": "label", "value": "4"},
                revision=99,
            )
        self.assertEqual(self.reviews.get(self.board["id"])["revision"], 1)

    def test_confirmation_protects_a_joint_edit_inside_it(self):
        self.reviews.revise(self.board["id"], 1, self.left["id"], "confirm")
        with self.assertRaisesRegex(Conflict, "Release the confirmation"):
            self.pair(
                {"node": self.left_top["id"], "operation": "label", "value": "3"},
                {"node": self.right_bottom["id"], "operation": "label", "value": "4"},
                revision=2,
            )
        stored = self.reviews.get(self.board["id"])
        self.assertEqual(stored["revision"], 2)  # only the confirm was saved
        self.assertEqual(stored["tree"]["children"]["left"]["children"]["top"]["value"], "x")

    # -- classroom provenance ---------------------------------------------

    def test_classroom_evidence_points_back_to_both_real_corrections(self):
        card = self.attach_draft()
        merged = self.pair(
            {"node": self.left_top["id"], "operation": "label", "value": "y", "actor": "Teacher A"},
            {"node": self.right_bottom["id"], "operation": "label", "value": "4", "actor": "Teacher B"},
        )
        evidence = self.lessons.evidence(self.lesson["id"], card["id"])
        # The classroom draft itself remains the confirmed r1 expression.
        self.assertEqual(evidence["revision"], 1)
        self.assertEqual(evidence["tree"]["children"]["left"]["children"]["top"]["value"], "x")
        self.assertEqual(evidence["tree"]["children"]["right"]["children"]["bottom"]["value"], "3")
        # The evidence payload carries both real correction records and links.
        provenance = evidence["provenance"]
        self.assertEqual(provenance["card_revision"], 1)
        self.assertEqual(provenance["current_revision"], 2)
        self.assertEqual(provenance["descendant_ids"], merged["merge"]["correction_ids"])
        links = provenance["links"]
        cid_a, cid_b = merged["merge"]["correction_ids"]
        self.assertEqual(links["by_stroke"]["s2"], [cid_a])
        self.assertEqual(links["by_stroke"]["s3"], [cid_a])
        self.assertEqual(links["by_stroke"]["s8"], [cid_b])
        self.assertEqual(links["by_node"][self.left_top["id"]], [cid_a])
        self.assertEqual(links["by_node"][self.right_bottom["id"]], [cid_b])
        # Every correction is independently identifiable and evidence-backed.
        records = {record["id"]: record for record in provenance["corrections"]}
        self.assertEqual(records[cid_a]["actor"], "Teacher A")
        self.assertEqual(records[cid_b]["actor"], "Teacher B")
        self.assertTrue(records[cid_a]["strokes"] and records[cid_b]["strokes"])

        # The printable handout for the packet includes the correction trail.
        revision, packet = self.lessons.bundle(self.lesson["id"])
        printed = html_report(packet, revision).decode("utf-8")
        # The card snapshot predates the merge, so the live trail is not baked
        # into the frozen handout; attach the merged revision instead below.
        self.assertIn("Original pen strokes", printed)

    def test_attached_merged_revision_handout_lists_both_corrections(self):
        merged = self.pair(
            {"node": self.left_top["id"], "operation": "label", "value": "y", "actor": "Teacher A"},
            {"node": self.right_bottom["id"], "operation": "label", "value": "4", "actor": "Teacher B"},
        )
        card = self.attach_draft(board=merged, revision=2, label="Merged classroom draft")
        _, packet = self.lessons.bundle(self.lesson["id"])
        printed = html_report(packet, self.lesson["revision"]).decode("utf-8")
        self.assertIn("Correction trail", printed)
        self.assertIn("Teacher A", printed)
        self.assertIn("Teacher B", printed)
        self.assertIn("s2, s3", printed)
        self.assertIn("s8", printed)
        for record in merged["corrections"]:
            self.assertIn(record["id"][:12], printed)

    # -- HTTP entry --------------------------------------------------------

    def test_http_original_review_entry_accepts_pair_and_reports_conflict(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.reviews)) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            base = f"http://127.0.0.1:{server.server_port}"

            def request(path, payload):
                req = Request(base + path, json.dumps(payload).encode(),
                              {"Content-Type": "application/json"})
                try:
                    with urlopen(req, timeout=5) as response:
                        return response.status, json.load(response)
                except HTTPError as error:
                    with error:
                        return error.code, json.loads(error.read().decode())

            try:
                path = "/api/boards/" + self.board["id"] + "/review"
                status, body = request(path, {
                    "revision": 1,
                    "corrections": [
                        {"node": self.left_top["id"], "operation": "label", "value": "y",
                         "actor": "Teacher A"},
                        {"node": self.right_bottom["id"], "operation": "label", "value": "4",
                         "actor": "Teacher B"},
                    ],
                })
                self.assertEqual(status, 200)
                self.assertEqual(body["revision"], 2)
                self.assertEqual(len(body["corrections"]), 2)

                # A conflicting pair on the now-current r2 must first be stale
                # for the old base; use a fresh board for the stroke conflict.
                fresh = self.reviews.create(two_fraction_strokes(), "Conflict board")
                fresh_top = fresh["tree"]["children"]["left"]["children"]["top"]["id"]
                status, body = request("/api/boards/" + fresh["id"] + "/review", {
                    "revision": 1,
                    "edits": [
                        {"node": fresh_top, "operation": "label", "value": "3"},
                        {"node": fresh_top, "operation": "label", "value": "6"},
                    ],
                })
                self.assertEqual(status, 409)
                self.assertEqual(body["strokes"], ["s2", "s3"])
                self.assertEqual(body["conflict"]["code"], "correction-stroke-conflict")
                self.assertIn("s2", body["error"])
                self.assertEqual(self.reviews.get(fresh["id"])["revision"], 1)

                # The legacy single-correction shape still works on the same route.
                status, body = request(path, {
                    "revision": 2, "node": self.right["id"], "operation": "swap"})
                self.assertEqual(status, 200)
                self.assertEqual(body["revision"], 3)
            finally:
                server.shutdown()
                worker.join()

    def test_http_pair_accepts_first_second_shape_and_alias_route(self):
        with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(self.reviews)) as server:
            worker = Thread(target=server.serve_forever, daemon=True)
            worker.start()
            base = f"http://127.0.0.1:{server.server_port}"
            payload = {
                "revision": 1,
                "first": {"node": self.left_top["id"], "operation": "label", "value": "y"},
                "second": {"node": self.right_top["id"], "operation": "label", "value": "x"},
            }
            req = Request(base + "/api/boards/" + self.board["id"] + "/merge",
                          json.dumps(payload).encode(), {"Content-Type": "application/json"})
            with urlopen(req, timeout=5) as response:
                body = json.load(response)
            self.assertEqual(response.status, 200)
            self.assertEqual(body["revision"], 2)
            self.assertEqual(body["tree"]["children"]["left"]["children"]["top"]["value"], "y")
            self.assertEqual(body["tree"]["children"]["right"]["children"]["top"]["value"], "x")


class SampleScenarioTest(TestCase):
    """The shipped 'ratio' sample is one fraction with two editable places."""

    def setUp(self):
        self.files = TemporaryDirectory()
        self.addCleanup(self.files.cleanup)
        self.reviews = Reviews(Path(self.files.name) / "ratio.sqlite3")
        self.ratio = self.reviews.create(SAMPLES["ratio"]["strokes"], "Simple ratio")
        tree = self.ratio["tree"]
        self.top = tree["children"]["top"]
        self.bottom = tree["children"]["bottom"]

    def test_two_teachers_fix_the_two_operands_without_overwrite(self):
        result = self.reviews.revise_pair(self.ratio["id"], 1,
            {"node": self.top["id"], "operation": "label", "value": "y", "actor": "Ms. A"},
            {"node": self.bottom["id"], "operation": "label", "value": "5", "actor": "Mr. B"})
        self.assertEqual(result["revision"], 2)
        self.assertEqual(result["tree"]["children"]["top"]["value"], "y")
        self.assertEqual(result["tree"]["children"]["bottom"]["value"], "5")
        self.assertEqual([r["actor"] for r in result["corrections"]], ["Ms. A", "Mr. B"])

    def test_both_correcting_the_same_digit_stroke_conflicts_with_stroke_id(self):
        with self.assertRaises(Conflict) as raised:
            self.reviews.revise_many(self.ratio["id"], 1, [
                {"node": self.bottom["id"], "operation": "label", "value": "7"},
                {"node": self.bottom["id"], "operation": "label", "value": "8"},
            ])
        self.assertEqual(raised.exception.details["strokes"], ["s4"])
        self.assertIn("s4", str(raised.exception))
        self.assertEqual(self.reviews.get(self.ratio["id"])["revision"], 1)
