"""Search effective, audience-scoped evidence and explain the business decision."""

import re
import unicodedata

from . import claim_audiences, proof_register
from .proof_register import identifier, integer, label


def normalized(value):
    return "".join(character for character in unicodedata.normalize("NFKD", value).casefold()
                   if not unicodedata.combining(character))


def terms(value):
    return set(re.findall(r"[^\W_]+", normalized(value), re.UNICODE))


def enum(value, options, field):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"Unknown {field}")
    return value


def identifiers(value, field, limit=32):
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{field} must be an array of at most {limit} identifiers")
    items = [identifier(item) for item in value]
    if len(set(items)) != len(items):
        raise ValueError(f"{field} contains duplicates")
    return items


def request(data):
    desk = identifier(data["desk"])
    at = integer(data["at"], "at")
    raw_query = data["query"]
    if not isinstance(raw_query, dict):
        raise ValueError("query must be a JSON object")
    return desk, at, parse_query(raw_query)


def retrieval(db, desk, at, query):
    policy = claim_audiences.effective(db, desk, at)
    entries = proof_register.eligible(db, policy["audiences"], at)
    matches, report = evaluate([row for row in entries if row['details']['verified'] <= at], query)
    return {
        "desk": desk,
        "policy_revision": policy["revision"],
        "source_generation": proof_register.current_generation(db),
        "report": report,
        "citations": [proof_register.citation(item) for item in matches],
    }


def search(db, data):
    desk, at, query = request(data)
    result = retrieval(db, desk, at, query)
    result["query"] = query
    return result


def search_explain(db, data):
    result = search(db, data)
    return {
        "desk": result["desk"],
        "policy_revision": result["policy_revision"],
        "sources_used": [item["id"] for item in result["citations"]],
        "decision": result["report"].get("status"),
    }

import re

DOCUMENTS = {"manifest", "seal-photo", "delivery-note", "damage-photo", "invoice", "inspection"}
ROLES = {"sender", "carrier", "receiver", "inspector"}
ISSUES = {
    "shortage": {"manifest": {"sender", "carrier"}, "delivery-note": {"receiver"},
                 "seal-photo": {"carrier", "inspector"}},
    "damage": {"damage-photo": {"receiver", "inspector"}, "invoice": {"sender"},
               "inspection": {"inspector"}},
    "late": {"manifest": {"sender", "carrier"}, "delivery-note": {"receiver"}},
}
SHA = re.compile(r"[0-9a-f]{64}\Z")


def parse_record(value):
    digest = value["sha256"]
    if not isinstance(digest, str) or not SHA.fullmatch(digest) or digest == "0" * 64:
        raise ValueError("An evidence document requires a nonempty SHA-256 digest")
    exported = enum(value.get("quality", "original"), {"original", "copy", "blurred"}, "quality")
    captured = integer(value["captured"], "captured")
    verified = integer(value["verified"], "verified", captured)
    document = enum(value["document"], DOCUMENTS, "document")
    proves = value.get("proves", [document])
    if not isinstance(proves, list) or not proves or len(proves) > len(DOCUMENTS):
        raise ValueError(f"proves must list between 1 and {len(DOCUMENTS)} document kinds")
    proves = [enum(item, DOCUMENTS, "proved document") for item in proves]
    if document not in proves or len(set(proves)) != len(proves):
        raise ValueError("proves must include the primary document exactly once")
    original = value.get("original")
    if original is not None:
        original = identifier(original)
    record = {"shipment": identifier(value["shipment"]),
              "document": document, "proves": sorted(proves),
              "role": enum(value["role"], ROLES, "filing party"),
              "location": identifier(value["location"]),
              "captured": captured, "verified": verified, "sha256": digest, "quality": exported}
    if original is not None:
        record["original"] = original
    return record


def parse_query(value):
    shipped = integer(value["shipped"], "shipped")
    delivered = integer(value["delivered"], "delivered", shipped)
    return {"shipment": identifier(value["shipment"]),
            "issue": enum(value["issue"], ISSUES, "claim type"),
            "location": identifier(value["location"]),
            "shipped": shipped, "delivered": delivered}


def source_window(query, document):
    if document in {"manifest", "seal-photo"}:
        return query["shipped"], query["delivered"]
    if document == "invoice":
        return max(0, query["shipped"] - 172_800), query["delivered"] + 604_800
    return query["delivered"], query["delivered"] + 172_800


def gather(entries, query):
    grouped = {}
    requirements = ISSUES[query["issue"]]
    for row in entries:
        data = row["details"]
        if data["shipment"] != query["shipment"] or data["location"] != query["location"]:
            continue
        if data["role"] not in requirements.get(data["document"], set()) or data["quality"] == "blurred":
            continue
        start, end = source_window(query, data["document"])
        if not start <= data["captured"] <= end:
            continue
        grouped.setdefault(data["document"], []).append(row)
    return grouped


def prove_slots(row, query, requirements=None):
    """Document kinds an eligible attachment may stand in for on this claim."""
    data = row["details"]
    requirements = ISSUES[query["issue"]] if requirements is None else requirements
    slots = []
    for document in data.get("proves", [data["document"]]):
        if document not in requirements or data["role"] not in requirements[document]:
            continue
        if data["quality"] == "blurred":
            continue
        start, end = source_window(query, document)
        if start <= data["captured"] <= end:
            slots.append(document)
    return slots


def resolve(options):
    # Equal byte content across submitters counts once for a document.
    picked = {}
    for item in sorted(options, key=lambda row: (row["details"]["quality"] != "original",
                                                 -row["details"]["verified"], row["source"])):
        picked.setdefault(item["details"]["sha256"], item)
    return list(picked.values())


def assign_distinct(grouped, required):
    """Use augmenting paths so duplicate content cannot starve a proof slot."""
    seen_by_digest = {}
    selection = {}

    def place(document, seen):
        for item in grouped[document]:
            digest = item["details"]["sha256"]
            if digest in seen:
                continue
            seen.add(digest)
            previous = seen_by_digest.get(digest)
            if previous is None or place(previous, seen):
                seen_by_digest[digest] = document
                selection[document] = item
                return True
        return False

    for document in sorted(required, key=lambda key: (len(required[key]), key)):
        free = [item for item in grouped[document] if item["details"]["sha256"] not in seen_by_digest]
        if free:
            winner = free[0]
            seen_by_digest[winner["details"]["sha256"]] = document
            selection[document] = winner
        else:
            place(document, set())
    return selection


def evaluate(entries, query):
    choices = gather(entries, query)
    required = ISSUES[query["issue"]]
    ranked = {doc: resolve(choices.get(doc, [])) for doc in required}
    selection = assign_distinct(ranked, required)
    checklist = []
    for doc in sorted(required):
        state = "accepted" if doc in selection else "duplicate" if ranked[doc] else "missing"
        checklist.append({"document": doc, "state": state, "responsible": sorted(required[doc])})
    gaps = [item["document"] for item in checklist if item["state"] != "accepted"]
    status = "complete" if not gaps else "request-proof" if selection else "insufficient"
    selected = [selection[key] for key in sorted(selection)]
    return selected, {"status": status, "checklist": checklist, "missing": gaps,
                      "proof_count": len(selected)}
