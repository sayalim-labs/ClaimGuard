from collections import defaultdict
from datetime import datetime, timezone

from claimguard.discovery import is_text


def applicability(metadata, policy):
    """Return whether C001 applies, or None if scope cannot be determined."""
    metadata = metadata or {}
    persists = metadata.get("persists_data")
    classification = metadata.get("data_classification")
    if persists is False:
        return False
    if is_text(classification):
        if classification not in policy["applicable_data_classifications"]:
            return False
        if persists is True:
            return True
    return None


def _evaluate(metadata, gaps, policy):
    if metadata is None:
        return "UNKNOWN", gaps["metadata"]

    applies = applicability(metadata, policy)
    region = metadata.get("region")
    if applies is False:
        status = "NOT_APPLICABLE"
        if metadata.get("persists_data") is False:
            rationale = "Service does not persist data."
        else:
            rationale = "Data classification is outside the commitment."
    elif applies is None:
        status, rationale = "UNKNOWN", "Persistence or data classification is missing or invalid."
    elif "region" in gaps:
        status, rationale = "UNKNOWN", "The storage region is missing or invalid."
    elif region not in policy["approved_regions"]:
        status, rationale = "FAIL", f"Storage region {region} is outside the approved regions."
    else:
        status, rationale = "PASS", f"Storage region {region} is approved."

    if "downstream_service_ids" in gaps:
        rationale += " Downstream dependencies are incomplete."
        if status != "FAIL":
            status = "UNKNOWN"
    return status, rationale


def assess(discovery, policy):
    """Apply C001 to the metadata reported by dependency discovery."""
    if policy["storage_scope"]["persists_data"] is not True:
        raise ValueError("Expected a storage policy scoped to persistent services.")
    for field in ("approved_regions", "applicable_data_classifications"):
        values = policy[field]
        if not isinstance(values, list) or not values or not all(is_text(value) for value in values):
            raise ValueError(f"Expected a nonempty list of strings for {field}.")

    timestamp = datetime.now(timezone.utc).isoformat()
    gaps_by_service = defaultdict(dict)
    for gap in discovery["evidence_gaps"]:
        gaps_by_service[gap["service_id"]][gap["field"]] = gap["reason"]

    findings = []
    for node in discovery["nodes"]:
        service_id = node["service_id"]
        metadata = node["metadata"]
        status, rationale = _evaluate(metadata, gaps_by_service[service_id], policy)
        owner = (metadata or {}).get("owner")
        region = (metadata or {}).get("region")
        findings.append({
            "service_id": service_id,
            "status": status,
            "owner": owner if is_text(owner) else None,
            "observed_region": region if is_text(region) else None,
            "expected_regions": policy["approved_regions"],
            "dependency_path": node["dependency_path"],
            "rationale": rationale,
            "assessment_timestamp": timestamp,
        })

    statuses = {finding["status"] for finding in findings}
    overall = "PASS"
    if "FAIL" in statuses:
        overall = "FAIL"
    elif "UNKNOWN" in statuses or not findings:
        overall = "UNKNOWN"
    return {
        "claim_id": policy["claim_id"],
        "claim_description": policy["claim_description"],
        "status": overall,
        "assessment_timestamp": timestamp,
        "findings": findings,
    }
