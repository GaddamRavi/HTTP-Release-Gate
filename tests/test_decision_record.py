"""The record of decisions on one made-up pull request, over several runs: reviewers A and B, author C, outsider D."""

import contextlib
import copy
import io
import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from jsonschema import Draft202012Validator
from test_finding_decisions import (
    BASE,
    FACTS,
    HEAD,
    MOVED,
    ONE,
    ROOT,
    TWO,
    A,
    B,
    C,
    D,
    approve,
    ids,
    policy,
    reject,
    report,
    revoke,
)

from tools import decision_record as Q
from tools import finding_decisions as F

SCHEMA = json.loads((ROOT / "docs/policy-decisions-v1.schema.json").read_text(encoding="utf-8"))
EXAMPLE = ROOT / "examples/policy-review/decisions-v1.json"
LATER = "2026-12-30T12:00:00Z"
NEXT = ids(**MOVED)[0]


def say(*bodies):
    """Comments with an ID and a time in their order."""
    return [
        {
            "id": 101 + i,
            "author_id": author,
            "author_type": "User",
            "created_at": f"2026-12-30T10:{i:02}:00Z",
            "last_edited_at": None,
            "body": body,
        }
        for i, (author, body) in enumerate(bodies)
    ]


def edit(comments, position, body=None):
    comments = copy.deepcopy(comments)
    comments[position] |= {"last_edited_at": LATER} | ({} if body is None else {"body": body})
    return comments


def look(comments, saved=None, run=7, start="EMPTY", **changes):
    return Q.record(run, saved, start, **FACTS | changes, comments=comments)


def entries(made, kind=None):
    return [entry for entry in made["entries"] if kind in (None, entry["type"])]


def worth(made):
    """What each command was worth, in the order in which that was seen."""
    found = {}
    for entry in entries(made, "VALIDITY"):
        found.setdefault(entry["comment_id"], []).append(entry["validity"])
    return found


def example():
    """Approval, rejection, revocation, a new commit, a deleted comment: what `decisions-v1.json` holds."""
    comments = say(
        (A, approve(ONE) + "\nReason: TICKET-12, traffic doubled"),
        (B, reject(TWO) + "\nReason: no limit at all"),
        (B, revoke(TWO)),
        (A, approve(NEXT)),
        (B, reject(NEXT)),
    )
    made = look(comments[:2])[1]
    made = look(comments[:3], made, 8)[1]
    made = look(comments[:4], made, 9, **MOVED)[1]
    made = look(comments, made, 10, **MOVED)[1]
    return look(comments[:4], made, 11, **MOVED)[1]


class DecisionRecord(unittest.TestCase):
    def check(self, made, saved=None):
        """What holds for every record: the schema, the old entries as they were, and a saved one that reads back."""
        Draft202012Validator(SCHEMA).validate(made)
        self.assertEqual(made["entries"][: len(saved["entries"]) if saved else 0], saved["entries"] if saved else [])
        self.assertEqual([entry["entry"] for entry in made["entries"]], list(range(1, len(made["entries"]) + 1)))
        self.assertIs(made["authorizes_deployment"], False)
        Q.history(made)

    def test_who_decided_what_and_when(self):
        result, made = look(say((A, approve(ONE) + "\nReason: TICKET-12"), (B, reject(TWO))))
        self.check(made)
        self.assertEqual(
            [entry["type"] for entry in made["entries"]], ["START", "FINDINGS", *["COMMAND"] * 2, *["VALIDITY"] * 2]
        )
        self.assertEqual(
            entries(made, "COMMAND")[0],
            {
                "entry": 3,
                "run": 7,
                "type": "COMMAND",
                "comment_id": 101,
                "action": "approve",
                "finding_id": ONE,
                "actor_id": A,
                "created_at": "2026-12-30T10:00:00Z",
                "edited_at": None,
                "supplied": {"verified": False, "reason": "TICKET-12", "omitted": False},
            },
        )
        found = made["entries"][1]
        self.assertEqual((found["head_sha"], found["findings"][1]["check"]), (HEAD, "max-p99-ms"))
        self.assertEqual((made["repository_id"], made["pull_request"]), (1001, 42))
        self.assertEqual(result, F.decide(**FACTS, comments=say((A, approve(ONE)), (B, reject(TWO)))))
        self.assertEqual(made["current"]["result"], "REJECTED")

    def test_the_same_events_again_add_nothing(self):
        comments = say((A, approve(ONE)), (B, reject(ONE)), (B, revoke(ONE)), (D, approve(TWO)))
        made = look(comments)[1]
        for again in (comments, [*reversed(comments), *comments]):
            self.assertEqual(Q.dump(look(again, made, 8)[1]), Q.dump(made))

    def test_a_revocation_ends_a_decision_and_stays(self):
        comments = say((A, approve(ONE)), (B, reject(TWO)), (A, revoke(ONE)), (B, approve(TWO)))
        first = look(comments[:2])[1]
        made = look(comments, first, 8)[1]
        self.check(made, first)
        self.assertEqual(
            worth(made), {101: ["COUNTS", "ENDED"], 102: ["COUNTS", "ENDED"], 103: ["COUNTS"], 104: ["COUNTS"]}
        )
        ended = [entry for entry in entries(made, "VALIDITY") if entry["validity"] == "ENDED"]
        self.assertEqual(
            [(entry["comment_id"], entry["ended_by"], entry["run"]) for entry in ended], [(101, 103, 8), (102, 104, 8)]
        )

    def test_a_new_commit_or_policy_invalidates(self):
        comments = say((A, approve(ONE)), (A, approve("0" * 32)))
        first = look(comments)[1]
        for name, changes in {"commit": MOVED, "policy": {"base_policy": BASE + b"\n"}}.items():
            with self.subTest(name):
                result, made = look(comments, first, 8, **changes)
                self.check(made, first)
                self.assertEqual(result["result"], "PENDING")
                self.assertEqual(worth(made), {101: ["COUNTS", "INVALIDATED"], 102: ["UNKNOWN_FINDING"]})
                self.assertEqual(len(entries(made, "FINDINGS")), 2)
                # Back to the findings of before: the approval is one of them again.
                back = look(comments, made, 9)[1]
                self.assertEqual(worth(back)[101], ["COUNTS", "INVALIDATED", "COUNTS"])

    def test_a_removed_rejection_revives_no_approval(self):
        comments = say((A, approve(ONE)), (A, approve(TWO)), (B, reject(TWO)))
        first = look(comments[:2])[1]
        self.assertEqual(first["current"]["result"], "ALL_APPROVED")
        first = look(comments, first, 8)[1]
        self.assertEqual((first["current"]["result"], Q.notes(first)), ("REJECTED", []))
        for name, (now, expected) in {
            "deleted": (comments[:2], "DELETED"),
            "edited to text": (edit(comments, 2, "Fine with me"), "EDITED"),
            "edited to a revocation": (edit(comments, 2, revoke(TWO)), "EDITED"),
            "edited to an approval": (edit(comments, 2, approve(TWO)), "EDITED"),
            "edited to another finding": (edit(comments, 2, reject(ONE)), "COUNTS"),
        }.items():
            with self.subTest(name):
                # The comments alone would approve it again.
                self.assertEqual(F.decide(**FACTS, comments=now)["findings"][1]["state"], "APPROVED")
                result, made = look(now, first, 9)
                self.check(made, first)
                self.assertEqual(result["findings"][1]["state"], "PENDING")
                self.assertEqual(worth(made)[102], ["COUNTS", "NEEDS_RENEWAL"])
                self.assertEqual(worth(made)[103][-1], expected)
                edited, fresh = Q.notes(made)
                self.assertIn("edited or deleted since: 1.", edited)
                self.assertIn("needs a fresh decision: 1,", fresh)
                # The command is kept as it was, and what an edit made of it is a second one.
                said = [entry["action"] for entry in entries(made, "COMMAND") if entry["comment_id"] == 103]
                self.assertEqual((said[0], len(said)), ("reject", 2 if "to a" in name else 1))
                self.assertIn("| reject | max-p99-ms of endpoint 1 at aaaaaaaaaaaa | 103 |", Q.markdown(made))

                # A replay adds nothing, and a new approval of anybody counts.
                self.assertEqual(Q.dump(look(now, made, 10)[1]), Q.dump(made))
                for user in (A, B):
                    (new,) = say((user, approve(TWO)))
                    result, later = look([*now, new | {"id": 104}], made, 10)
                    self.check(later, made)
                    self.assertEqual(result["findings"][1]["approved_by"], [user])
                    self.assertEqual(len(Q.notes(later)), 1)

    def test_an_edit_that_keeps_a_rejection_changes_no_state(self):
        comments = say((A, approve(ONE)), (B, reject(ONE)))
        first = look(comments)[1]
        result, made = look(edit(comments, 1, reject(ONE) + "\nReason: see above"), first, 8)
        self.check(made, first)
        self.assertEqual(
            (result["findings"][0]["state"], worth(made)), ("REJECTED", {101: ["COUNTS"], 102: ["COUNTS"] * 2})
        )
        self.assertEqual(look(comments[:1], made, 9)[0]["findings"][0]["state"], "PENDING")

    def test_a_removed_revocation_revives_only_what_blocks(self):
        for command, state in ((approve, "PENDING"), (reject, "REJECTED")):
            comments = say((A, command(ONE)), (A, revoke(ONE)))
            first = look(comments)[1]
            result, made = look(comments[:1], first, 8)
            self.check(made, first)
            self.assertEqual(result["findings"][0]["state"], state)
        # That of another reviewer is not touched by it.
        comments = say((A, approve(ONE)), (A, revoke(ONE)), (B, approve(ONE)))
        result, _ = look([comments[0], comments[2]], look(comments)[1], 8)
        self.assertEqual(result["findings"][0]["approved_by"], [B])

    def test_a_rejection_removed_while_another_policy_counted(self):
        comments = say((A, approve(ONE)), (B, reject(ONE)))
        first = look(comments)[1]
        away = look(comments, first, 8, **MOVED)[1]
        gone = look(comments[:1], away, 9, **MOVED)[1]
        self.assertEqual(look(comments[:1], gone, 10)[0]["findings"][0]["state"], "PENDING")

    def test_a_record_after_a_missing_one(self):
        comments = say((A, approve(ONE)), (B, reject(TWO)))
        for start, state in (("EMPTY", "APPROVED"), ("MISSING", "PENDING")):
            with self.subTest(start):
                result, made = look(comments, start=start)
                self.check(made)
                self.assertEqual(made["entries"][0], {"entry": 1, "run": 7, "type": "START", "history": start})
                self.assertEqual([row["state"] for row in result["findings"]], [state, "REJECTED"])
                self.assertIn(Q.HISTORY[start], Q.markdown(made))
                (new,) = say((A, approve(ONE)))
                # The start of the last record stays, whatever the next run thinks.
                result, later = look([*comments, new | {"id": 104}], made, 8, start="EMPTY")
                self.check(later, made)
                self.assertEqual(result["findings"][0]["state"], "APPROVED")

    def test_an_edit_to_another_finding_does_not_pass_as_the_old_command(self):
        comments = say((B, reject(ONE)))
        first = look(comments)[1]
        made = look(edit(comments, 0, reject(TWO)), first, 8)[1]
        self.check(made, first)
        self.assertEqual([entry["finding_id"] for entry in entries(made, "COMMAND")], [ONE, TWO])
        rows = [line.split(" | ") for line in Q.markdown(made).splitlines() if " | reject | " in line]
        self.assertEqual([row[5] for row in rows], ["edited", "counts"])

    def test_only_reviewers_get_into_the_record_and_they_stay(self):
        comments = say(
            (A, approve(ONE)), (C, approve(ONE)), (D, reject(ONE)), (B, "approved by user 11"), (B, "/policy findings")
        )
        first = look(comments)[1]
        self.assertEqual(set(worth(first)), {101})
        gone = copy.deepcopy(comments)
        gone[0] |= {"author_id": None, "author_type": None}
        for name, (now, changes) in {
            "left the list": (comments, {"reviewers": [B]}),
            "deleted the account": (gone, {}),
        }.items():
            with self.subTest(name):
                made = look(now, first, 8, **changes)[1]
                self.check(made, first)
                self.assertEqual(worth(made), {101: ["COUNTS", "NOT_ELIGIBLE"]})
                self.assertEqual(entries(made, "COMMAND")[0]["actor_id"], A)

    def test_a_reason_is_kept_only_in_a_safe_form(self):
        for text, expected, omitted in (
            ("\nReason: TICKET-12, größerer Puffer (bis 1.2.)", "TICKET-12, größerer Puffer (bis 1.2.)", False),
            ("\r\nReason: two lines\r\nprivate", "two lines", False),
            ("\nprivate words", None, False),
            ("\n\nReason: on the third line", None, False),
            ("", None, False),
            ("\nReason: " + "x1" * 16, None, True),
            ("\nReason: x" + " x" * 100, None, True),
            ("\nReason: ask @alice", None, True),
            ("\nReason: <b>", None, True),
            ("\nReason: a\u202eb", None, True),
            ("\nReason: a | b", None, True),
            ("\nReason: `id`", None, True),
            ("\nReason:", None, True),
        ):
            with self.subTest(text):
                made = look(say((A, approve(ONE) + text)))[1]
                self.check(made)
                given = {"verified": False, "reason": expected, "omitted": omitted}
                self.assertEqual(entries(made, "COMMAND")[0]["supplied"], given)
                self.assertNotIn("private", Q.dump(made).decode() + Q.markdown(made))

    def test_no_name_of_the_policy_is_in_a_record(self):
        text = Q.dump(look(say((A, approve(ONE))))[1]).decode()
        for private in ("secret-name", '"/a"'):
            self.assertIn(private.strip('"'), BASE.decode())
            self.assertNotIn(private, text)

    def test_a_record_that_does_not_fit_is_refused(self):
        comments = say((A, approve(ONE)), (B, reject(TWO)))
        made = look(comments)[1]

        def broken(change):
            other = copy.deepcopy(made)
            change(other)
            return other

        for name, other in {
            "another repository": broken(lambda r: r.update(repository_id=1002)),
            "another pull request": broken(lambda r: r.update(pull_request=43)),
            "another version": broken(lambda r: r.update(schema_version=2)),
            "another kind": broken(lambda r: r.update(kind="policy-audit")),
            "a missing entry": broken(lambda r: r["entries"].pop(2)),
            "another report digest": broken(lambda r: r["entries"][1].update(report_sha256="0" * 64)),
            "another head": broken(lambda r: r["entries"][1].update(head_sha="c" * 40)),
            "the ID of another finding": broken(lambda r: r["entries"][1]["findings"][0].update(id=TWO)),
            "another author": broken(lambda r: r["entries"][2].update(actor_id=B)),
            "another time": broken(lambda r: r["entries"][2].update(created_at=LATER)),
            "an unknown validity": broken(lambda r: r["entries"][4].update(validity="APPROVED")),
            "a validity of no command": broken(lambda r: r["entries"][4].update(comment_id=999)),
            "a command without validity": broken(lambda r: r["entries"].pop()),
            "no start": broken(lambda r: r["entries"][0].update(type="FINDINGS")),
            "an unknown start": broken(lambda r: r["entries"][0].update(history="LOST")),
            "no entries": broken(lambda r: r.pop("entries")),
        }.items():
            with self.subTest(name), self.assertRaises((ValueError, KeyError, TypeError)):
                look(comments, other, 8)
        for run in (0, True, "7"):
            with self.subTest(run=run), self.assertRaises(ValueError):
                look(comments, run=run)

    def test_a_record_has_a_limit(self):
        size = len(Q.dump(look(say((A, approve(ONE))))[1]))
        with mock.patch.object(Q, "MAX_RECORD", size - 1), self.assertRaises(ValueError):
            look(say((A, approve(ONE))))

    def test_any_history_ends_in_the_state_of_the_decisions(self):
        pick, weaker = random.Random(173), 0
        for _ in range(150):
            comments, saved, place, blocked, seen = [], None, {}, {}, set()
            for run in range(1, 6):
                place = pick.choice((place, place, MOVED, {}))
                names = [ids(**place)[0], ids(**place)[0], ONE]
                for _ in range(pick.randrange(4)):
                    body = pick.choice((approve, reject, revoke))(pick.choice(names))
                    (new,) = say((pick.choice((A, B, D)), body))
                    comments = [*comments, new | {"id": max(seen | {row["id"] for row in comments} | {200}) + 1}]
                if comments and pick.random() < 0.3:
                    comments = edit(comments, pick.randrange(len(comments)), pick.choice((None, "text", approve(ONE))))
                if comments and pick.random() < 0.4:
                    gone = pick.randrange(len(comments))
                    comments = [*comments[:gone], *comments[gone + 1 :]]
                with self.subTest(run=run, comments=comments):
                    result, made = look(comments, saved, run, **place)
                    self.check(made, saved)
                    # Only an approval can count less than by the comments alone.
                    alone = F.decide(**FACTS | place, comments=comments)
                    for finding, other in zip(result["findings"], alone["findings"], strict=True):
                        self.assertEqual(finding["rejected_by"], other["rejected_by"])
                        self.assertLessEqual(set(finding["approved_by"]), set(other["approved_by"]))
                        weaker += finding != other
                        if finding["id"] in blocked and finding["state"] == "APPROVED":
                            # Who rejected it took that back in a new comment, or somebody approved it in one.
                            new = [
                                row for row in comments if row["id"] not in seen and row["body"].endswith(finding["id"])
                            ]
                            took_back = {row["author_id"] for row in new} >= set(blocked[finding["id"]])
                            self.assertTrue(took_back or any(row["body"].startswith("/policy approve") for row in new))
                        blocked[finding["id"]] = finding["rejected_by"]
                    blocked = {key: users for key, users in blocked.items() if users}
                    seen |= {row["id"] for row in comments}
                    # Who approved and who rejected can be read from the entries alone.
                    said = {entry["comment_id"]: entry for entry in entries(made, "COMMAND")}
                    last = {entry["comment_id"]: entry["validity"] for entry in entries(made, "VALIDITY")}
                    for finding in result["findings"]:
                        for name, action in (("approved_by", "approve"), ("rejected_by", "reject")):
                            users = [
                                entry["actor_id"]
                                for key, entry in said.items()
                                if last[key] == "COUNTS"
                                and (entry["action"], entry["finding_id"]) == (action, finding["id"])
                            ]
                            self.assertEqual(sorted(users), finding[name])
                    saved = made
        self.assertGreater(weaker, 10)


class SavedRecord(unittest.TestCase):
    def show(self, raw):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as work:
            file = Path(work, "record.json")
            file.write_bytes(raw)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = Q.main([str(file)])
        return code, out.getvalue(), err.getvalue()

    def test_the_example_is_what_the_tool_writes(self):
        self.assertEqual(json.loads(EXAMPLE.read_text(encoding="utf-8")), example())
        code, out, _ = self.show(EXAMPLE.read_bytes())
        self.assertEqual(code, 0)
        guide = (ROOT / "docs/policy-review.md").read_text(encoding="utf-8")
        for line in out.splitlines():
            if line.startswith("| 2026"):
                self.assertIn(line, guide)
        self.assertEqual(
            worth(example()),
            {101: ["COUNTS", "INVALIDATED"], 102: ["COUNTS", "ENDED"], 103: ["COUNTS", "INVALIDATED"]}
            | {104: ["COUNTS", "NEEDS_RENEWAL"], 105: ["COUNTS", "DELETED"]},
        )

    def test_a_file_that_is_no_record(self):
        record = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        record["entries"][1]["entry"] = 1
        for raw in (b"", b"[]", b"{}", b"private", b" " * (Q.MAX_RECORD + 1), json.dumps(record).encode()):
            with self.subTest(raw[:20]):
                code, out, err = self.show(raw)
                self.assertEqual((code, out), (2, ""))
                self.assertRegex(err, r"\ANo valid record: .+\n\Z")
                self.assertNotIn("private", err)

    def test_the_digests_are_those_of_the_report_and_the_base_policy(self):
        """So a record can be laid beside the one of `audit`, which names the same files."""
        found = example()["entries"][1]
        made = report(BASE, policy(**{"max-error-pct": 5}))
        self.assertEqual(found["report_sha256"], F.hashlib.sha256(made).hexdigest())
        self.assertEqual(found["base_policy_sha256"], F.hashlib.sha256(BASE).hexdigest())

    def test_every_field_is_required_and_no_other_is_allowed(self):
        def objects(node, path="$"):
            if isinstance(node, dict):
                if "properties" in node:
                    yield path, node
                for name, child in node.items():
                    yield from objects(child, f"{path}.{name}")
            elif isinstance(node, list):
                for child in node:
                    yield from objects(child, path)

        Draft202012Validator.check_schema(SCHEMA)
        for path, node in objects(SCHEMA):
            with self.subTest(path):
                self.assertEqual(set(node["required"]), set(node["properties"]))
                self.assertIs(node["additionalProperties"], False)


if __name__ == "__main__":
    unittest.main()
