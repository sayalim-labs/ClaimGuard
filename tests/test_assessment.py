import json
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import requests

from claimguard.discovery import discover
from claimguard.validation import assess


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def policy():
    return json.loads((ROOT / "policies" / "data_residency.json").read_text())


@pytest.fixture
def simulator(monkeypatch):
    records = json.loads((ROOT / "simulator" / "services.json").read_text())
    services = {record["service_id"]: record for record in records}
    calls = Counter()

    def get(session, url, *, timeout, allow_redirects):
        parsed = urlsplit(url)
        assert parsed.hostname == "127.0.0.1"
        assert not session.trust_env
        assert not allow_redirects
        assert timeout > 0
        service_id = unquote(parsed.path.removeprefix("/services/"))
        calls[service_id] += 1
        if isinstance(services.get(service_id), Exception):
            raise services[service_id]
        response = requests.Response()
        response.status_code = 200 if service_id in services else 404
        response._content = json.dumps(services.get(service_id)).encode()
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    return services, calls


def test_baseline(simulator, policy):
    discovery = discover()
    result = assess(discovery, policy)
    assert len(discovery["nodes"]) == 8
    assert len(discovery["edges"]) == 9
    assert discovery["evidence_gaps"] == []
    assert result["status"] == "PASS"
    assert Counter(finding["status"] for finding in result["findings"]) == {
        "PASS": 4,
        "NOT_APPLICABLE": 4,
    }


def test_indirect_violation_takes_priority_over_missing_evidence(simulator, policy):
    services, _ = simulator
    services["backup"]["region"] = "us-east-1"
    del services["log-storage"]

    result = assess(discover(), policy)
    findings = {finding["service_id"]: finding for finding in result["findings"]}
    assert result["status"] == "FAIL"
    assert findings["log-storage"]["status"] == "UNKNOWN"
    assert findings["backup"] == {
        "service_id": "backup",
        "status": "FAIL",
        "owner": "Data Protection",
        "observed_region": "us-east-1",
        "expected_regions": ["eu-west-1", "eu-central-1"],
        "dependency_path": ["gateway", "app", "primary-storage", "backup"],
        "rationale": "Storage region us-east-1 is outside the approved regions.",
        "assessment_timestamp": result["assessment_timestamp"],
    }


@pytest.mark.parametrize(
    ("unavailable", "reason"),
    [
        (None, "HTTP 404"),
        (requests.ConnectionError(), "Could not connect"),
        (requests.Timeout(), "timed out"),
    ],
)
def test_unresolved_dependency(simulator, policy, unavailable, reason):
    services, _ = simulator
    if unavailable is None:
        del services["backup"]
    else:
        services["backup"] = unavailable

    discovery = discover()
    assert {"source": "primary-storage", "target": "backup"} in discovery["edges"]
    gap, = discovery["evidence_gaps"]
    assert gap["dependency_path"] == ["gateway", "app", "primary-storage", "backup"]
    assert reason in gap["reason"]
    assert assess(discovery, policy)["status"] == "UNKNOWN"


@pytest.mark.parametrize("field", ["region", "persists_data", "data_classification", "service_id"])
def test_missing_policy_metadata(simulator, policy, field):
    services, _ = simulator
    del services["backup"][field]
    assert assess(discover(), policy)["status"] == "UNKNOWN"


def test_incomplete_links_preserve_known_edges_and_violations(simulator, policy):
    services, _ = simulator
    services["gateway"]["downstream_service_ids"].append(None)
    services["primary-storage"]["region"] = "us-east-1"
    del services["primary-storage"]["downstream_service_ids"]

    discovery = discover()
    findings = {finding["service_id"]: finding for finding in assess(discovery, policy)["findings"]}
    assert findings["gateway"]["status"] == "UNKNOWN"
    assert findings["primary-storage"]["status"] == "FAIL"
    assert "Downstream dependencies are incomplete." in findings["primary-storage"]["rationale"]


def test_new_dependency_is_discovered_and_assessed(simulator, policy):
    services, _ = simulator
    services["backup"]["downstream_service_ids"].append("new-archive")
    services["new-archive"] = {
        **services["replica"],
        "service_id": "new-archive",
        "service_name": "New Archive",
        "service_type": "archive",
        "region": "us-east-1",
    }
    result = assess(discover(), policy)
    finding = next(item for item in result["findings"] if item["service_id"] == "new-archive")
    assert finding["status"] == "FAIL"
    assert finding["dependency_path"] == ["gateway", "app", "primary-storage", "backup", "new-archive"]


def test_shared_and_duplicate_dependencies_are_fetched_once(simulator):
    services, calls = simulator
    services["worker"]["downstream_service_ids"].append("primary-storage")

    discovery = discover()
    assert calls["primary-storage"] == 1
    assert {"source": "app", "target": "primary-storage"} in discovery["edges"]
    assert discovery["edges"].count({"source": "worker", "target": "primary-storage"}) == 1


def test_circular_dependencies_are_recorded_without_revisiting_nodes(simulator, policy):
    services, calls = simulator
    services["replica"]["downstream_service_ids"].append("gateway")

    discovery = discover()
    assert {"source": "replica", "target": "gateway"} in discovery["edges"]
    assert calls == {service_id: 1 for service_id in services}
    assert assess(discovery, policy)["status"] == "PASS"


def test_unavailable_gateway_is_unknown(simulator, policy):
    services, _ = simulator
    services["gateway"] = requests.ConnectionError()

    discovery = discover()
    assert discovery["nodes"] == [
        {"service_id": "gateway", "metadata": None, "dependency_path": ["gateway"]}
    ]
    assert assess(discovery, policy)["status"] == "UNKNOWN"


def test_out_of_scope_content_and_missing_owner(simulator, policy):
    services, _ = simulator
    services["replica"]["data_classification"] = "public"
    services["replica"]["region"] = "us-east-1"
    del services["backup"]["owner"]

    discovery = discover()
    result = assess(discovery, policy)
    findings = {finding["service_id"]: finding for finding in result["findings"]}
    assert findings["replica"]["status"] == "NOT_APPLICABLE"
    assert findings["backup"]["owner"] is None
    assert result["status"] == "PASS"
