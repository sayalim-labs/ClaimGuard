from collections import defaultdict

from claimguard.validation import applicability


TRACKED_FIELDS = ("region", "data_classification", "persists_data")
TOPOLOGY_FIELDS = {"metadata", "downstream_service_ids"}


def _index(records):
    return {record["service_id"]: record for record in records}


def _edges(discovery):
    return {(edge["source"], edge["target"]) for edge in discovery["edges"]}


def _gaps(discovery):
    return {(gap["service_id"], gap["field"]): gap for gap in discovery["evidence_gaps"]}


def _values(metadata):
    return {field: metadata.get(field) for field in TRACKED_FIELDS} if metadata is not None else None


def _event(kind, service_id, previous, current, old_data, new_data, assessment, explanation):
    current = current or {}
    previous = previous or {}
    return {
        "type": kind,
        "claim_id": assessment["claim_id"],
        "service_id": service_id,
        "owner": current.get("owner") or previous.get("owner"),
        "previous_value": _values(old_data),
        "current_value": _values(new_data),
        "previous_status": previous.get("status"),
        "current_status": current.get("status", "UNKNOWN"),
        "dependency_path": current.get("dependency_path") or previous.get("dependency_path"),
        "assessment_timestamp": assessment["assessment_timestamp"],
        "explanation": explanation,
    }


def coverage_gaps(previous, current):
    """Carry forward previously applicable services until residency can be evaluated."""
    if previous is None:
        return []

    assessment = current["assessment"]
    current_findings = _index(assessment["findings"])
    current_nodes = _index(current["discovery"]["nodes"])
    previous_findings = _index(previous["assessment"]["findings"])
    existing = _index(previous["assessment"].get("coverage_gaps", []))
    pending = existing.copy()
    for node in previous["discovery"]["nodes"]:
        metadata = node["metadata"]
        service_id = node["service_id"]
        if service_id not in pending and applicability(metadata, previous["policy"]) is True:
            pending[service_id] = _event(
                "service_unverified", service_id, previous_findings[service_id], None,
                metadata, None, assessment, "",
            )

    gaps = []
    for service_id, last_known in sorted(pending.items()):
        finding = current_findings.get(service_id)
        if finding is None:
            explanation = "The service was not reached in the current discovery. Its residency is unverified."
        elif finding["status"] == "UNKNOWN":
            explanation = finding["rationale"]
        elif finding["status"] == "NOT_APPLICABLE" and service_id in existing:
            explanation = "Current metadata reports the service out of scope. Independent verification is unavailable."
        else:
            continue
        gaps.append({
            **last_known,
            "current_value": _values(current_nodes.get(service_id, {}).get("metadata")),
            "current_status": "UNKNOWN",
            "assessment_timestamp": assessment["assessment_timestamp"],
            "explanation": explanation,
        })
    return gaps


def compare(previous, current):
    """Compare two snapshots, preserving the distinction between evidence and inference."""
    result = {
        "baseline_available": previous is not None,
        "previous_assessment_id": previous["assessment_id"] if previous else None,
        "current_assessment_id": current["assessment_id"],
        "comparable": None,
    }
    if previous is None:
        return result

    policy_changed = previous["policy_fingerprint"] != current["policy_fingerprint"]
    result.update({
        "comparable": not policy_changed,
        "policy_changed": policy_changed,
        "previous_policy_fingerprint": previous["policy_fingerprint"],
        "current_policy_fingerprint": current["policy_fingerprint"],
        "previous_overall_status": previous["assessment"]["status"],
        "current_overall_status": current["assessment"]["status"],
    })
    before, after = previous["discovery"], current["discovery"]
    old_nodes, new_nodes = _index(before["nodes"]), _index(after["nodes"])
    old_gaps, new_gaps = _gaps(before), _gaps(after)
    old_edges, new_edges = _edges(before), _edges(after)
    old_findings = _index(previous["assessment"]["findings"])
    new_findings = _index(current["assessment"]["findings"])
    old_coverage = _index(previous["assessment"].get("coverage_gaps", []))
    unverified = current["assessment"].get(
        "coverage_gaps", current.get("comparison", {}).get("unverified_services", [])
    )
    new_coverage = _index(unverified)
    incomplete_sources = {source for source, field in new_gaps if field in TOPOLOGY_FIELDS}

    changes = result["architecture_changes"] = {
        "added_services": sorted(new_nodes.keys() - old_nodes.keys()),
        "removed_services": sorted(old_nodes.keys() - new_nodes.keys()),
        "added_edges": [{"source": a, "target": b} for a, b in sorted(new_edges - old_edges)],
        "removed_edges": [
            {"source": a, "target": b, "confirmed": a in new_nodes and a not in incomplete_sources}
            for a, b in sorted(old_edges - new_edges)
        ],
        "metadata_changes": [],
        "topology_complete": not incomplete_sources,
    }
    result["new_evidence_gaps"] = [new_gaps[key] for key in sorted(new_gaps.keys() - old_gaps.keys())]
    gaps_by_service = defaultdict(set)
    for service_id, field in old_gaps.keys() | new_gaps.keys():
        gaps_by_service[service_id].add(field)

    scope_changes = result["applicability_changes"] = []
    regressions = result["regressions"] = []
    recoveries = result["recoveries"] = []
    result["unverified_services"] = unverified

    for service_id in sorted(old_nodes.keys() | new_nodes.keys()):
        old_data = old_nodes.get(service_id, {}).get("metadata")
        new_data = new_nodes.get(service_id, {}).get("metadata")
        old = old_findings.get(service_id)
        new = new_findings.get(service_id)

        if old_data is not None and new_data is not None:
            for field in TRACKED_FIELDS:
                if field not in gaps_by_service[service_id] and old_data[field] != new_data[field]:
                    changes["metadata_changes"].append({
                        "service_id": service_id,
                        "field": field,
                        "previous_value": old_data[field],
                        "current_value": new_data[field],
                    })

        if old and new:
            old_scope = applicability(old_data, previous["policy"])
            new_scope = applicability(new_data, current["policy"])
            if old_scope != new_scope:
                scope_changes.append({
                    "service_id": service_id,
                    "previous_applicable": old_scope,
                    "current_applicable": new_scope,
                })

        old_status = old["status"] if old else None
        new_status = new["status"] if new else None
        kind = explanation = None
        if not new and service_id in new_coverage and service_id not in old_coverage:
            kind, explanation = "evidence_degradation", new_coverage[service_id]["explanation"]
        elif new_status == "FAIL" and old_status != "FAIL":
            kind, explanation = "policy_violation", new["rationale"]
        elif new_status == "UNKNOWN" and old_status in {"PASS", "FAIL"}:
            kind, explanation = "evidence_degradation", new["rationale"]
        elif new_status == "PASS" and (old_status in {"FAIL", "UNKNOWN"} or service_id in old_coverage):
            kind, explanation = "recovery", new["rationale"]
            if old_status not in {"FAIL", "UNKNOWN"}:
                old = {**old_coverage[service_id], "status": "UNKNOWN"}
                old_data = old_coverage[service_id]["previous_value"]

        if kind and not policy_changed:
            events = recoveries if kind == "recovery" else regressions
            events.append(_event(
                kind, service_id, old, new, old_data, new_data, current["assessment"], explanation,
            ))

    return result
