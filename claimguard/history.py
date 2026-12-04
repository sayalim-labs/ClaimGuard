import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import uuid4

from claimguard.comparison import compare, coverage_gaps
from claimguard.discovery import discover
from claimguard.validation import assess


def list_history(directory):
    """Return snapshot paths from oldest to newest using their UTC filenames."""
    return sorted(directory.glob("assessment-*.json"))


def read_snapshot(path):
    return json.loads(path.read_text(encoding="utf-8"))


def record_assessment(port, policy, directory, *, scenario=None):
    discovery = discover(port)
    assessment = assess(discovery, policy)
    canonical_policy = json.dumps(policy, sort_keys=True, separators=(",", ":"))
    snapshot = {
        "assessment_id": str(uuid4()),
        "policy_fingerprint": hashlib.sha256(canonical_policy.encode("utf-8")).hexdigest(),
        "policy": policy,
        "discovery": discovery,
        "assessment": assessment,
    }
    if scenario is not None:
        snapshot["scenario"] = scenario

    history = list_history(directory)
    previous = read_snapshot(history[-1]) if history else None
    if previous is not None and "coverage_gaps" not in previous["assessment"]:
        # Reconstruct open gaps from pre-safeguard history without rewriting saved evidence.
        previous = None
        for path in history:
            saved = read_snapshot(path)
            if "coverage_gaps" not in saved["assessment"]:
                saved["assessment"]["coverage_gaps"] = coverage_gaps(previous, saved)
            previous = saved
    assessment["coverage_gaps"] = coverage_gaps(previous, snapshot)
    if assessment["coverage_gaps"] and assessment["status"] == "PASS":
        assessment["status"] = "UNKNOWN"
    snapshot["comparison"] = compare(previous, snapshot)

    timestamp = assessment["assessment_timestamp"].replace(":", "").replace("+0000", "Z")
    path = directory / f"assessment-{timestamp}-{snapshot['assessment_id']}.json"
    directory.mkdir(parents=True, exist_ok=True)
    # Publish the finished JSON in one operation so readers cannot see a partial file.
    with NamedTemporaryFile(mode="w", dir=directory, encoding="utf-8", delete=False) as output:
        temporary_path = Path(output.name)
        try:
            output.write(json.dumps(snapshot, indent=2) + "\n")
            output.close()
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return path, snapshot
