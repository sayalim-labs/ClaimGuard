import argparse
import json
from pathlib import Path

from claimguard.comparison import compare
from claimguard.history import list_history, read_snapshot, record_assessment


ROOT = Path(__file__).resolve().parents[1]
POLICY_PATH = ROOT / "policies" / "data_residency.json"


def _print_comparison(result):
    if not result["baseline_available"]:
        print("First assessment in this history. No comparison baseline.")
        return

    print(f"Comparing {result['previous_assessment_id']} -> {result['current_assessment_id']}")
    print(f"Overall status: {result['previous_overall_status']} -> {result['current_overall_status']}")
    if not result["comparable"]:
        print("Policy fingerprint changed. Regression and recovery classifications are withheld.")
    changes = result["architecture_changes"]
    for label in ("added_services", "removed_services", "added_edges", "removed_edges", "metadata_changes"):
        for change in changes[label]:
            print(f"  {label}: {change}")
    if not changes["topology_complete"]:
        print("Topology evidence is incomplete. Missing nodes or edges may still exist.")
    for change in result["applicability_changes"]:
        print(f"  Applicability: {change}")
    for gap in result["new_evidence_gaps"]:
        print(f"  New evidence gap: {gap['service_id']} ({gap['field']}). {gap['reason']}")
    for label in ("regressions", "recoveries", "unverified_services"):
        for event in result[label]:
            print(
                f"  {event['type']}: {event['service_id']} "
                f"{event['previous_status'] or 'UNOBSERVED'} -> {event['current_status']}. "
                f"{event['explanation']}"
            )


def _print_snapshot(path, snapshot):
    assessment = snapshot["assessment"]
    discovery = snapshot["discovery"]
    scenario = f" [{snapshot['scenario']}]" if "scenario" in snapshot else ""
    print(f"{assessment['claim_id']} {assessment['status']}{scenario}")
    print(
        f"Discovery: {len(discovery['nodes'])} service IDs reached, "
        f"{len(discovery['edges'])} edges, {len(discovery['evidence_gaps'])} evidence gaps"
    )
    if assessment.get("coverage_gaps"):
        print(f"Unresolved coverage gaps: {len(assessment['coverage_gaps'])}")
    for finding in assessment["findings"]:
        dependency_path = " -> ".join(finding["dependency_path"])
        print(f"  {finding['status']:14} {dependency_path}: {finding['rationale']}")
    _print_comparison(snapshot["comparison"])
    print(f"Saved assessment: {path}")


def _export(path, data):
    if path is not None:
        if path.resolve().match("assessment-*.json"):
            raise ValueError("Use a filename outside the timestamped snapshot naming pattern for exports.")
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"JSON export: {path}")


def main():
    parser = argparse.ArgumentParser(description="Run and compare local C001 assessments.")
    parser.add_argument("command", nargs="?", default="assess", choices=("assess", "history", "compare", "demo"))
    parser.add_argument("--port", type=int, default=8000, metavar="PORT")
    parser.add_argument("--history-dir", type=Path, default=ROOT / "assessment_history", metavar="DIR")
    parser.add_argument("--output", type=Path, metavar="FILE", help="Optional JSON export for assess or compare.")
    parser.add_argument("--previous", type=Path, metavar="FILE", help="Previous snapshot for compare.")
    parser.add_argument("--current", type=Path, metavar="FILE", help="Current snapshot for compare.")
    args = parser.parse_args()
    if (args.previous or args.current) and (args.command != "compare" or not (args.previous and args.current)):
        parser.error("Use --previous and --current together with compare.")
    if args.output and args.command not in {"assess", "compare"}:
        parser.error("--output is available for assess and compare.")

    try:
        if args.command == "history":
            paths = list_history(args.history_dir)
            if not paths:
                print(f"No assessments in {args.history_dir}")
            for index, path in enumerate(reversed(paths)):
                label = ("latest", "previous")[index] if index < 2 else "earlier"
                data = read_snapshot(path)["assessment"]
                print(f"{label:8} {data['assessment_timestamp']} {data['claim_id']} {data['status']} {path}")
        elif args.command == "compare":
            if args.current:
                previous, current = args.previous, args.current
            else:
                paths = list_history(args.history_dir)
                if not paths:
                    raise ValueError(f"No assessments in {args.history_dir}")
                current = paths[-1]
                previous = paths[-2] if len(paths) > 1 else None
            result = compare(read_snapshot(previous) if previous else None, read_snapshot(current))
            _print_comparison(result)
            _export(args.output, result)
        else:
            policy = read_snapshot(POLICY_PATH)
            if args.command == "demo":
                from claimguard.demo import run_demo

                for path, snapshot in run_demo(policy, args.history_dir):
                    _print_snapshot(path, snapshot)
            else:
                path, snapshot = record_assessment(args.port, policy, args.history_dir)
                _print_snapshot(path, snapshot)
                _export(args.output, snapshot)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(2, f"ClaimGuard could not complete the command: {error}\n")


if __name__ == "__main__":
    main()
