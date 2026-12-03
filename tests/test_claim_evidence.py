"""Claim close-out: per-piece signing, re-attribution, minimal recommendation, closure."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import claim_evidence
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure
from service.errors import ServiceError

A = "a" * 64
B = "b" * 64
C = "c" * 64
D = "d" * 64
E = "e" * 64


class ClaimCase(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.app = Application(Path(directory.name) / "claim.db", configure, ACTIONS, REPLAY_ACTIONS)
        self.grant()
        self.query = {"shipment": "mu-7", "issue": "late", "location": "bay-9",
                     "shipped": 100, "delivered": 200}
        self.at = 600000

    def grant(self):
        self.call("grant-desk", {"desk": "operator", "revision": 1, "allow": ["field"], "deny": []})

    def call(self, action, data, token=None):
        return self.app.dispatch(action, data, token)[0]

    def publish(self, source, document, role, digest, captured, version=1, **extra):
        details = {"shipment": "mu-7", "document": document, "role": role,
                   "location": "bay-9", "captured": captured, "verified": captured,
                   "sha256": digest}
        details.update(extra)
        return self.call("publish-source", {"source": source, "version": version,
                                           "audience": "field", "caption": source,
                                           "effective": 0, "details": details})

    def open(self):
        return self.call("open-claim", {"claim": "k1", "desk": "operator", "at": self.at,
                                        "query": self.query})

    def recommend(self):
        return self.call("recommend-claim-proof", {"claim": "k1", "desk": "operator",
                                                   "at": self.at})

    def sign(self, source, version=1, digest=None):
        data = {"claim": "k1", "desk": "operator", "at": self.at,
                "source": source, "version": version}
        if digest is not None:
            data["recommendation_digest"] = digest
        return self.call("sign-claim-proof", data)

    def read(self):
        return self.call("read-claim", {"claim": "k1", "desk": "operator", "at": self.at})

    def close(self):
        return self.call("close-claim", {"claim": "k1", "desk": "operator", "at": self.at})

    def status(self, action, data):
        with self.assertRaises(ServiceError) as caught:
            self.call(action, data)
        return caught.exception


class SigningPieces(ClaimCase):
    def test_one_signature_covers_one_item_at_a_time(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        draft = self.open()
        self.assertEqual(draft["status"], "open")
        self.assertEqual(sorted(draft["remaining"]), ["delivery-note", "manifest"])
        after = self.sign("manifest-1")
        self.assertEqual(after["remaining"], ["delivery-note"])
        self.assertEqual([item["document"] for item in after["signed"]], ["manifest"])

    def test_claim_closes_only_when_every_item_is_signed(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.sign("manifest-1")
        self.assertEqual(self.status("close-claim", {"claim": "k1", "desk": "operator",
                                                     "at": self.at}).code, "claim_incomplete")
        self.sign("note-1")
        closed = self.close()
        self.assertEqual(closed["status"], "closed")
        self.assertEqual(closed["closure"]["current"], True)

    def test_same_content_cannot_satisfy_two_items(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", A, 250)
        draft = self.open()
        self.assertEqual(draft["status"], "suspended")
        self.assertEqual(draft["recommendation"], [])
        self.sign("manifest-1")
        after = self.recommend()
        self.assertEqual(after["status"], "suspended")
        self.assertEqual(after["remaining"], ["delivery-note"])

    def test_signing_an_already_filled_item_is_refused(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("manifest-2", "manifest", "carrier", B, 150)
        self.publish("note-1", "delivery-note", "receiver", C, 250)
        self.open()
        self.sign("manifest-1")
        error = self.status("sign-claim-proof", {"claim": "k1", "desk": "operator",
                                                 "at": self.at, "source": "manifest-2",
                                                 "version": 1})
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, "proof_not_needed")


class Recommendations(ClaimCase):
    def test_fewest_attachments_complete_the_gap(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.publish("note-2", "delivery-note", "receiver", C, 250)
        draft = self.open()
        self.assertEqual(len(draft["recommendation"]), 2)
        self.assertEqual({item["document"] for item in draft["recommendation"]},
                         {"manifest", "delivery-note"})

    def test_unsigned_only_never_recommends_a_signed_source(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.sign("manifest-1")
        after = self.recommend()
        self.assertEqual([item["source"] for item in after["recommendation"]], ["note-1"])

    def test_no_completing_set_suspends_the_claim(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        draft = self.open()
        self.assertEqual(draft["status"], "suspended")
        self.assertEqual(draft["recommendation"], [])
        self.assertEqual(draft["suspension"]["items"], ["delivery-note", "manifest"])

    def test_unverified_candidate_is_not_offered(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250, verified=700000)
        draft = self.open()
        self.assertEqual(draft["status"], "suspended")

    def test_multi_item_attachment_covers_only_one_original(self):
        query = dict(self.query, issue="damage")
        self.call("open-claim", {"claim": "k2", "desk": "operator", "at": self.at, "query": query})
        self.publish("combo", "inspection", "inspector", D, 260,
                     proves=["inspection", "damage-photo"])
        self.publish("invoice-1", "invoice", "sender", B, 120)
        view = self.call("recommend-claim-proof", {"claim": "k2", "desk": "operator",
                                                   "at": self.at})
        self.assertEqual(view["status"], "suspended")
        self.assertEqual(view["remaining"], ["damage-photo", "inspection", "invoice"])

    def test_signed_item_disappears_from_next_recommendation(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        before = self.recommend()
        self.assertEqual({item["document"] for item in before["recommendation"]},
                         {"manifest", "delivery-note"})
        self.sign("note-1")
        after = self.recommend()
        self.assertEqual([item["document"] for item in after["recommendation"]], ["manifest"])


class Reattribution(ClaimCase):
    def test_late_original_link_keeps_receipt_and_reopens_gap(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.sign("manifest-1")
        self.sign("note-1")
        self.assertEqual(self.close()["status"], "closed")
        # A late revision reveals note-1 is the same original as manifest-1.
        self.publish("note-1", "delivery-note", "receiver", B, 250, version=2, original="manifest-1")
        view = self.read()
        self.assertEqual(view["status"], "suspended")
        self.assertEqual(view["remaining"], ["manifest"])
        self.assertEqual([(item["source"], item["version"]) for item in view["receipts"]],
                         [("manifest-1", 1), ("note-1", 1)])
        self.assertFalse(view["closure"]["current"])

    def test_original_receipt_is_never_rewritten(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.sign("manifest-1")
        self.sign("note-1")
        before = [(item["source"], item["version"], item["signed_at"]) for item in self.read()["receipts"]]
        self.publish("note-1", "delivery-note", "receiver", B, 250, version=2, original="manifest-1")
        after = [(item["source"], item["version"], item["signed_at"]) for item in self.read()["receipts"]]
        self.assertEqual(before, after)


class ConcurrentSupplement(ClaimCase):
    def test_supplement_committed_first_blocks_affected_old_recommendation(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        draft = self.open()
        decision = draft["recommendation_digest"]
        # The supplement lands first: manifest-1 gets a superseding revision.
        self.publish("manifest-1", "manifest", "carrier", A, 150, version=2, original="late-batch")
        error = self.status("sign-claim-proof", {"claim": "k1", "desk": "operator", "at": self.at,
                                                 "source": "note-1", "version": 1,
                                                 "recommendation_digest": decision})
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, "recommendation_stale")
        self.assertEqual(self.read()["receipts"], [])

    def test_matching_token_still_signs(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        token = self.recommend()["recommendation_digest"]
        signed = self.sign("note-1", digest=token)
        self.assertEqual([item["document"] for item in signed["signed"]], ["delivery-note"])

    def test_unverified_at_sign_time_is_refused(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150, verified=650000)
        self.publish("note-1", "delivery-note", "receiver", B, 250, verified=250)
        self.open()
        error = self.status("sign-claim-proof", {"claim": "k1", "desk": "operator",
                                                 "at": self.at, "source": "manifest-1",
                                                 "version": 1})
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, "source_not_signable")


class ClosureReadBack(ClaimCase):
    def test_closure_evidence_survives_new_publication(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.sign("manifest-1")
        self.sign("note-1")
        closed = self.close()
        digest = closed["closure"]["digest"]
        # An unrelated shipment's record must not disturb the stored closure.
        self.publish("other", "manifest", "carrier", E, 150, shipment="mu-8")
        view = self.read()
        self.assertEqual(view["closure"]["digest"], digest)
        self.assertEqual(sorted(item["source"] for item in view["closure"]["evidence"]["items"]),
                         ["manifest-1", "note-1"])
        self.assertEqual(sorted(item["source"] for item in view["closure"]["evidence"]["original_receipts"]),
                         ["manifest-1", "note-1"])

    def test_signed_receipts_are_reported_on_read(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.sign("manifest-1")
        view = self.read()
        self.assertEqual([item["source"] for item in view["receipts"]], ["manifest-1"])
        self.assertEqual(view["receipts"][0]["version"], 1)


class ClaimPermissions(ClaimCase):
    def test_another_desk_cannot_read_or_sign(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.open()
        error = self.status("read-claim", {"claim": "k1", "desk": "other", "at": self.at})
        self.assertEqual(error.status, 404)

    def test_blocked_desk_cannot_sign(self):
        self.publish("manifest-1", "manifest", "carrier", A, 150)
        self.publish("note-1", "delivery-note", "receiver", B, 250)
        self.open()
        self.call("block-desk", {"desk": "operator", "revision": 1, "at": self.at})
        error = self.status("sign-claim-proof", {"claim": "k1", "desk": "operator",
                                                 "at": self.at, "source": "manifest-1",
                                                 "version": 1})
        self.assertEqual(error.status, 403)

    def test_duplicate_claim_identifier_is_rejected(self):
        self.open()
        error = self.status("open-claim", {"claim": "k1", "desk": "operator",
                                           "at": self.at, "query": self.query})
        self.assertEqual(error.status, 409)
        self.assertEqual(error.code, "claim_exists")


class DocumentedClaimScenario(unittest.TestCase):
    def test_claim_fixture_replays(self):
        from service.scenario import load_steps, play

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "fixture.db", configure, ACTIONS, REPLAY_ACTIONS)
        steps = load_steps(Path(__file__).resolve().parents[1] / "fixtures/claims-example.json")
        result = play(app, steps)
        self.assertEqual(result["passed"], len(steps))
