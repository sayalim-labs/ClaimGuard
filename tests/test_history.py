import json
import sys
from pathlib import Path

import pytest

from claimguard.__main__ import main
from claimguard.comparison import compare
from claimguard.demo import run_demo
from claimguard.history import list_history, read_snapshot, record_assessment


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def policy():
    return read_snapshot(ROOT / "policies" / "data_residency.json")


@pytest.fixture
def record(monkeypatch, policy, tmp_path):
    """Feed controlled discovery evidence into the real validator and history writer."""
    baseline = read_snapshot(ROOT / "simulator" / "services.json")

    def save(records=None, *, gaps=(), selected_policy=None):
        records = baseline if records is None else records
        nodes = [
            {"service_id": row["service_id"], "metadata": row, "dependency_path": ["gateway", row["service_id"]]}
            for row in records
        ]
        for gap in gaps:
            nodes.append({
                "service_id": gap["service_id"], "metadata": None, "dependency_path": gap["dependency_path"],
            })
        discovery = {
            "nodes": nodes,
            "edges": [
                {"source": row["service_id"], "target": child}
                for row in records for child in row["downstream_service_ids"]
            ],
            "evidence_gaps": list(gaps),
        }
        monkeypatch.setattr("claimguard.history.discover", lambda port: discovery)
        path, result = record_assessment(8000, selected_policy or policy, tmp_path)
        assert read_snapshot(path) == result
        return result

    return baseline, save


def test_demo_runs_four_http_assessments_in_isolated_history(tmp_path, policy):
    baseline_file = ROOT / "simulator" / "services.json"
    original = baseline_file.read_bytes()
    snapshots = list(run_demo(policy, tmp_path))
    paths, results = zip(*snapshots)
    baseline, regression, gap, recovery = results

    assert [item["scenario"] for item in results] == ["baseline", "regression", "evidence_gap", "recovery"]
    assert [item["assessment"]["status"] for item in results] == ["PASS", "FAIL", "UNKNOWN", "PASS"]
    assert list_history(paths[0].parent) == list(paths)
    assert len({item["assessment_id"] for item in results}) == 4
    assert all(read_snapshot(path) == result for path, result in snapshots)
    assert baseline_file.read_bytes() == original
    assert baseline["comparison"]["baseline_available"] is False
    assert baseline["comparison"]["previous_assessment_id"] is None

    violation, = regression["comparison"]["regressions"]
    assert violation["type"] == "policy_violation"
    assert violation["claim_id"] == "C001"
    assert violation["service_id"] == "backup"
    assert violation["owner"] == "Data Protection"
    assert violation["previous_value"]["region"] == "eu-central-1"
    assert violation["current_value"]["region"] == "us-east-1"
    assert violation["dependency_path"] == ["gateway", "app", "primary-storage", "backup"]
    assert violation["assessment_timestamp"] == regression["assessment"]["assessment_timestamp"]
    assert (violation["previous_status"], violation["current_status"]) == ("PASS", "FAIL")

    degradation, = compare(baseline, gap)["regressions"]
    assert (degradation["previous_status"], degradation["current_status"]) == ("PASS", "UNKNOWN")
    assert degradation["type"] == "evidence_degradation"
    new_gap, = gap["comparison"]["new_evidence_gaps"]
    assert new_gap["reason"] == "Simulator returned HTTP 404."
    assert gap["comparison"]["recoveries"] == []
    outcome, = recovery["comparison"]["recoveries"]
    assert (outcome["previous_status"], outcome["current_status"]) == ("UNKNOWN", "PASS")
    direct, = compare(regression, recovery)["recoveries"]
    assert (direct["previous_status"], direct["current_status"]) == ("FAIL", "PASS")


def test_new_dependency_is_discovered_and_regression_is_reported(tmp_path, policy):
    from claimguard.demo import _serve

    baseline = read_snapshot(ROOT / "simulator" / "services.json")
    archive = {**next(row for row in baseline if row["service_id"] == "backup")}
    archive.update(service_id="archive", region="us-east-1")
    with _serve(baseline) as port:
        record_assessment(port, policy, tmp_path)
    changed = [
        {**row, "downstream_service_ids": ["archive"]} if row["service_id"] == "backup" else row
        for row in baseline
    ]
    with _serve([*changed, archive]) as port:
        _, snapshot = record_assessment(port, policy, tmp_path)
    result = snapshot["comparison"]
    assert result["architecture_changes"]["added_services"] == ["archive"]
    assert result["architecture_changes"]["added_edges"] == [{"source": "backup", "target": "archive"}]
    violation, = result["regressions"]
    assert violation["service_id"] == "archive"
    assert violation["previous_status"] is None
    assert violation["current_status"] == "FAIL"


def test_architecture_changes_can_be_compliant(record):
    services, save = record
    save()
    backup = next(row for row in services if row["service_id"] == "backup")
    backup.update(region="eu-west-1", data_classification="public", persists_data=False)
    current = save()
    result = current["comparison"]
    assert current["assessment"]["status"] == "PASS"
    assert result["regressions"] == []
    assert result["recoveries"] == []
    assert result["applicability_changes"] == [
        {"service_id": "backup", "previous_applicable": True, "current_applicable": False},
    ]
    assert {change["field"] for change in result["architecture_changes"]["metadata_changes"]} == {
        "region", "data_classification", "persists_data",
    }


@pytest.mark.parametrize("upstream_available", [True, False])
def test_disappearing_failing_service_is_unverified(record, upstream_available):
    services, save = record
    next(row for row in services if row["service_id"] == "backup")["region"] = "us-east-1"
    save()
    primary = next(row for row in services if row["service_id"] == "primary-storage")
    primary["downstream_service_ids"] = []
    removed = {"backup", "replica"}
    gaps = []
    if not upstream_available:
        removed.add("primary-storage")
        gaps.append({
            "service_id": "primary-storage",
            "field": "metadata",
            "reason": "Simulator returned HTTP 404.",
            "dependency_path": ["gateway", "app", "primary-storage"],
        })
    result = save([row for row in services if row["service_id"] not in removed], gaps=gaps)["comparison"]
    assert result["recoveries"] == []
    architecture = result["architecture_changes"]
    assert architecture["removed_services"] == ["backup", "replica"]
    assert {"source": "primary-storage", "target": "backup", "confirmed": upstream_available} in (
        architecture["removed_edges"]
    )
    assert architecture["topology_complete"] is upstream_available
    backup = next(item for item in result["unverified_services"] if item["service_id"] == "backup")
    assert backup["previous_status"] == "FAIL"
    assert backup["current_status"] == "UNKNOWN"


def test_changed_policy_withholds_regression_and_recovery_labels(record, policy):
    _, save = record
    before = save()
    changed_policy = {**policy, "approved_regions": ["eu-west-1"]}
    after = save(selected_policy=changed_policy)
    result = after["comparison"]
    assert before["assessment"]["status"] == "PASS"
    assert after["assessment"]["status"] == "FAIL"
    assert result["policy_changed"] and not result["comparable"]
    assert result["previous_policy_fingerprint"] != result["current_policy_fingerprint"]
    assert result["regressions"] == []
    assert result["recoveries"] == []


def test_policy_fingerprint_ignores_object_key_order(record, policy):
    _, save = record
    before = save()
    reordered = json.loads(json.dumps(policy, sort_keys=True))
    after = save(selected_policy=reordered)
    assert before["policy_fingerprint"] == after["policy_fingerprint"]
    assert after["comparison"]["comparable"]


def _without_backup(services):
    return [
        {**row, "downstream_service_ids": [child for child in row["downstream_service_ids"] if child != "backup"]}
        for row in services if row["service_id"] != "backup"
    ]


def test_previously_applicable_backup_disappears(record):
    services, save = record
    save()
    result = save(_without_backup(services))
    assessment = result["assessment"]
    assert assessment["status"] == "UNKNOWN"
    gap, = assessment["coverage_gaps"]
    assert gap["service_id"] == "backup"
    assert gap["owner"] == "Data Protection"
    assert gap["previous_value"]["region"] == "eu-central-1"
    assert result["discovery"]["evidence_gaps"] == []
    assert result["comparison"]["regressions"][0]["type"] == "evidence_degradation"


def test_missing_backup_remains_unverified_across_assessments(record):
    services, save = record
    save()
    missing = _without_backup(services)
    for _ in range(3):
        result = save(missing)
        assert result["assessment"]["status"] == "UNKNOWN"
        assert [gap["service_id"] for gap in result["assessment"]["coverage_gaps"]] == ["backup"]
    assert result["comparison"]["regressions"] == []
    assert result["comparison"]["recoveries"] == []


def test_known_violation_takes_precedence_over_missing_backup(record):
    services, save = record
    save()
    next(row for row in services if row["service_id"] == "replica")["region"] = "us-east-1"
    result = save(_without_backup(services))
    assert result["assessment"]["status"] == "FAIL"
    assert [gap["service_id"] for gap in result["assessment"]["coverage_gaps"]] == ["backup"]
    assert result["comparison"]["current_overall_status"] == "FAIL"


def test_reappearing_backup_requires_evidence_before_recovery(record):
    services, save = record
    save()
    save(_without_backup(services))
    backup = next(row for row in services if row["service_id"] == "backup")
    backup["persists_data"] = False
    out_of_scope = save()
    assert out_of_scope["assessment"]["status"] == "UNKNOWN"
    assert out_of_scope["comparison"]["recoveries"] == []
    backup["persists_data"] = True
    recovered = save()
    assert recovered["assessment"]["status"] == "PASS"
    assert recovered["assessment"]["coverage_gaps"] == []
    event, = recovered["comparison"]["recoveries"]
    assert (event["service_id"], event["previous_status"], event["current_status"]) == ("backup", "UNKNOWN", "PASS")


def test_missing_endpoint_then_disappearing_link_keeps_coverage_gap(record):
    services, save = record
    save()
    unavailable = [row for row in services if row["service_id"] != "backup"]
    gap = {
        "service_id": "backup", "field": "metadata", "reason": "Simulator returned HTTP 404.",
        "dependency_path": ["gateway", "app", "primary-storage", "backup"],
    }
    save(unavailable, gaps=[gap])
    result = save(_without_backup(services))
    assert result["assessment"]["status"] == "UNKNOWN"
    assert result["assessment"]["coverage_gaps"][0]["previous_value"]["region"] == "eu-central-1"


def test_effective_status_matches_cli_export_history_and_comparison(record, tmp_path, monkeypatch, capsys):
    services, save = record
    save()
    save(_without_backup(services))
    export = tmp_path / "export.json"

    def run(*args):
        monkeypatch.setattr(sys, "argv", ["claimguard", *args, "--history-dir", str(tmp_path)])
        main()
        return capsys.readouterr().out

    assert "C001 UNKNOWN" in run("assess", "--output", str(export))
    assert "C001 UNKNOWN" in run("history").splitlines()[0]
    assert "Overall status: UNKNOWN -> UNKNOWN" in run("compare")
    result = read_snapshot(export)
    assert result == read_snapshot(list_history(tmp_path)[-1])
    assert result["assessment"]["status"] == result["comparison"]["current_overall_status"] == "UNKNOWN"
    assert result["assessment"]["coverage_gaps"] == result["comparison"]["unverified_services"]


def test_older_history_reconstructs_open_gaps_without_rewriting_files(record, tmp_path):
    services, save = record
    save()
    missing = _without_backup(services)
    save(missing)
    save(missing)
    original = {}
    for path in list_history(tmp_path):
        snapshot = read_snapshot(path)
        del snapshot["assessment"]["coverage_gaps"]
        snapshot["assessment"]["status"] = "PASS"
        path.write_text(json.dumps(snapshot))
        original[path] = path.read_bytes()
    result = save(missing)
    assert result["assessment"]["status"] == "UNKNOWN"
    assert [gap["service_id"] for gap in result["assessment"]["coverage_gaps"]] == ["backup"]
    assert all(path.read_bytes() == contents for path, contents in original.items())
