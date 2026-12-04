from streamlit.testing.v1 import AppTest

from claimguard.demo import _serve
from claimguard.history import list_history, read_snapshot, record_assessment
from dashboard import POLICY_PATH, architecture_figure
from simulator.main import CONFIG_PATH


def _dashboard(history):
    return AppTest.from_string(
        "from pathlib import Path\n"
        "from dashboard import main\n"
        f"main(Path({str(history)!r}))\n",
        default_timeout=20,
    )


def _selectbox(ui, label):
    return next(widget for widget in ui.selectbox if widget.label == label)


def test_dashboard_demo_runs_real_assessments_and_switches_evidence(tmp_path):
    ui = _dashboard(tmp_path).run()
    assert not ui.exception
    assert any("No saved assessments" in message.value for message in ui.info)

    ui.button[0].click().run()
    assert not ui.exception
    directory, = tmp_path.glob("demo-*")
    paths = list_history(directory)
    snapshots = [read_snapshot(path) for path in paths]
    assert [item["assessment"]["status"] for item in snapshots] == ["PASS", "FAIL", "UNKNOWN", "PASS"]
    assert len(ui.get("plotly_chart")) == 2
    assert len(ui.get("download_button")) == 1
    assert _selectbox(ui, "Assessment").value == paths[-1]
    assert any("Verified recovery · 1" in item.value for item in ui.markdown)

    _selectbox(ui, "Assessment").set_value(paths[1]).run()
    assert not ui.exception
    assert _selectbox(ui, "Highlight violation path").value == "backup"
    assert any("Compliance regressions · 1" in item.value for item in ui.markdown)
    assert any(metric.label == "Violations" and metric.value == "1" for metric in ui.metric)

    regression = snapshots[1]
    assessment = regression["assessment"]
    finding = next(item for item in assessment["findings"] if item["status"] == "FAIL")
    figure = architecture_figure(regression["discovery"], assessment["findings"], finding["dependency_path"])
    assert sum(len(trace.x) for trace in figure.data) == len(regression["discovery"]["nodes"])
    assert len(figure.layout.annotations) == len(regression["discovery"]["edges"])
    assert sum(arrow.arrowwidth == 3.5 for arrow in figure.layout.annotations) == len(finding["dependency_path"]) - 1
    assert "Data Protection" in next(trace for trace in figure.data if trace.name == "FAIL").hovertext[0]

    _selectbox(ui, "Assessment").set_value(paths[2]).run()
    assert not ui.exception
    assert any("Evidence degradation · 1" in item.value for item in ui.markdown)
    assert any(metric.label == "Evidence gaps" and metric.value == "1" for metric in ui.metric)
    assert any("Evidence gaps · 1" == heading.value for heading in ui.subheader)

    _selectbox(ui, "Assessment").set_value(paths[0]).run()
    assert not ui.exception
    assert any("First assessment in this history" in message.value for message in ui.info)


def test_overall_unknown_has_a_visible_warning_when_coverage_is_unverified(tmp_path):
    policy = read_snapshot(POLICY_PATH)
    records = read_snapshot(CONFIG_PATH)
    with _serve(records) as port:
        record_assessment(port, policy, tmp_path)

    for record in records:
        if "backup" in record["downstream_service_ids"]:
            record["downstream_service_ids"].remove("backup")
    with _serve(records) as port:
        _, snapshot = record_assessment(port, policy, tmp_path)
    assert snapshot["assessment"]["status"] == "UNKNOWN"
    assert snapshot["comparison"]["unverified_services"][0]["service_id"] == "backup"

    ui = _dashboard(tmp_path).run()
    assert not ui.exception
    assert any("Limited coverage" in message.value for message in ui.warning)
    assert any(message.value == ":orange-badge[UNKNOWN]" for message in ui.markdown)
    assert any(heading.value == "Unverified services · 1" for heading in ui.subheader)
