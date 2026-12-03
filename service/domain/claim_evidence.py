"""Sign freight-claim proof piece by piece and close on current attribution.

A claim needs the proof items of its issue type.  Attachments are signed one at a
time (``按件签收``).  A record that was verified may be able to prove several
document kinds, but within one claim each physical original occupies only one
item, so the same byte content or the same declared original never proves two
items.

A late homologous record can reveal that already-signed attachments are one
original.  Original receipts stay exactly as signed; items are matched again under
the current attribution, so a realigned receipt can move to another item and a
gap can reappear.

Recommendations use only qualified, unsigned attachments and choose the fewest
needed to complete the remaining items.  If no set can complete them the claim is
suspended.

A supplement and a signature share one write transaction.  When a supplement is
committed first the claim recommendation token changes, so signing with the
affected old recommendation is refused before any receipt is written.

The claim closes only when signed attachments cover every item under current
attribution.  Reading a claim returns both the untouched original receipts and the
evidence used by the closure.
"""

import json
from hashlib import sha256

from ..errors import ServiceError
from . import claim_audiences, proof_register, shipment_evidence
from .proof_register import identifier, integer

PLAN_KEYS = ("recommendation_digest", "recommendation", "proof_plan", "plan")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS claim_case(
            claim TEXT PRIMARY KEY,
            desk TEXT NOT NULL,
            query TEXT NOT NULL,
            shipment TEXT NOT NULL,
            location TEXT NOT NULL,
            created_at INTEGER NOT NULL
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS claim_receipt(
            claim TEXT NOT NULL,
            source TEXT NOT NULL,
            signed_at INTEGER NOT NULL,
            desk TEXT NOT NULL,
            version INTEGER NOT NULL,
            snapshot TEXT NOT NULL,
            PRIMARY KEY(claim,source),
            FOREIGN KEY(claim) REFERENCES claim_case(claim)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS claim_closure(
            claim TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            closed_at INTEGER NOT NULL,
            digest TEXT NOT NULL,
            body TEXT NOT NULL,
            PRIMARY KEY(claim,sequence),
            FOREIGN KEY(claim) REFERENCES claim_case(claim)
        )
    """)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":"))


def digest_of(value):
    return sha256(canonical(value).encode("utf-8")).hexdigest()


def coordinates(data):
    return identifier(data["desk"]), integer(data["at"], "at"), identifier(data["claim"])


def claim_row(db, claim, desk):
    row = db.execute("SELECT * FROM claim_case WHERE claim=?", (claim,)).fetchone()
    if row is None or row["desk"] != desk:
        raise ServiceError(404, "claim_missing", "No claim in this desk")
    return row


def loaded(db, desk, at, query):
    policy = claim_audiences.effective(db, desk, at)
    entries = [entry for entry in proof_register.eligible(db, policy["audiences"], at)
               if entry["details"]["shipment"] == query["shipment"]
               and entry["details"]["location"] == query["location"]
               and entry["details"]["verified"] <= at]
    receipts = [dict(row) for row in db.execute(
        "SELECT * FROM claim_receipt WHERE claim=? ORDER BY source", (query["claim"],)
    )]
    return policy, entries, receipts


def original_finder(all_records):
    """Build an identity map over the physical originals in a claim.

    Every revision of one source is the same logical document, so a source joins
    its content.  Declared ``original`` references join records as well, and a
    reference naming another source joins that source.  This is how a late
    homologous record can reveal two signed attachments as one original.
    """
    parent = {}

    def find(node):
        parent.setdefault(node, node)
        root = node
        while parent[root] != root:
            root = parent[root]
        while parent[node] != root:
            parent[node], node = root, parent[node]
        return root

    def union(left, right):
        a, b = find(left), find(right)
        if a != b:
            parent[b] = a

    source_ids = {record["source"] for record in all_records if "source" in record}
    for record in all_records:
        if "source" not in record:
            continue
        details = record["details"]
        source_node = ("s", record["source"])
        content_node = ("c", details["sha256"])
        find(source_node)
        union(source_node, content_node)
        declared = details.get("original")
        if declared is None:
            continue
        original_node = ("o", declared)
        union(content_node, original_node)
        if declared in source_ids:
            union(original_node, ("s", declared))

    labels = {}
    for node in parent:
        labels.setdefault(find(node), []).append(node)
    canonical = {root: min(members) for root, members in labels.items()}

    def identity(record):
        return canonical[find(("s", record["source"]))]

    return identity


def receipt_attachment(row):
    snapshot = json.loads(row["snapshot"])
    return {"source": row["source"], "version": row["version"],
            "generation": snapshot.get("generation"),
            "signed_at": row["signed_at"], "details": snapshot["details"]}


def attachment_rank(item):
    details = item["details"]
    return (details["quality"] != "original", -details["verified"], item["source"])


def group_of(root, records, required, query):
    requirements = shipment_evidence.ISSUES[query["issue"]]
    candidates = []
    slots = set()
    for record in records:
        covered = set(shipment_evidence.prove_slots(record, query, requirements)) & set(required)
        if covered:
            candidates.append({"record": record, "slots": covered, "rank": attachment_rank(record)})
            slots |= covered
    if not slots:
        return None
    ranked = sorted(candidates, key=lambda item: item["rank"])
    return {"id": root, "slots": slots, "records": ranked, "rank": ranked[0]["rank"]}


def arrange(groups, required):
    """Assign at most one original to each item with maximum cardinality."""
    offered = {item: sorted((group for group in groups if item in group["slots"]),
                            key=lambda group: group["rank"]) for item in required}
    owner = {}
    matched = {}

    def place(item, seen):
        for group in offered[item]:
            current = group["id"]
            if current in seen:
                continue
            seen.add(current)
            if current not in owner or place(owner[current], seen):
                owner[current] = item
                matched[item] = group
                return True
        return False

    for item in sorted(required, key=lambda key: (len(offered[key]), key)):
        place(item, set())
    chosen = {}
    for item, group in matched.items():
        chosen[item] = min((entry for entry in group["records"] if item in entry["slots"]),
                           key=lambda entry: entry["rank"])["record"]
    return chosen


def signed_pieces(views, identity, required, query):
    grouped = {}
    for view in views:
        grouped.setdefault(identity(view), []).append(view)
    groups = [group for group in (group_of(root, records, required, query)
                                  for root, records in grouped.items()) if group]
    return arrange(groups, required)


def unsigned_pieces(entries, identity, required, query, blocked_sources, blocked_ids):
    grouped = {}
    for entry in entries:
        if entry["source"] in blocked_sources or identity(entry) in blocked_ids:
            continue
        grouped.setdefault(identity(entry), []).append(entry)
    groups = [group for group in (group_of(root, records, required, query)
                                  for root, records in grouped.items()) if group]
    return arrange(groups, required)


def piece(item, record):
    details = record["details"]
    return {"document": item, "source": record["source"],
            "version": record.get("version"),
            "sha256": details["sha256"], "original": details.get("original"),
            "quality": details["quality"]}


def evaluate(db, desk, at, claim, query, record_closure=False):
    policy, entries, receipts = loaded(db, desk, at, query)
    required = sorted(shipment_evidence.ISSUES[query["issue"]])
    views = [receipt_attachment(row) for row in receipts]
    identity = original_finder(entries + views)
    signed = signed_pieces(views, identity, required, query)
    remaining = [item for item in required if item not in signed]
    blocked_ids = {identity(view) for view in views}
    unsigned = unsigned_pieces(entries, identity, remaining, query,
                               {view["source"] for view in views}, blocked_ids)
    feasible = len(unsigned) == len(remaining)
    fitted = unsigned if feasible else {}
    recommendation = [piece(item, fitted[item]) for item in remaining if item in fitted]
    status = "closed" if not remaining else "open" if feasible else "suspended"
    signed_evidence = [{"source": view["source"], "sha256": view["details"]["sha256"],
                        "original": view["details"].get("original")} for view in views]
    plan = {"claim": claim, "required": required,
            "signed": sorted(signed_evidence, key=lambda item: item["source"]),
            "attribution": sorted({str(identity(view)) for view in views}),
            "remaining": remaining, "recommendation": recommendation}
    view = {"claim": claim, "desk": desk, "status": status,
            "policy_revision": policy["revision"], "required": required,
            "signed": [piece(item, record) for item, record in sorted(signed.items())],
            "remaining": remaining,
            "recommendation": recommendation,
            "recommendation_digest": digest_of(plan),
            "suspension": None if feasible or not remaining else
            {"reason": "no-unsigned-set", "items": remaining}}
    if not remaining and record_closure:
        view["closure"] = store_closure(db, claim, at, policy, views, signed)
    else:
        view["closure"] = stored_closure(db, claim, policy, views, signed)
    return view, receipts, views, signed


def closure_body(claim, at, policy, views, signed):
    items = [piece(item, record) for item, record in sorted(signed.items())]
    receipts = [{"source": view["source"], "version": view["version"],
                 "signed_at": view["signed_at"]} for view in views]
    return {"claim": claim,
            "signature": digest_of({"claim": claim, "items": items,
                                    "original_receipts": receipts}),
            "closed_at": at, "policy_revision": policy["revision"],
            "items": items, "original_receipts": receipts}


def store_closure(db, claim, at, policy, views, signed):
    body = closure_body(claim, at, policy, views, signed)
    digest = body["signature"]
    current = db.execute("SELECT digest FROM claim_closure WHERE claim=? "
                         "ORDER BY sequence DESC LIMIT 1", (claim,)).fetchone()
    if current is None or current["digest"] != digest:
        sequence = db.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM claim_closure "
                              "WHERE claim=?", (claim,)).fetchone()[0]
        db.execute("INSERT INTO claim_closure VALUES(?,?,?,?,?)",
                   (claim, sequence, at, digest, canonical(body)))
    return {"digest": digest, "current": True, "evidence": body}


def stored_closure(db, claim, policy, views, signed):
    row = db.execute("SELECT digest,body,closed_at FROM claim_closure WHERE claim=? "
                     "ORDER BY sequence DESC LIMIT 1", (claim,)).fetchone()
    if row is None:
        return None
    body = closure_body(claim, row["closed_at"], policy, views, signed)
    return {"digest": row["digest"], "current": body["signature"] == row["digest"],
            "evidence": json.loads(row["body"])}


def open_claim(db, data):
    desk, at, query = shipment_evidence.request(data)
    claim = identifier(data["claim"])
    claim_audiences.effective(db, desk, at)
    if db.execute("SELECT 1 FROM claim_case WHERE claim=?", (claim,)).fetchone():
        raise ServiceError(409, "claim_exists", "Claim identifier is already in use")
    db.execute("INSERT INTO claim_case VALUES(?,?,?,?,?,?)",
               (claim, desk, canonical(query), query["shipment"], query["location"], at))
    query = dict(query, claim=claim)
    view, _, _, _ = evaluate(db, desk, at, claim, query)
    return view


def recommendation_request(db, data):
    desk, at, claim = coordinates(data)
    row = claim_row(db, claim, desk)
    if at < row["created_at"]:
        raise ServiceError(409, "claim_backdated", "Claim was opened after the requested time")
    query = dict(json.loads(row["query"]), claim=claim)
    view, _, _, _ = evaluate(db, desk, at, claim, query)
    return view


def presented_plan(data):
    for key in PLAN_KEYS:
        if key in data:
            value = data[key]
            if isinstance(value, str):
                if len(value) != 64:
                    raise ValueError("A 64-character recommendation digest is required")
                return ("digest", value)
            if isinstance(value, list):
                return ("pieces", value)
            if isinstance(value, dict) and isinstance(value.get("recommendation"), list):
                return ("pieces", value["recommendation"])
            raise ValueError("A recommendation digest, list, or plan object is required")
    return (None, None)


def stale(kind, token, current):
    if kind == "digest":
        return token != current["recommendation_digest"]
    return token != current["recommendation"]


def sign(db, data):
    desk, at, claim = coordinates(data)
    row = claim_row(db, claim, desk)
    if at < row["created_at"]:
        raise ServiceError(409, "claim_backdated", "Claim was opened after the requested time")
    query = dict(json.loads(row["query"]), claim=claim)
    source = identifier(data["source"])
    version = integer(data["version"], "version", 1)
    kind, token = presented_plan(data)

    current, _, views, _ = evaluate(db, desk, at, claim, query)
    if current["status"] == "closed":
        raise ServiceError(409, "claim_closed", "Every item is already covered by signed proof")
    if kind is not None and stale(kind, token, current):
        raise ServiceError(409, "recommendation_stale",
                           "A supplemental record changed this recommendation; re-plan before signing")
    if source in {view["source"] for view in views}:
        raise ServiceError(409, "already_signed", "This attachment is already signed on the claim")

    policy, entries, _ = loaded(db, desk, at, query)
    entry = next((item for item in entries if item["source"] == source), None)
    if entry is None:
        raise ServiceError(409, "source_not_signable",
                           "No effective supporting attachment with this revision is visible")
    if entry["version"] != version:
        raise ServiceError(409, "source_superseded", "The live attachment revision is different")
    if entry["details"]["verified"] > at:
        raise ServiceError(409, "source_unverified", "Attachment was not verified by the signing time")
    identity = original_finder(entries + views)
    if identity(entry) in {identity(view) for view in views}:
        raise ServiceError(409, "original_already_signed",
                           "One original already occupies an item on this claim")
    requirements = shipment_evidence.ISSUES[query["issue"]]
    covered = set(shipment_evidence.prove_slots(entry, query, requirements))
    if not covered & set(current["remaining"]):
        raise ServiceError(409, "proof_not_needed",
                           "Attachment cannot fill a remaining proof item")
    if kind == "digest" and source not in {piece["source"] for piece in current["recommendation"]}:
        raise ServiceError(409, "not_recommended",
                           "Attachment is not part of the current recommendation")

    snapshot = {"source": source, "version": entry["version"],
                "generation": entry["generation"], "caption": entry["caption"],
                "details": entry["details"]}
    db.execute("INSERT INTO claim_receipt VALUES(?,?,?,?,?,?)",
               (claim, source, at, desk, version, canonical(snapshot)))
    after, _, _, _ = evaluate(db, desk, at, claim, query, record_closure=True)
    return after


def close_claim(db, data):
    desk, at, claim = coordinates(data)
    row = claim_row(db, claim, desk)
    if at < row["created_at"]:
        raise ServiceError(409, "claim_backdated", "Claim was opened after the requested time")
    query = dict(json.loads(row["query"]), claim=claim)
    view, _, _, _ = evaluate(db, desk, at, claim, query, record_closure=True)
    if view["status"] != "closed":
        raise ServiceError(409, "claim_incomplete",
                           "Signed proof does not cover every item under current attribution")
    return view


def read_claim(db, data):
    desk, at, claim = coordinates(data)
    row = claim_row(db, claim, desk)
    if at < row["created_at"]:
        raise ServiceError(409, "claim_backdated", "Claim was opened after the requested time")
    query = dict(json.loads(row["query"]), claim=claim)
    view, receipts, _, _ = evaluate(db, desk, at, claim, query)
    view["receipts"] = [{"source": row["source"], "version": row["version"],
                         "signed_at": row["signed_at"],
                         "sha256": json.loads(row["snapshot"])["details"]["sha256"],
                         "original": json.loads(row["snapshot"])["details"].get("original"),
                         "quality": json.loads(row["snapshot"])["details"]["quality"]}
                        for row in receipts]
    return view
