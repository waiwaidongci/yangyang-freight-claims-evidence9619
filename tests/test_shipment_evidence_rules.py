import unittest

from service.domain import shipment_evidence
from tests.business_support import DeskCase


def evidence(source, document, role, digest, captured, quality="original"):
    return {"source": source, "details": {"shipment": "batch-a", "document": document,
                                           "role": role, "sha256": digest, "quality": quality,
                                           "captured": captured, "verified": captured, "location": "hub-five"}}


class ProofRules(unittest.TestCase):
    def setUp(self):
        self.query = {"shipment": "batch-a", "location": "hub-five", "issue": "late",
                      "shipped": 100, "delivered": 200}

    def test_zero_digest_rejected(self):
        with self.assertRaises(ValueError):
            shipment_evidence.parse_record({"sha256": "0"*64})

    def test_invoice_window_cannot_start_before_epoch(self):
        self.assertEqual(shipment_evidence.source_window(self.query, "invoice")[0], 0)

    def test_receiver_cannot_verify_outbound_manifest(self):
        row = evidence("x", "manifest", "receiver", "a", 150)
        self.assertEqual(shipment_evidence.gather([row], self.query), {})

    def test_same_file_cannot_satisfy_two_proof_slots(self):
        rows = [evidence("a", "manifest", "sender", "a", 150),
                evidence("b", "delivery-note", "receiver", "a", 250)]
        _, report = shipment_evidence.evaluate(rows, self.query)
        self.assertEqual((report["status"], report["proof_count"]), ("request-proof", 1))
        self.assertIn({"document": "manifest", "state": "duplicate", "responsible": ["carrier", "sender"]},
                      report["checklist"])

    def test_original_beats_more_recent_copy(self):
        original = evidence("a", "manifest", "sender", "a", 110)
        copy = evidence("b", "manifest", "sender", "a", 190, "copy")
        self.assertEqual(shipment_evidence.resolve([copy, original]), [original])

    def test_capture_window_excludes_postdelivery_manifest(self):
        row = evidence("a", "manifest", "sender", "a", 201)
        self.assertEqual(shipment_evidence.gather([row], self.query), {})

    def test_existing_match_can_move_to_free_its_digest(self):
        rows = [evidence("a", "manifest", "sender", "a", 150),
                evidence("b", "delivery-note", "receiver", "a", 250),
                evidence("c", "delivery-note", "receiver", "b", 249)]
        _, report = shipment_evidence.evaluate(rows, self.query)
        self.assertEqual((report["status"], report["proof_count"]), ("complete", 2))


class VerificationTime(DeskCase):
    def test_source_cannot_be_used_before_verification(self):
        self.seed()
        match = self.call(self.case["query_action"], self.query | {"at": 501199})
        self.assertEqual(match["report"]["proof_count"], 0)
        match = self.call(self.case["query_action"], self.query | {"at": 501200})
        self.assertEqual(match["report"]["proof_count"], 1)
