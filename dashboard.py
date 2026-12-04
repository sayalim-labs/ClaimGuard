from collections import Counter
from datetime import datetime
from html import escape
from pathlib import Path

import networkx as nx
import plotly.graph_objects as go
import streamlit as st

from claimguard.demo import run_demo
from claimguard.history import list_history, read_snapshot
from claimguard.validation import applicability


ROOT = Path(__file__).resolve().parent
POLICY_PATH = ROOT / "policies" / "data_residency.json"
HISTORY_ROOT = ROOT / "assessment_history"
STATUS_COLORS = {
    "PASS": "#43d9a0",
    "FAIL": "#ff7d8f",
    "UNKNOWN": "#ffd166",
    "NOT_APPLICABLE": "#a2b1c5",
}
BADGE_COLORS = {"PASS": "green", "FAIL": "red", "UNKNOWN": "orange"}


def _path(service_ids):
    return " → ".join(service_ids or ())


def _timestamp(snapshot):
    timestamp = datetime.fromisoformat(snapshot["assessment"]["assessment_timestamp"])
    return timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")


def _snapshot_label(snapshot):
    scenario = snapshot.get("scenario", "assessment").replace("_", " ").capitalize()
    return f"{scenario} · {snapshot['assessment']['status']} · {_timestamp(snapshot)}"


def architecture_figure(discovery, findings, selected_path=()):
    graph = nx.DiGraph()
    nodes = {node["service_id"]: node for node in discovery["nodes"]}
    graph.add_nodes_from(nodes)
    graph.add_edges_from((edge["source"], edge["target"]) for edge in discovery["edges"])
    depths = nx.single_source_shortest_path_length(graph, discovery["entry_point"])
    layers = {}
    for node, depth in depths.items():
        layers.setdefault(depth, []).append(node)
    positions = nx.multipartite_layout(graph, subset_key=layers, align="vertical")
    statuses = {finding["service_id"]: finding["status"] for finding in findings}
    highlighted_edges = set(zip(selected_path, selected_path[1:]))
    figure = go.Figure()

    for source, target in graph.edges:
        x0, y0 = positions[source]
        x1, y1 = positions[target]
        highlighted = (source, target) in highlighted_edges
        if source == target:
            figure.add_shape(
                type="circle", x0=x0 - .045, x1=x0 + .045, y0=y0, y1=y0 + .16,
                line={"color": "#7588a3", "width": 2},
            )
        else:
            figure.add_annotation(
                x=x1, y=y1, ax=x0, ay=y0, xref="x", yref="y", axref="x", ayref="y",
                text="", showarrow=True, arrowhead=3, standoff=14, startstandoff=14,
                arrowcolor="#60e6ff" if highlighted else "#7588a3",
                arrowwidth=3.5 if highlighted else 1.4,
            )

    for status, color in STATUS_COLORS.items():
        service_ids = [node for node in graph if statuses.get(node, "UNKNOWN") == status]
        if not service_ids:
            continue
        hover_text = []
        for service_id in service_ids:
            metadata = nodes[service_id]["metadata"] or {}
            persistence = metadata.get("persists_data")
            fields = {
                "Service ID": service_id,
                "Owner": metadata.get("owner"),
                "Region": metadata.get("region"),
                "Persists data": {True: "Yes", False: "No"}.get(persistence)
                if isinstance(persistence, bool) else None,
                "Classification": metadata.get("data_classification"),
                "Status": status,
            }
            name = escape(str(metadata.get("service_name") or service_id))
            details = "<br>".join(f"{label} · {escape(str(value or 'Unavailable'))}" for label, value in fields.items())
            hover_text.append(f"<b>{name}</b><br>{details}")
        figure.add_scatter(
            x=[positions[node][0] for node in service_ids],
            y=[positions[node][1] for node in service_ids],
            mode="markers+text",
            name=status.replace("_", " "),
            text=[escape(node) for node in service_ids],
            textposition="bottom center",
            hovertext=hover_text,
            hovertemplate="%{hovertext}<extra></extra>",
            marker={
                "color": color,
                "size": 22,
                "line": {
                    "color": ["#bdf5ff" if node in selected_path else "#15253a" for node in service_ids],
                    "width": [4 if node in selected_path else 2 for node in service_ids],
                },
            },
        )

    figure.update_layout(
        height=460, margin={"l": 14, "r": 14, "b": 12, "t": 48},
        xaxis={"visible": False, "range": [-1.28, 1.28]},
        yaxis={"visible": False, "range": [-1.25, 1.25]},
        legend={"orientation": "h", "y": 1.06},
        hoverlabel={"align": "left"},
        dragmode="pan",
    )
    return figure


def _overview(snapshot):
    assessment = snapshot["assessment"]
    discovery = snapshot["discovery"]
    status = assessment["status"]
    counts = Counter(finding["status"] for finding in assessment["findings"])
    applicable = sum(
        applicability(node["metadata"], snapshot["policy"]) is True for node in discovery["nodes"]
    )
    with st.container(border=True):
        summary, metadata = st.columns([3, 2])
        with summary:
            st.badge(status, color=BADGE_COLORS[status])
            st.subheader(f"{assessment['claim_id']} · Data residency")
            st.write(assessment["claim_description"])
        with metadata:
            st.caption(f"ASSESSED AT · {_timestamp(snapshot)}")
            st.caption("POLICY FINGERPRINT · SHA-256")
            st.code(snapshot["policy_fingerprint"], language=None, wrap_lines=True)

    metrics = (
        ("Services reached", len(discovery["nodes"])),
        ("Dependency edges", len(discovery["edges"])),
        ("Evidence gaps", len(discovery["evidence_gaps"])),
        ("Applicable services", applicable),
        ("Violations", counts["FAIL"]),
        ("Unknown findings", counts["UNKNOWN"]),
    )
    for column, (label, value) in zip(st.columns(len(metrics)), metrics):
        column.metric(label, value, border=True)

    unverified = snapshot["comparison"].get("unverified_services", [])
    if unverified:
        st.warning(
            f"Limited coverage · {len(unverified)} previously assessed service(s) are unverified. "
            "See Assurance evidence for the outstanding coverage gaps."
        )


def _timeline(history, selected):
    dates = [snapshot["assessment"]["assessment_timestamp"] for snapshot in history]
    values = [snapshot["assessment"]["status"] for snapshot in history]
    figure = go.Figure(go.Scatter(
        x=dates, y=values, mode="lines+markers",
        text=[_snapshot_label(snapshot) for snapshot in history],
        line={"color": "#7588a3", "width": 1.5},
        marker={
            "color": [STATUS_COLORS[status] for status in values],
            "size": [15 if snapshot is selected else 9 for snapshot in history],
        },
        hovertemplate="%{text}<extra></extra>",
    ))
    figure.update_layout(
        height=225, margin={"t": 15, "b": 30, "l": 15, "r": 15},
        yaxis={"categoryorder": "array", "categoryarray": ["FAIL", "UNKNOWN", "PASS"]},
        xaxis={"type": "date", "title": "Assessment time (UTC)"},
    )
    st.plotly_chart(figure, config={"displaylogo": False})


def _table(rows):
    if rows:
        st.dataframe(rows, hide_index=True)


def _event_rows(events):
    return [
        {
            "Commitment": event["claim_id"],
            "Service": event["service_id"],
            "Owner": event["owner"],
            "Previous status": event["previous_status"],
            "Current status": event["current_status"],
            "Previous values": _event_values(event["previous_value"]),
            "Current values": _event_values(event["current_value"]),
            "Dependency path": _path(event["dependency_path"]),
            "Explanation": event["explanation"],
        }
        for event in events
    ]


def _event_values(values):
    if values is None:
        return "Unavailable"
    return " · ".join(
        f"{field.replace('_', ' ')}: {value if value is not None else 'unavailable'}"
        for field, value in values.items()
    )


def _gap_rows(gaps):
    return [
        {"Service": gap["service_id"], "Missing field": gap["field"],
         "Reason": gap["reason"], "Dependency path": _path(gap["dependency_path"])}
        for gap in gaps
    ]


def _changes(snapshot, history):
    st.subheader("Assessment timeline")
    _timeline(history, snapshot)
    comparison = snapshot["comparison"]
    if not comparison["baseline_available"]:
        st.info("First assessment in this history. There is no previous snapshot to compare.")
        return
    before, after = st.columns(2)
    before.metric("Previous assurance status", comparison["previous_overall_status"], border=True)
    after.metric("Selected assurance status", comparison["current_overall_status"], border=True)
    if not comparison["comparable"]:
        st.warning("Policy fingerprint changed. Regression and recovery classifications are withheld.")
    regressions = comparison["regressions"]
    sections = (
        ("Compliance regressions", [event for event in regressions if event["type"] == "policy_violation"]),
        ("Evidence degradation", [event for event in regressions if event["type"] == "evidence_degradation"]),
        ("Verified recovery", comparison["recoveries"]),
    )
    for label, events in sections:
        st.markdown(f"**{label} · {len(events)}**")
        _table(_event_rows(events))

    if comparison["new_evidence_gaps"]:
        st.markdown("**New evidence gaps**")
        _table(_gap_rows(comparison["new_evidence_gaps"]))

    changes = comparison["architecture_changes"]
    if not changes["topology_complete"]:
        st.warning("Topology evidence is incomplete. Missing services or edges may still exist.")
    with st.expander("Architecture and applicability changes", expanded=True):
        labels = {
            "added_services": "Services added",
            "removed_services": "Services no longer reached",
            "added_edges": "Edges added",
            "removed_edges": "Edges no longer observed",
            "metadata_changes": "Metadata changes",
        }
        for key, label in labels.items():
            if changes[key]:
                st.markdown(f"**{label}**")
                _table([{"Service": value} for value in changes[key]] if key.endswith("_services") else changes[key])
        scope_changes = comparison["applicability_changes"]
        if scope_changes:
            st.markdown("**Policy applicability changes**")
            _table(scope_changes)
        elif not any(changes[key] for key in labels):
            st.caption("No architecture or applicability changes observed.")


def _evidence(path, snapshot):
    st.subheader("Per-service findings")
    _table([
        {
            "Service": finding["service_id"],
            "Status": finding["status"],
            "Owner": finding["owner"],
            "Observed region": finding["observed_region"],
            "Approved regions": ", ".join(finding["expected_regions"]),
            "Dependency path": _path(finding["dependency_path"]),
            "Rationale": finding["rationale"],
        }
        for finding in snapshot["assessment"]["findings"]
    ])
    gaps = snapshot["discovery"]["evidence_gaps"]
    st.subheader(f"Evidence gaps · {len(gaps)}")
    _table(_gap_rows(gaps))
    unverified = snapshot["comparison"].get("unverified_services", [])
    st.subheader(f"Unverified services · {len(unverified)}")
    _table(_event_rows(unverified))
    st.download_button("Download assessment JSON", data=path.read_bytes(), file_name=path.name, mime="application/json")
    with st.expander("Inspect structured JSON"):
        st.json(snapshot, expanded=False)


def main(history_root=HISTORY_ROOT):
    st.set_page_config(page_title="ClaimGuard | Assurance", page_icon="🛡️", layout="wide")
    st.title("ClaimGuard")
    st.caption("Customer commitment assurance · Local prototype using synthetic service metadata only. "
               "Unsuitable for production compliance decisions.")

    with st.sidebar:
        st.header("Assessment workspace")
        if st.button("Run four-scenario demo", type="primary", width="stretch"):
            try:
                with st.spinner("Running assessments against temporary localhost simulators…"):
                    runs = list(run_demo(read_snapshot(POLICY_PATH), history_root))
                st.session_state["history_directory"] = runs[0][0].parent
                st.session_state["demo_complete"] = True
            except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
                st.error(f"Demo could not finish. {error}")
        if st.session_state.pop("demo_complete", False):
            st.success("Four assessments saved.")
        candidates = [history_root, *sorted(
            history_root.glob("demo-*"), key=lambda directory: directory.stat().st_mtime, reverse=True
        )]
        directories = [directory for directory in candidates if list_history(directory)]
        if directories:
            directory = st.selectbox(
                "History source", directories, key="history_directory",
                format_func=lambda value: "CLI assessments" if value == history_root else value.name,
            )
            paths = list_history(directory)
            try:
                snapshots = {path: read_snapshot(path) for path in paths}
            except (OSError, ValueError) as error:
                st.error(f"Unable to read assessment history. {error}")
                return
            selected = st.selectbox(
                "Assessment", list(reversed(paths)), key=f"snapshot-{directory}",
                format_func=lambda path: _snapshot_label(snapshots[path]),
            )
            snapshot = snapshots[selected]
            st.caption(f"Assessment ID · {snapshot['assessment_id']}")
        else:
            st.info("Run the demo to create assessment history.")

    if not directories:
        policy = read_snapshot(POLICY_PATH)
        st.subheader(f"{policy['claim_id']} · Data residency")
        st.write(policy["claim_description"])
        st.info("No saved assessments yet. Run the demo to explore baseline, regression, evidence gap, and recovery.")
        return

    _overview(snapshot)
    architecture, changes, evidence = st.tabs(["Architecture", "Changes & timeline", "Assurance evidence"])
    with architecture:
        st.subheader("Discovered dependencies")
        findings = snapshot["assessment"]["findings"]
        violations = {finding["service_id"]: finding for finding in findings if finding["status"] == "FAIL"}
        selected_violation = st.selectbox("Highlight violation path", list(violations), index=0,
                                          key=f"violation-{selected}") if violations else None
        path = violations[selected_violation]["dependency_path"] if selected_violation else []
        if path:
            st.caption(_path(path))
        st.plotly_chart(
            architecture_figure(snapshot["discovery"], findings, path),
            config={"displaylogo": False, "scrollZoom": True},
        )
    with changes:
        _changes(snapshot, list(snapshots.values()))
    with evidence:
        _evidence(selected, snapshot)


if __name__ == "__main__":
    main()
