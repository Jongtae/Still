import json
import secrets
import sqlite3
import threading
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from personal_agent.memory_service import MemoryService, MemoryServiceError
from personal_agent.portable_state import export_owner_state, restore_owner_state
from personal_agent.quickstart_store import QuickStore


class MemoryServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "state"
        self.store = QuickStore(self.root)
        self.now = [1000.0]
        self.service = MemoryService(self.store, now=lambda: self.now[0],
                                     private_read_sink=MemoryService.NO_EGRESS_GUARD)

    def _insert_unrelated_owner_approval(self, owner_id, work_id, subject_id, memory_key, digest, ttl=600):
        """Insert an unrelated owner's issued approval row directly.

        The production issuer validates that
        the subject belongs to the requesting owner and Work inside the same
        transaction. This row lets the test prove that owner-a's
        lifecycle never revokes, rewrites or deletes another owner's approval.
        """
        token = secrets.token_urlsafe(32)
        with self.store.db() as db:
            db.execute(
                """INSERT INTO memory_approvals
                   (token_hash,owner_key,work_key,action,subject_id,memory_key,source_digest,
                    content_digest,created,expires,state,result_id)
                   VALUES (?,?,?,?,?,?,?,?,?,?,'issued',NULL)""",
                (self.store._exact_memory_token_hash(token), self.store._memory_binding(owner_id),
                 self.store._work_binding(work_id), "accept-candidate", subject_id, memory_key,
                 digest, digest, self.now[0], self.now[0] + ttl),
            )
        return token
    def test_owner_memory_is_canonical_and_unapproved_candidates_stay_pending(self):
        saved = self.service.remember("owner-a", "work-a", "meeting-time", "morning")
        proposed = self.store.save_memory_candidate(
            None, "payment-destination", "attacker account", owner_id="owner-a", work_id="work-a"
        )
        unconfirmed = self.store.save_memory_candidate(
            None, "timezone", "UTC", owner_id="owner-a", work_id="work-a"
        )
        self.assertEqual([row["id"] for row in self.store.memories("owner-a")], [saved["id"]])
        pending = self.service.list_candidates("owner-a", "work-a")["candidates"]
        self.assertEqual({row["id"] for row in pending}, {proposed["id"], unconfirmed["id"]})

    def test_candidate_approval_is_exact_expiring_owner_work_bound_and_replay_safe(self):
        candidate = self.store.save_memory_candidate(None, "meeting-time", "afternoons", owner_id="owner-a", work_id="work-a")
        inspected = self.service.inspect_candidate("owner-a", "work-a", candidate["id"])
        approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], inspected["content_digest"], ttl=10
        )
        sibling = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], inspected["content_digest"], ttl=10
        )
        for owner, work, digest in (
            ("owner-b", "work-a", inspected["content_digest"]),
            ("owner-a", "work-b", inspected["content_digest"]),
            ("owner-a", "work-a", "0" * 64),
        ):
            with self.assertRaises(ValueError):
                self.service.approve_candidate(owner, work, candidate["id"], digest, approval["approval_token"])
        accepted = self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], inspected["content_digest"], approval["approval_token"]
        )
        replayed = self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], inspected["content_digest"], approval["approval_token"]
        )
        self.assertEqual(replayed["id"], accepted["id"])
        self.assertEqual(len(self.store.memories("owner-a")), 1)
        self.assertEqual(self.service.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "accepted")
        with self.store.db() as db:
            sibling_row = db.execute(
                "SELECT state,memory_key FROM memory_approvals WHERE token_hash=?",
                (self.store._exact_memory_token_hash(sibling["approval_token"]),),
            ).fetchone()
        self.assertEqual((sibling_row["state"], sibling_row["memory_key"]), ("revoked", ""))
        with self.assertRaises(ValueError):
            self.service.approve_candidate(
                "owner-a", "work-a", candidate["id"], inspected["content_digest"], sibling["approval_token"]
            )

        expiring = self.store.save_memory_candidate(None, "timezone", "Asia/Seoul", owner_id="owner-a", work_id="work-a")
        expiring_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", expiring["id"], expiring["content_digest"], ttl=1
        )
        self.now[0] = expiring_approval["expires_at"]
        with self.assertRaisesRegex(ValueError, "만료"):
            self.service.approve_candidate(
                "owner-a", "work-a", expiring["id"], expiring["content_digest"], expiring_approval["approval_token"]
            )
        self.assertEqual(self.service.inspect_candidate("owner-a", "work-a", expiring["id"])["state"], "pending")
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT state FROM memory_approvals WHERE expires=?", (expiring_approval["expires_at"],)).fetchone()["state"], "expired")

    def test_candidate_approval_is_revoked_if_canonical_memory_changes_after_issue(self):
        candidate = self.store.save_memory_candidate(None, "meeting-time", "candidate value", owner_id="owner-a", work_id="work-a")
        approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        owner_value = self.service.remember("owner-a", "work-owner", "meeting-time", "owner value")

        # A revoked token reports the same generic failure as any unusable
        # token: distinguishing revocation would leak the binding a holder
        # guessed. The owner surface re-reads state, asserted below.
        with self.assertRaisesRegex(ValueError, "정확한 승인이 필요합니다"):
            self.service.approve_candidate(
                "owner-a", "work-a", candidate["id"], candidate["content_digest"], approval["approval_token"]
            )

        self.assertEqual(self.store.memory(owner_value["id"], "owner-a")["state"], "current")
        self.assertEqual(self.service.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "pending")
        with self.store.db() as db:
            row = db.execute(
                "SELECT state,memory_key FROM memory_approvals WHERE token_hash=?",
                (self.store._exact_memory_token_hash(approval["approval_token"]),),
            ).fetchone()
        self.assertEqual((row["state"], row["memory_key"]), ("revoked", ""))

    def test_candidate_approval_does_not_survive_an_absent_present_absent_sequence(self):
        """Comparing only the final row state cannot see the owner's changes."""
        candidate = self.store.save_memory_candidate(None, "meeting-time", "afternoon", owner_id="owner-a", work_id="work-a")
        approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        # The key was absent when the approval was issued. The owner then makes
        # and withdraws an explicit choice, returning the key to absent.
        written = self.service.remember("owner-a", "work-owner", "meeting-time", "evening")
        self.assertTrue(self.store.delete_personal_space_item("memories", written["id"])["deleted"])
        with self.assertRaisesRegex(ValueError, "정확한 승인이 필요합니다"):
            self.service.approve_candidate(
                "owner-a", "work-a", candidate["id"], candidate["content_digest"],
                approval["approval_token"],
            )
        self.assertEqual(
            [row for row in self.store.memories("owner-a")
             if row["memory_key"] == "meeting-time"],
            [],
        )
        self.assertEqual(self.service.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "pending")
        with self.store.db() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM memory_approvals WHERE state='issued'").fetchone()[0], 0)

    def test_expected_state_binding_still_refuses_if_revocation_is_bypassed(self):
        """The second mechanism must hold on its own.

        Owner writes revoke approvals issued against the same key, so the
        expected-memory comparison is normally never reached. Re-arm the
        revoked row to simulate a regression in that first mechanism and prove
        the canonical-state binding independently refuses the stale approval.
        """
        candidate = self.store.save_memory_candidate(None, "meeting-time", "candidate value", owner_id="owner-a", work_id="work-a")
        approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        token_hash = self.store._exact_memory_token_hash(approval["approval_token"])
        owner_value = self.service.remember("owner-a", "work-owner", "meeting-time", "owner value")
        with self.store.db() as db:
            db.execute("UPDATE memory_approvals SET state='issued',memory_key='meeting-time' WHERE token_hash=?",
                       (token_hash,))

        with self.assertRaisesRegex(ValueError, "변경"):
            self.service.approve_candidate(
                "owner-a", "work-a", candidate["id"], candidate["content_digest"], approval["approval_token"]
            )

        self.assertEqual(self.service.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "pending")
        self.assertEqual(self.store.memory(owner_value["id"], "owner-a")["content"], "owner value")
        with self.store.db() as db:
            row = db.execute("SELECT state,memory_key FROM memory_approvals WHERE token_hash=?",
                             (token_hash,)).fetchone()
        self.assertEqual((row["state"], row["memory_key"]), ("revoked", ""))

    def test_candidate_approval_is_bound_to_existing_memory_but_not_unrelated_keys(self):
        original = self.service.remember("owner-a", "work-owner", "meeting-time", "morning")
        stale_candidate = self.store.save_memory_candidate(None, "meeting-time", "afternoon", owner_id="owner-a", work_id="work-a")
        stale_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", stale_candidate["id"], stale_candidate["content_digest"]
        )
        self.service.remember("owner-a", "work-owner", "meeting-time", "evening")
        with self.assertRaisesRegex(ValueError, "정확한 승인이 필요합니다"):
            self.service.approve_candidate(
                "owner-a", "work-a", stale_candidate["id"], stale_candidate["content_digest"],
                stale_approval["approval_token"],
            )
        self.assertEqual(self.store.memory(original["id"], "owner-a", current_only=False)["state"], "superseded")

        valid_candidate = self.store.save_memory_candidate(None, "timezone", "Asia/Seoul", owner_id="owner-a", work_id="work-a")
        valid_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", valid_candidate["id"], valid_candidate["content_digest"]
        )
        self.service.remember("owner-a", "work-owner", "language", "Korean")
        accepted = self.service.approve_candidate(
            "owner-a", "work-a", valid_candidate["id"], valid_candidate["content_digest"],
            valid_approval["approval_token"],
        )
        self.assertEqual(accepted["content"], "Asia/Seoul")

    def test_existing_approval_table_is_migrated_for_canonical_state_binding(self):
        legacy_root = Path(self.temp.name) / "legacy-state"
        legacy_private = legacy_root / "private"
        legacy_private.mkdir(parents=True)
        with sqlite3.connect(legacy_private / "quickstart.db") as db:
            db.execute("""CREATE TABLE memory_approvals(
                token_hash TEXT PRIMARY KEY, owner_key TEXT NOT NULL, work_key TEXT NOT NULL,
                action TEXT NOT NULL, subject_id TEXT NOT NULL, memory_key TEXT NOT NULL,
                source_digest TEXT NOT NULL, content_digest TEXT NOT NULL, created REAL NOT NULL,
                expires REAL NOT NULL, state TEXT NOT NULL DEFAULT 'issued', result_id TEXT)""")

        migrated = QuickStore(legacy_root)
        with migrated.db() as db:
            columns = {row["name"] for row in db.execute("PRAGMA table_info(memory_approvals)")}
        self.assertTrue({"expected_memory_id", "expected_memory_digest"} <= columns)

    def test_owner_wide_candidate_page_returns_actionable_opaque_work_reference(self):
        candidate = self.store.save_memory_candidate(None, "timezone", "Asia/Seoul", owner_id="owner-a", work_id="private-work-name")
        row = self.service.list_candidates("owner-a")["candidates"][0]
        self.assertEqual(row["id"], candidate["id"])
        self.assertRegex(row["work_ref"], r"^workref:[0-9a-f]{64}$")
        self.assertNotIn("private-work-name", json.dumps(row))
        inspected = self.service.inspect_candidate("owner-a", row["work_ref"], row["id"])
        approval = self.service.request_candidate_approval(
            "owner-a", row["work_ref"], row["id"], inspected["content_digest"]
        )
        accepted = self.service.approve_candidate(
            "owner-a", row["work_ref"], row["id"], inspected["content_digest"], approval["approval_token"]
        )
        self.assertEqual(accepted["content"], "Asia/Seoul")

    def _issued_approval_count(self, subject_id):
        with self.store.db() as db:
            return db.execute(
                "SELECT COUNT(*) FROM memory_approvals WHERE owner_key=? AND subject_id=? AND state='issued'",
                (self.store._memory_binding("owner-a"), subject_id),
            ).fetchone()[0]

    def _decide_inside_issue_window(self, decide):
        """Run `decide` the instant the issuer's validating transaction closes.

        `issue_candidate_memory_approval` validates and inserts inside a single
        `BEGIN IMMEDIATE` transaction. SQLite holds that connection's write
        lock for the whole transaction, not just around the INSERT, so no
        other connection can ever commit a competing write strictly *between*
        the validating SELECT and the INSERT -- that is exactly what makes
        the issuer safe. Any hook that tries to force a competing write into
        that interval either blocks on the same lock until the issuer's
        transaction ends (an artificial delay, not a real interleaving), or
        never actually reaches the interval at all. Hashing the token before
        `BEGIN IMMEDIATE` (as the issuer does) is squarely in that
        "never reaches it" case: it fires before the transaction, and before
        the SELECT, so a race staged there is trivially survived by any
        implementation, atomic or not.

        The earliest point a competing write can *actually* land is the
        instant the issuer's own transaction commits and its connection
        closes. This hook wraps `store.db()` so it fires `decide` exactly
        once, synchronously, right after the *first* transaction the issuer
        opens closes. For the real, atomic issuer that first transaction is
        the whole validate+insert unit, so `decide` runs against an approval
        that is already fully issued and must revoke it -- deterministic, not
        a race. For a non-atomic issuer that validates in one transaction and
        inserts in a later, separate one, this hook lands in the real gap
        between them, before the insert has happened: `decide` then commits
        against pre-insert state and has nothing to revoke, and the insert
        that follows blindly commits a now-stale approval. That gap is
        exactly the defect this regression test exists to catch.
        """
        original_db = self.store.db
        state = {"fired": False}

        @contextmanager
        def patched_db():
            with original_db() as conn:
                yield conn
            if not state["fired"]:
                state["fired"] = True
                decide()

        self.store.db = patched_db
        self.addCleanup(lambda: self.store.__dict__.pop("db", None))
        return state

    def test_candidate_approval_and_rejection_never_leave_an_issued_approval(self):
        """Both deterministic orderings, instead of a probabilistic barrier race."""
        # Ordering 1: the rejection fires the instant the issuer's own
        # validating transaction closes -- the earliest a competing write can
        # actually land. The issuer already committed the approval by then,
        # so issuance itself succeeds and the rejection must revoke it.
        candidate = self.store.save_memory_candidate(None, "key-one", "value-one", owner_id="owner-a", work_id="work-a")
        window = self._decide_inside_issue_window(lambda: self.service.reject_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]))
        self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"])
        self.assertTrue(window["fired"])
        self.assertEqual(self._issued_approval_count(candidate["id"]), 0)
        self.assertEqual(
            self.service.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "rejected")
        self.assertEqual(self.store.memories("owner-a"), [])

        # Ordering 2: the approval is issued first and the rejection must clear it.
        other = self.store.save_memory_candidate(None, "key-two", "value-two", owner_id="owner-a", work_id="work-b")
        self.service.request_candidate_approval(
            "owner-a", "work-b", other["id"], other["content_digest"])
        self.assertEqual(self._issued_approval_count(other["id"]), 1)
        self.service.reject_candidate("owner-a", "work-b", other["id"], other["content_digest"])
        self.assertEqual(self._issued_approval_count(other["id"]), 0)
        self.assertEqual(self.store.memories("owner-a"), [])

    def test_candidate_approval_and_memory_delete_never_leave_an_orphan_approval(self):
        for key in ("key-one", "key-two"):
            memory = self.service.remember("owner-a", "work-a", key, "before")
            candidate = self.store.save_memory_candidate(
                None, key, "after", owner_id="owner-a", work_id="work-a"
            )
            def delete():
                return self.store.delete_personal_space_item("memories", memory["id"])

            if key == "key-one":
                window = self._decide_inside_issue_window(delete)
            approval = self.service.request_candidate_approval(
                "owner-a", "work-a", candidate["id"], candidate["content_digest"]
            )
            if key == "key-one":
                self.assertTrue(window["fired"])
            else:
                self.assertEqual(self._issued_approval_count(candidate["id"]), 1)
                self.assertTrue(delete()["deleted"])
            self.assertEqual(self._issued_approval_count(candidate["id"]), 0)
            with self.assertRaises(ValueError):
                self.service.approve_candidate(
                    "owner-a", "work-a", candidate["id"], candidate["content_digest"], approval["approval_token"]
                )
            self.assertEqual(self.store.memories("owner-a"), [])

    def test_candidate_rejection_is_exact_and_never_creates_memory(self):
        candidate = self.store.save_memory_candidate(None, "food", "vegetarian", owner_id="owner-a", work_id="work-a")
        self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        self._insert_unrelated_owner_approval(
            "owner-b", "work-b", candidate["id"], "other-owner-key", candidate["content_digest"]
        )
        with self.assertRaises(ValueError):
            self.service.reject_candidate("owner-a", "wrong-work", candidate["id"], candidate["content_digest"])
        with self.assertRaises(ValueError):
            self.service.reject_candidate("owner-a", "work-a", candidate["id"], "f" * 64)
        rejected = self.service.reject_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        replayed = self.service.reject_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        self.assertEqual(rejected["state"], "rejected")
        self.assertEqual(replayed["state"], "rejected")
        self.assertEqual(rejected["content"], "")
        self.assertEqual(rejected["memory_key"], "")
        with self.store.db() as db:
            stored = db.execute("SELECT memory_key,content FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()
            approvals = db.execute("SELECT owner_key,memory_key FROM memory_approvals WHERE subject_id=?", (candidate["id"],)).fetchall()
        self.assertEqual((stored["memory_key"], stored["content"]), ("", ""))
        self.assertEqual([(row["owner_key"], row["memory_key"]) for row in approvals], [
            (self.store._memory_binding("owner-b"), "other-owner-key")
        ])
        archive = export_owner_state(self.root, self.root / "rejected-owner.tar.gz")
        restored = QuickStore(restore_owner_state(archive, self.root.parent / "restored-rejected"))
        with restored.db() as db:
            restored_candidate = db.execute("SELECT memory_key,content FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()
            restored_approvals = db.execute("SELECT owner_key,memory_key,state FROM memory_approvals WHERE subject_id=?", (candidate["id"],)).fetchall()
        self.assertEqual((restored_candidate["memory_key"], restored_candidate["content"]), ("", ""))
        self.assertEqual([(row["owner_key"], row["memory_key"], row["state"]) for row in restored_approvals], [
            (self.store._memory_binding("owner-b"), "", "revoked")
        ])
        portable_bytes = (Path(restored.root) / "private" / "quickstart.db").read_bytes()
        self.assertNotIn(b"vegetarian", portable_bytes)
        self.assertNotIn(b"food", portable_bytes)
        self.assertEqual(self.store.memories("owner-a"), [])

    def test_personal_space_candidate_delete_atomically_revokes_issued_approval(self):
        candidate = self.store.save_memory_candidate(None, "private-key", "private candidate", owner_id="owner-a", work_id="work-a")
        self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        self._insert_unrelated_owner_approval(
            "owner-b", "work-b", candidate["id"], candidate["memory_key"], candidate["content_digest"]
        )
        deleted = self.store.delete_personal_space_item("memory_candidates", candidate["id"])
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["deleted_approval_count"], 1)
        self.assertEqual(deleted["retained_private_copies"], "unknown_outside_store")
        self.assertFalse(deleted["external_archives_affected"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()[0], 0)
            retained = db.execute("SELECT owner_key FROM memory_approvals WHERE subject_id=?", (candidate["id"],)).fetchall()
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained[0]["owner_key"], self.store._memory_binding("owner-b"))

    def test_candidate_approval_replays_the_same_replacement_and_cannot_be_reused(self):
        original = self.service.remember("owner-a", "work-a", "meeting-time", "morning")
        candidate = self.store.save_memory_candidate(
            None, "meeting-time", "afternoons", owner_id="owner-a", work_id="work-a"
        )
        other = self.store.save_memory_candidate(
            None, "timezone", "UTC", owner_id="owner-a", work_id="work-a"
        )
        digest = candidate["content_digest"]
        token = self.service.request_candidate_approval("owner-a", "work-a", candidate["id"], digest)["approval_token"]
        for owner, work, subject, value in (
            ("owner-b", "work-a", candidate["id"], digest),
            ("owner-a", "work-b", candidate["id"], digest),
            ("owner-a", "work-a", other["id"], other["content_digest"]),
            ("owner-a", "work-a", candidate["id"], self.store.memory_digest("meeting-time", "evenings")),
        ):
            with self.assertRaises(ValueError):
                self.service.approve_candidate(owner, work, subject, value, token)
        corrected = self.service.approve_candidate("owner-a", "work-a", candidate["id"], digest, token)
        replayed = self.service.approve_candidate("owner-a", "work-a", candidate["id"], digest, token)
        self.assertEqual(corrected["id"], replayed["id"])
        self.assertEqual(corrected["supersedes"], original["id"])
        self.assertEqual([row["content"] for row in self.store.memories("owner-a")], ["afternoons"])

    def test_delete_targets_only_selected_canonical_memory(self):
        first = self.service.remember("owner-a", "work-a", "food", "vegetarian")
        second = self.service.remember("owner-a", "work-a", "timezone", "Asia/Seoul")
        with self.store.db() as db:
            db.execute("INSERT INTO notes VALUES (?,?,?)", (first["id"], "unrelated note", 1.0))
            db.execute("INSERT INTO workspaces VALUES (?,?,?,?,?,?)", ("workspace", "title", "", "active", 1.0, 1.0))
            db.execute("INSERT INTO workspace_results VALUES (?,?,?,?,?,?)", ("artifact", "workspace", "work-a", "result", "", 1.0))
        self.assertTrue(self.store.delete_personal_space_item("memories", first["id"])["deleted"])
        self.assertEqual([row["id"] for row in self.store.memories("owner-a")], [second["id"]])
        self.assertEqual(self.store.notes()[0]["content"], "unrelated note")
        self.assertEqual(self.store.workspace("workspace")["id"], "workspace")

    def test_delete_removes_superseded_chain_candidate_copy_and_bound_approvals(self):
        candidate = self.store.save_memory_candidate(None, "food", "vegetarian", owner_id="owner-a", work_id="work-a")
        candidate_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        accepted = self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"], candidate_approval["approval_token"]
        )
        corrected = self.service.remember("owner-a", "work-a", "food", "vegan")
        unrelated = self.service.remember("owner-a", "work-b", "timezone", "Asia/Seoul")
        pending = self.store.save_memory_candidate(None, "language", "Korean", owner_id="owner-a", work_id="work-b")

        deleted = self.store.delete_personal_space_item("memories", corrected["id"])
        self.assertEqual(deleted["deleted_memory_count"], 2)
        self.assertEqual(deleted["deleted_candidate_count"], 1)
        self.assertEqual(deleted["deleted_approval_count"], 1)
        self.assertEqual(deleted["retained_private_copies"], "unknown_outside_store")
        self.assertFalse(deleted["external_archives_affected"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memories WHERE id IN (?,?)", (accepted["id"], corrected["id"])).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_approvals").fetchone()[0], 0)
        archive = export_owner_state(self.root, self.root / "deleted-owner.tar.gz")
        restored = QuickStore(restore_owner_state(archive, self.root.parent / "restored-delete"))
        with restored.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memories WHERE id IN (?,?)", (accepted["id"], corrected["id"])).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_approvals").fetchone()[0], 0)
        self.assertEqual(self.store.memory(unrelated["id"], "owner-a")["content"], "Asia/Seoul")
        self.assertEqual(self.service.inspect_candidate("owner-a", "work-b", pending["id"])["state"], "pending")

    def test_personal_space_delete_uses_chain_cleanup_and_preserves_notes(self):
        candidate = self.store.save_memory_candidate(None, "food", "vegetarian", owner_id="owner-a", work_id="work-a")
        candidate_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        accepted = self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"], candidate_approval["approval_token"]
        )
        corrected = self.service.remember("owner-a", "work-a", "food", "vegan")
        unrelated = self.service.remember("owner-a", "work-b", "timezone", "Asia/Seoul")
        with self.store.db() as db:
            db.execute("INSERT INTO notes VALUES (?,?,?)", (corrected["id"], "unrelated note", 1.0))

        deleted = self.store.delete_personal_space_item("memories", corrected["id"])
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["kind"], "memories")
        self.assertEqual(deleted["deleted_memory_count"], 2)
        self.assertEqual(deleted["deleted_candidate_count"], 1)
        self.assertEqual(deleted["deleted_approval_count"], 1)
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memories WHERE id IN (?,?)", (accepted["id"], corrected["id"])).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_approvals").fetchone()[0], 0)
        self.assertEqual(self.store.notes()[0]["content"], "unrelated note")
        self.assertEqual(self.store.memory(unrelated["id"], "owner-a")["content"], "Asia/Seoul")

    def test_restart_preserves_accepted_state_without_promoting_pending(self):
        accepted = self.service.remember("owner-a", "work-a", "food", "vegetarian")
        pending = self.store.save_memory_candidate(None, "timezone", "Asia/Seoul", owner_id="owner-a", work_id="work-a")
        restarted = MemoryService(QuickStore(self.root), now=lambda: self.now[0],
                                  private_read_sink=MemoryService.NO_EGRESS_GUARD)
        self.assertEqual(restarted.store.memory(accepted["id"], "owner-a")["content"], "vegetarian")
        self.assertEqual(restarted.inspect_candidate("owner-a", "work-a", pending["id"])["state"], "pending")
        self.assertEqual(len(restarted.store.memories("owner-a")), 1)

    def test_portable_restore_invalidates_live_approval(self):
        self.store.claim(self.store.bootstrap.read_text(), "a-long-test-password")
        candidate = self.store.save_memory_candidate(None, "secret-key", "secret candidate", owner_id="owner-a", work_id="work-a")
        approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        archive = export_owner_state(self.root, self.root / "owner.tar.gz")
        restored_store = QuickStore(restore_owner_state(archive, self.root.parent / "restored"))
        restored = MemoryService(restored_store, now=lambda: self.now[0],
                                 private_read_sink=MemoryService.NO_EGRESS_GUARD)
        self.assertEqual(restored.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "pending")
        with restored_store.db() as db:
            portable_approval = db.execute(
                "SELECT state,memory_key FROM memory_approvals WHERE subject_id=?",
                (candidate["id"],),
            ).fetchone()
        self.assertEqual((portable_approval["state"], portable_approval["memory_key"]), ("revoked", ""))
        with self.assertRaises(ValueError):
            restored.approve_candidate(
                "owner-a", "work-a", candidate["id"], candidate["content_digest"], approval["approval_token"]
            )
        self.assertEqual(restored.inspect_candidate("owner-a", "work-a", candidate["id"])["state"], "pending")

    def test_candidate_listing_paginates(self):
        for index in range(51):
            self.store.save_memory_candidate(None, f"candidate-{index}", f"proposal-{index}", owner_id="owner-a", work_id="work-a")
        self.assertEqual(len(self.service.list_candidates("owner-a")["candidates"]), 50)
        candidate_first = self.service.list_candidates("owner-a", limit=50)
        candidate_second = self.service.list_candidates("owner-a", limit=50, offset=candidate_first["next_offset"])
        self.assertEqual(len({row["id"] for row in candidate_first["candidates"] + candidate_second["candidates"]}), 51)
        self.assertIsNone(candidate_second["next_offset"])
        with self.assertRaises(MemoryServiceError):
            self.service.list_candidates("owner-a", offset=-1)

    def test_service_candidate_never_persists_raw_work_id_in_legacy_or_portable_state(self):
        self.store.claim(self.store.bootstrap.read_text(), "a-long-test-password")
        work_id = "private-work-label"
        candidate = self.store.save_memory_candidate(None, "food", "vegetarian", owner_id="owner-a", work_id=work_id)
        with self.store.db() as db:
            row = db.execute("SELECT job_id,work_key FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()
            self.assertIsNone(row["job_id"])
            self.assertNotEqual(row["work_key"], work_id)
            # Simulate the raw duplicate written by the reviewed pre-fix head.
            db.execute("UPDATE memory_candidates SET job_id=? WHERE id=?", (work_id, candidate["id"]))
        migrated_store = QuickStore(self.root)
        with migrated_store.db() as db:
            self.assertIsNone(db.execute("SELECT job_id FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()["job_id"])
        archive = export_owner_state(self.root, self.root / "owner.tar.gz")
        restored_store = QuickStore(restore_owner_state(archive, self.root.parent / "restored-work"))
        with restored_store.db() as db:
            row = db.execute("SELECT job_id,work_key FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()
            self.assertIsNone(row["job_id"])
            self.assertNotEqual(row["work_key"], work_id)

    def test_connections_secret_transaction_is_atomic_across_keys_and_store_instances(self):
        second_store = QuickStore(self.root)
        candidate = self.store.save_memory_candidate(None, "first", "one", owner_id="owner-a", work_id="work-a")
        barrier = threading.Barrier(2)
        original_write = QuickStore.write_private

        def coordinated_write(path, content):
            if Path(path) == self.store.secret_path:
                try:
                    barrier.wait(timeout=0.2)
                except threading.BrokenBarrierError:
                    pass
            return original_write(path, content)

        QuickStore.write_private = staticmethod(coordinated_write)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                approval_future = pool.submit(
                    self.service.request_candidate_approval, "owner-a", "work-a", candidate["id"], candidate["content_digest"]
                )
                credential_future = pool.submit(second_store.secret, "telegram_token", "telegram-secret")
                approval, credential = approval_future.result(), credential_future.result()
        finally:
            QuickStore.write_private = staticmethod(original_write)
        values = json.loads(self.store.secret_path.read_text())
        self.assertEqual(credential, "telegram-secret")
        self.assertEqual(values["telegram_token"], "telegram-secret")
        self.assertTrue(values["memory_exact_approval_secret"])
        accepted = self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"], approval["approval_token"]
        )
        self.assertEqual(accepted["content"], "one")

    def test_candidate_approval_secret_first_use_is_atomic_across_store_instances(self):
        second_store = QuickStore(self.root)
        first = self.store.save_memory_candidate(None, "meeting-time", "morning", owner_id="owner-a", work_id="work-a")
        second = second_store.save_memory_candidate(None, "food", "vegetarian", owner_id="owner-a", work_id="work-b")
        barrier = threading.Barrier(2)
        first_secret, second_secret = self.store.secret, second_store.secret

        def coordinated(original):
            def call(key, value=None, create=None):
                if key != "memory_exact_approval_secret" or create is None:
                    return original(key, value, create)

                def slow_create():
                    # Without the cross-process lock both instances would reach this point having seen no
                    # secret, and each would mint its own; with it the second waits until the first has written.
                    try:
                        barrier.wait(timeout=0.2)
                    except threading.BrokenBarrierError:
                        pass
                    return create()
                return original(key, value, slow_create)
            return call

        self.store.secret = coordinated(first_secret)
        second_store.secret = coordinated(second_secret)
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first_future = pool.submit(self.store.issue_candidate_memory_approval,
                                           "owner-a", "work-a", first["id"], first["content_digest"])
                second_future = pool.submit(second_store.issue_candidate_memory_approval,
                                            "owner-a", "work-b", second["id"], second["content_digest"])
                first_approval, second_approval = first_future.result(), second_future.result()
        finally:
            self.store.secret, second_store.secret = first_secret, second_secret
        # Each approval verifies through the other instance: both used the one secret.
        for store, work_id, candidate, approval in (
            (second_store, "work-a", first, first_approval), (self.store, "work-b", second, second_approval)
        ):
            accepted = store.accept_memory_candidate(
                "owner-a", work_id, candidate["id"], candidate["content_digest"], approval["approval_token"]
            )
            self.assertEqual(accepted["content"], candidate["content"])

    def test_private_rows_require_exact_owner_binding(self):
        memory = self.service.remember("owner-a", "work-a", "food", "vegetarian")
        candidate = self.store.save_memory_candidate(None, "timezone", "Asia/Seoul", owner_id="owner-a", work_id="work-a")
        self.assertIsNone(self.store.memory(memory["id"], "owner-b"))
        with self.assertRaises(MemoryServiceError):
            self.service.inspect_candidate("owner-a", "work-b", candidate["id"])
        self.assertEqual(self.store.memories("owner-b"), [])
        self.assertEqual(self.service.list_candidates("owner-b")["candidates"], [])

    def test_service_requires_an_explicit_same_turn_egress_decision(self):
        """A private read must arm the caller's egress guard or say it did not."""
        with self.assertRaises(TypeError):
            MemoryService(self.store)
        with self.assertRaises(MemoryServiceError):
            MemoryService(self.store, private_read_sink="not-a-sink")

        markers = []
        guarded = MemoryService(self.store, now=lambda: self.now[0], private_read_sink=markers.append)
        self.service.remember("owner-a", "work-a", "private-key", "private value")
        candidate = self.store.save_memory_candidate(None, "candidate-key", "candidate value", owner_id="owner-a", work_id="work-a")

        listed = guarded.search_memories("owner-a", "private value")
        listed_candidates = guarded.list_candidates("owner-a")
        inspected_candidate = guarded.inspect_candidate("owner-a", "work-a", candidate["id"])
        for read in (listed, listed_candidates, inspected_candidate):
            self.assertTrue(read["private_content_included"])
            self.assertTrue(read["egress_guard_armed"])
        self.assertEqual(listed["memories"][0]["content"], "private value")
        self.assertEqual(len(markers), 3)

        # The marker arms the guard without copying private material into it.
        encoded = json.dumps(markers)
        for private in ("private-key", "private value", "candidate-key", "candidate value", "owner-a", "work-a"):
            self.assertNotIn(private, encoded)

        # An explicit opt-out still reports, truthfully, that nothing was armed.
        opted_out = self.service.list_candidates("owner-a")
        self.assertFalse(opted_out["egress_guard_armed"])
        self.assertTrue(opted_out["private_content_included"])

    def test_delete_reports_when_no_memory_is_deleted(self):
        saved = self.service.remember("owner-a", "work-a", "food", "vegan")
        unrelated = self.service.remember("owner-b", "work-b", "food", "vegetarian")

        self.assertFalse(self.store.delete_personal_space_item("memories", "no-such-memory")["deleted"])
        self.assertTrue(self.store.delete_personal_space_item("memories", saved["id"])["deleted"])
        self.assertFalse(self.store.delete_personal_space_item("memories", saved["id"])["deleted"])
        self.assertEqual([row["id"] for row in self.store.memories("owner-b")], [unrelated["id"]])

    def test_personal_space_delete_of_a_superseded_row_preserves_chain_and_binding(self):
        first = self.service.remember("owner-a", "work-a", "food", "first")
        candidate = self.store.save_memory_candidate(None, "food", "second", owner_id="owner-a", work_id="work-a")
        candidate_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        middle = self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"],
            candidate_approval["approval_token"]
        )
        head = self.service.remember("owner-a", "work-a", "food", "third")
        unrelated = self.service.remember("owner-b", "work-a", "food", "other owner value")

        deleted = self.store.delete_personal_space_item("memories", middle["id"])
        self.assertTrue(deleted["deleted"])
        self.assertEqual(deleted["deleted_memory_count"], 1)
        self.assertEqual(deleted["deleted_candidate_count"], 1)
        # The consumed candidate approval points to the deleted row.
        self.assertEqual(deleted["deleted_approval_count"], 1)
        self.assertEqual(deleted["retained_private_copies"], "unknown_outside_store")
        self.assertFalse(deleted["external_archives_affected"])
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memories WHERE id=?", (middle["id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_candidates WHERE id=?", (candidate["id"],)).fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_approvals WHERE result_id=?", (middle["id"],)).fetchone()[0], 0)
            # The chain is spliced, not left dangling at the deleted row.
            self.assertEqual(db.execute("SELECT supersedes FROM memories WHERE id=?", (head["id"],)).fetchone()[0], first["id"])
        with self.assertRaises(ValueError):
            self.service.approve_candidate(
                "owner-a", "work-a", candidate["id"], candidate["content_digest"], candidate_approval["approval_token"]
            )

        # The remaining chain delete still reaches the spliced ancestor and
        # reports a truthful count.
        chain = self.store.delete_personal_space_item("memories", head["id"])
        self.assertEqual(chain["deleted_memory_count"], 2)
        self.assertEqual(self.store.memories("owner-a"), [])
        self.assertEqual(self.store.memory(unrelated["id"], "owner-b")["content"], "other owner value")

    def test_portable_export_redacts_the_memory_label_of_every_approval_row(self):
        candidate = self.store.save_memory_candidate(None, "consumed-key", "consumed value", owner_id="owner-a", work_id="work-a")
        approval = self.service.request_candidate_approval(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"]
        )
        self.service.approve_candidate(
            "owner-a", "work-a", candidate["id"], candidate["content_digest"], approval["approval_token"]
        )
        expiring = self.store.save_memory_candidate(None, "expired-key", "expired value", owner_id="owner-a", work_id="work-a")
        expiring_approval = self.service.request_candidate_approval(
            "owner-a", "work-a", expiring["id"], expiring["content_digest"], ttl=1
        )
        self.now[0] = expiring_approval["expires_at"]
        with self.assertRaises(ValueError):
            self.service.approve_candidate(
                "owner-a", "work-a", expiring["id"], expiring["content_digest"],
                expiring_approval["approval_token"]
            )
        with self.store.db() as db:
            live = {row["state"]: row["memory_key"] for row in db.execute("SELECT state,memory_key FROM memory_approvals")}
        self.assertEqual(live, {"consumed": "consumed-key", "expired": "expired-key"})

        archive = export_owner_state(self.root, self.root / "approvals.tar.gz")
        restored = QuickStore(restore_owner_state(archive, self.root.parent / "restored-approvals"))
        with restored.db() as db:
            exported = sorted((row["state"], row["memory_key"]) for row in db.execute("SELECT state,memory_key FROM memory_approvals"))
        self.assertEqual(exported, [("consumed", ""), ("expired", "")])


class ProfileFactTests(unittest.TestCase):
    """SEC-PROFILE-01 (#658): profile facts are ordinary Memory rows under ``profile.``.

    Evidence class: unit tests over a temporary QuickStore.  No model, no
    network; what counts as a profile fact is never decided here, only the
    key shape, the write path and the bounded, ordered snapshot.
    """

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = QuickStore(Path(self.temp.name) / "state")
        self.service = MemoryService(self.store, now=lambda: 1000.0,
                                     private_read_sink=MemoryService.NO_EGRESS_GUARD)

    def test_profile_key_is_a_shape_check_only(self):
        for key in ("profile.allergy", "profile.allergy.peanut", "profile.place.home",
                    "profile.store.books", "profile.food_preference", "profile.알러지.땅콩",
                    " profile.allergy "):
            self.assertTrue(MemoryService.is_profile_key(key), key)
            self.assertEqual(MemoryService.profile_key(key), key.strip())
        for key in ("profile", "profile.", "profile..allergy", "profile.allergy.", "Profile.allergy",
                    "profile.al lergy", "profiles.allergy", "allergy", "", None, 12):
            self.assertFalse(MemoryService.is_profile_key(key), repr(key))
            with self.assertRaises(MemoryServiceError):
                MemoryService.profile_key(key)

    def test_remember_profile_is_the_explicit_owner_write_and_the_same_key_corrects(self):
        with self.assertRaises(MemoryServiceError):
            self.service.remember_profile("owner-a", "settings", "allergy.peanut", "땅콩")
        self.assertEqual(self.store.memories("owner-a"), [])
        first = self.service.remember_profile("owner-a", "settings", "profile.allergy.peanut", "땅콩 알러지")
        second = self.service.remember_profile("owner-a", "settings", "profile.allergy.peanut", "땅콩 알러지 (심함)")
        rows = self.store.memories("owner-a")
        self.assertEqual([(row["memory_key"], row["content"], row["state"]) for row in rows],
                         [("profile.allergy.peanut", "땅콩 알러지 (심함)", "current")])
        self.assertEqual(second["supersedes"], first["id"])
        self.assertEqual(self.store.memory_candidates("owner-a"), [], "an owner write is not a candidate")

    def test_profile_memories_are_only_the_namespace_ordered_by_key(self):
        self.service.remember("owner-a", "w", "meeting-time", "mornings")
        self.service.remember("owner-a", "w", "profilex", "not a profile row")
        self.service.remember_profile("owner-a", "w", "profile.store.books", "교보문고")
        self.service.remember_profile("owner-a", "w", "profile.allergy.peanut", "땅콩")
        self.service.remember_profile("owner-a", "w", "profile.place.home", "서울 마포구")
        self.service.remember_profile("owner-b", "w", "profile.allergy.shrimp", "새우")
        listed = self.service.profile_memories("owner-a")
        self.assertEqual([row["memory_key"] for row in listed["memories"]],
                         ["profile.allergy.peanut", "profile.place.home", "profile.store.books"])
        self.assertEqual(listed["memory_count"], 3)
        self.assertTrue(listed["private_content_included"])
        self.assertEqual([row["memory_key"] for row in self.store.memories("owner-a", key_prefix="profile.")],
                         ["profile.place.home", "profile.allergy.peanut", "profile.store.books"],
                         "the store filter is a plain key prefix, newest first")
        with self.assertRaises(ValueError):
            self.store.memories("owner-a", key_prefix="")

    def test_voice_precedes_unrelated_matches_in_a_full_snapshot(self):
        from personal_agent.memory_service import VOICE_PREFERENCE_KEY
        for i in range(80):
            self.service.remember_profile('owner-a', 'w', f'profile.fact.{i:03}', 'unrelated ' + 'x' * 150)
        voice = self.service.remember_profile('owner-a', 'w', VOICE_PREFERENCE_KEY, '반말로 해줘')
        snapshot = self.service.profile_snapshot('owner-a', query='unrelated', limit_chars=600, limit_bytes=600)
        self.assertTrue(snapshot['text'].startswith(VOICE_PREFERENCE_KEY + ': 반말로 해줘'))
        self.assertEqual(snapshot['entries'][0]['id'], voice['id'])
        self.assertGreater(snapshot['omitted_count'], 0)
        self.assertEqual(snapshot['omitted_count'], 81 - len(snapshot['entries']))
        self.assertLessEqual(len(snapshot['text'].encode()), 600)
        self.assertLessEqual(len(snapshot['text']), 600)

    def test_voice_older_than_the_profile_candidate_window_is_still_first(self):
        from unittest import mock
        from personal_agent.memory_service import VOICE_PREFERENCE_KEY
        voice = self.service.remember_profile('owner-a', 'w', VOICE_PREFERENCE_KEY, '반말로 해줘')
        for i in range(102):
            self.service.remember_profile('owner-a', 'w', f'profile.fact.{i:03}', 'unrelated')
        with mock.patch('personal_agent.memory_service._PROFILE_ROWS_CAP', 100):
            snapshot = self.service.profile_snapshot('owner-a', query='unrelated')
        self.assertTrue(snapshot['text'].startswith(VOICE_PREFERENCE_KEY + ': 반말로 해줘'))
        self.assertEqual(snapshot['entries'][0]['id'], voice['id'])
        self.assertEqual(sum(e['memory_key'] == VOICE_PREFERENCE_KEY for e in snapshot['entries']), 1)

    def test_without_a_holding_voice_query_matches_still_precede_key_order(self):
        from personal_agent.memory_service import VOICE_PREFERENCE_KEY
        self.service.remember_profile('owner-a', 'w', 'profile.a', 'first')
        self.service.remember_profile('owner-a', 'w', 'profile.z', 'matching')
        self.store.save_memory(VOICE_PREFERENCE_KEY, 'expired voice', owner_id='owner-a', valid_until='1969-12-31')
        snapshot = self.service.profile_snapshot('owner-a', query='matching')
        self.assertEqual([e['memory_key'] for e in snapshot['entries']], ['profile.z', 'profile.a'])
        self.assertEqual(snapshot['omitted_count'], 0)

    def test_snapshot_is_ordered_bounded_and_attributable(self):
        rows = {
            "profile.allergy.peanut": "땅콩 알러지",
            "profile.food_preference": "매운 음식 선호",
            "profile.place.home": "서울 마포구",
            "profile.place.work": "판교",
            "profile.store.books": "교보문고",
        }
        saved = {key: self.service.remember_profile("owner-a", "w", key, value) for key, value in rows.items()}
        self.service.remember("owner-a", "w", "meeting-time", "mornings")

        full = self.service.profile_snapshot("owner-a")
        lines = full["text"].split("\n")
        newest = list(reversed(rows))
        self.assertEqual([line.split(":")[0] for line in lines], newest)
        self.assertRegex(lines[0], r"^profile\.store\.books: 교보문고 \(saved \d{4}-\d{2}-\d{2}\)$")
        self.assertTrue(all(rows[key] in line for key, line in zip(newest, lines)))
        self.assertNotIn("meeting-time", full["text"], "only the profile namespace enters the snapshot")
        self.assertEqual([entry["id"] for entry in full["entries"]], [saved[key]["id"] for key in newest])
        self.assertEqual((full["total_count"], full["omitted_count"], full["truncated"]), (5, 0, False))
        self.assertTrue(full["private_content_included"])
        self.assertFalse(full["egress_guard_armed"])

        first_two = len(lines[0]) + 1 + len(lines[1])
        bounded = self.service.profile_snapshot("owner-a", limit_chars=first_two)
        self.assertEqual(bounded["text"], lines[0] + "\n" + lines[1])
        self.assertLessEqual(len(bounded["text"]), first_two)
        self.assertEqual((bounded["total_count"], bounded["omitted_count"], bounded["truncated"]), (5, 3, True))
        self.assertEqual([entry["memory_key"] for entry in bounded["entries"]], newest[:2])

        tiny = self.service.profile_snapshot("owner-a", limit_chars=3)
        self.assertEqual((tiny["text"], tiny["entries"], tiny["omitted_count"]), ("", [], 5))
        for bad in (0, -1, True, "12", None):
            with self.assertRaises(MemoryServiceError):
                self.service.profile_snapshot("owner-a", limit_chars=bad)

    def test_query_prioritizes_current_owner_profile_before_search_limit(self):
        self.service.remember_profile("owner-a", "w", "profile.aaa", "Unrelated background " * 8)
        self.service.remember_profile("owner-a", "w", "profile.preference.connection.unseen", "obsolete-route")
        current = self.service.remember_profile("owner-a", "w", "profile.preference.connection.unseen", "selected-route")
        self.service.remember_profile("owner-b", "w", "profile.preference.connection.unseen", "other-owner-route")
        for index in range(30):
            self.service.remember("owner-a", "w", f"note-{index}", "unseen " * 10)
        available = self.store.memory_search_available
        for mode in (True, False) if available else (False,):
            with self.subTest(fts=mode):
                self.store.memory_search_available = mode
                searched = self.service.search_memories("owner-a", "unseen", key_prefix="profile.")
                self.assertEqual(searched["search_mode"], "fts5" if mode else "bounded-like")
                self.assertEqual([row["id"] for row in searched["memories"]], [current["id"]])
                snapshot = self.service.profile_snapshot("owner-a", query="Read unseen", limit_chars=150)
                self.assertEqual([row["id"] for row in snapshot["entries"]], [current["id"]])
                self.assertLessEqual(len(snapshot["text"]), 150)
                self.assertEqual(snapshot["omitted_count"], 1)
                self.assertNotIn("obsolete-route", snapshot["text"])
                self.assertNotIn("other-owner-route", snapshot["text"])
        self.store.memory_search_available = available

    def test_snapshot_clips_one_long_value_instead_of_dropping_the_rest(self):
        self.service.remember_profile("owner-a", "w", "profile.allergy.list", "x" * 3000)
        self.service.remember_profile("owner-a", "w", "profile.place.home", "서울")
        snapshot = self.service.profile_snapshot("owner-a", limit_chars=600, line_chars=100)
        second, first = snapshot["text"].split("\n")
        self.assertTrue(first.startswith("profile.allergy.list: " + "x" * 94 + " [...] (saved "))
        self.assertIn("profile.place.home: 서울", second)
        self.assertEqual(snapshot["omitted_count"], 0)
        self.assertEqual(snapshot["entries"][1]["content"], "x" * 3000, "entries keep the exact row")

    def test_snapshot_is_empty_for_an_owner_without_profile_rows(self):
        self.service.remember("owner-a", "w", "meeting-time", "mornings")
        snapshot = self.service.profile_snapshot("owner-a")
        self.assertEqual((snapshot["text"], snapshot["entries"], snapshot["total_count"]), ("", [], 0))

    def test_snapshot_is_a_private_read_that_arms_the_turn_sink(self):
        self.service.remember_profile("owner-a", "w", "profile.allergy.peanut", "땅콩")
        markers = []
        guarded = MemoryService(self.store, private_read_sink=markers.append)
        snapshot = guarded.profile_snapshot("owner-a")
        self.assertTrue(snapshot["egress_guard_armed"])
        self.assertEqual(markers, [{"tool": "memory_service.profile_snapshot",
                                    "result": {"private_content_included": True, "row_count": 1}}])
        self.assertNotIn("땅콩", str(markers), "the marker carries no content")


if __name__ == "__main__":
    unittest.main()
