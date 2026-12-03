"""Bind operations for the CLI and HTTP entry points."""

from . import (proof_register, claim_audiences, shipment_evidence, dossier_assembly,
               adjuster_outbox, claim_evidence)


def configure(db):
    proof_register.configure(db)
    claim_audiences.configure(db)
    dossier_assembly.configure(db)
    adjuster_outbox.configure(db)
    claim_evidence.configure(db)


ACTIONS = {
    "publish-source": proof_register.publish,
    "withdraw-source": proof_register.withdraw,
    "source-history": proof_register.history,
    "grant-desk": claim_audiences.grant,
    "desk-access": claim_audiences.inspect,
    "block-desk": claim_audiences.freeze,
    "desk-history": claim_audiences.history,
    "desk-version-status": claim_audiences.version_status,
    "preview-grant": claim_audiences.preview_change,
    "check-shipment-proof": shipment_evidence.search,
    "explain-check-shipment-proof": shipment_evidence.search_explain,
    "open-claim": claim_evidence.open_claim,
    "recommend-claim-proof": claim_evidence.recommendation_request,
    "sign-claim-proof": claim_evidence.sign,
    "close-claim": claim_evidence.close_claim,
    "read-claim": claim_evidence.read_claim,
    "assemble-claim-dossier": dossier_assembly.build,
    "read-answer": dossier_assembly.read,
    "answer-metadata": dossier_assembly.metadata,
    "answer-diff": dossier_assembly.diff,
    "confirm-answer-digest": dossier_assembly.confirm_digest,
    "queue-delivery": adjuster_outbox.enqueue,
    "preview-delivery": adjuster_outbox.preview,
    "acknowledge-delivery": adjuster_outbox.acknowledge,
    "cancel-delivery": adjuster_outbox.cancel,
    "delivery-history": adjuster_outbox.history,
    "reconcile-deliveries": adjuster_outbox.reconcile,
}

# Permission checks and publication invalidation always use live state.
REPLAY_ACTIONS = {"publish-source", "withdraw-source", "grant-desk", "block-desk"}
