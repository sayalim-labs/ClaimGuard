# ClaimGuard: Customer Commitment Assurance Engine

## Project overview

ClaimGuard evaluates customer commitments against service metadata and records how the supporting evidence changes between assessments. The modeled commitment, **C001**, requires eligible customer content to be stored exclusively in `eu-west-1` and `eu-central-1`.

## Problem statement

Substantiating a customer commitment at launch leaves an ongoing question: does the evidence still support it after the architecture changes? A primary database can stay in an approved region while a replica, backup, or persistent log store moves elsewhere. ClaimGuard aims to reduce manual evidence collection and help assurance teams identify the affected service, owner, and dependency path before involving engineering in an investigation.

## Solution

ClaimGuard starts at the simulator's gateway API and follows downstream service IDs. It fetches each reachable service once, records observed connections, and continues along known paths when evidence is missing. It evaluates those observations against a JSON policy and saves the assessment for comparison with future runs.

The comparison identifies architecture changes, compliance regressions, evidence degradation, and verified recovery. The CLI and dashboard expose the findings, owners, observed regions, and dependency paths. The dashboard also provides the assessment timeline, graph, and original JSON download.

## Technical architecture

```mermaid
%%{init: {"htmlLabels": false, "flowchart": {"htmlLabels": false, "padding": 18, "nodeSpacing": 22, "rankSpacing": 28}}}%%
flowchart TB
    subgraph Source["Evidence source"]
        direction LR
        Config["Synthetic config"] --> API["FastAPI simulator"]
    end

    subgraph Orchestration["On-demand orchestration"]
        direction LR
        Demo["Demo runner<br/>Temporary simulators"] --> Runner["Assessment runner"]
    end

    subgraph Discovery["Architectural discovery"]
        direction LR
        HTTP["HTTP discovery"] --> Graph["NetworkX graph<br/>Discovery gaps"]
    end

    subgraph Assurance["Assurance engine"]
        direction LR
        Policy["JSON policy"] --> Validate["C001 validation"] --> Coverage["Carry forward<br/>coverage gaps"]
    end

    subgraph Evidence["Historical evidence"]
        direction LR
        Compare["Snapshot comparison"] --> History[("Local JSON history")]
    end

    subgraph Consumers["Consumer interface"]
        direction LR
        CLI["ClaimGuard CLI"]
        UI["Streamlit dashboard"] --> Plotly["Plotly graph"]
    end

    Source -->|HTTP metadata| Discovery
    Orchestration -.-> Discovery
    Discovery -->|Observed graph| Assurance
    Assurance -->|Status and findings| Evidence
    Evidence -->|Snapshots| Consumers

    classDef source fill:#dcefe7,stroke:#588675,color:#142f27
    classDef orchestration fill:#e9edf2,stroke:#778699,color:#243247
    classDef discovery fill:#dcecf7,stroke:#597f9e,color:#172e43
    classDef assurance fill:#e8e3f5,stroke:#8170a1,color:#302448
    classDef evidence fill:#f4ead7,stroke:#97815b,color:#3d301b
    classDef consumers fill:#e1ebf1,stroke:#607d91,color:#1a3140

    class Config,API source
    class Demo,Runner orchestration
    class HTTP,Graph discovery
    class Policy,Validate,Coverage assurance
    class Compare,History evidence
    class CLI,UI,Plotly consumers

    style Source fill:transparent,stroke:#588675
    style Orchestration fill:transparent,stroke:#778699
    style Discovery fill:transparent,stroke:#597f9e
    style Assurance fill:transparent,stroke:#8170a1
    style Evidence fill:transparent,stroke:#97815b
    style Consumers fill:transparent,stroke:#607d91
```

- `simulator/services.json` defines eight synthetic components served by one FastAPI process. Each component lists downstream IDs. The primary store, replica, backup, and persistent log store start in approved regions. The scenario assumes persistent logs may contain eligible customer content.
- `simulator/main.py` loads the records at startup and uses Pydantic to define the API response fields and types. Discovery starts at `/services/gateway` and records metadata, all observed directed edges, and one shortest gateway path per service. Discovery gaps include the reason and path.
- `policies/data_residency.json` defines C001, the approved regions, applicable classification, and storage scope. In the simulator, `customer_content` represents eligible customer content.
- Each snapshot in `assessment_history/` includes a unique ID, UTC timestamp, policy and SHA-256 fingerprint, graph, findings, coverage gaps, and comparison. The first snapshot records that no comparison baseline exists. The dashboard places graph nodes by distance from the gateway, highlights the saved dependency path, and shows a coverage warning for unverified services.

## Four-scenario demonstration

The demo starts a temporary localhost simulator for each scenario using the same HTTP discovery and policy validation as a regular assessment. Each run creates a fresh `demo-*` directory under `assessment_history/` and prints its snapshot paths. The original service configuration and any simulator running on port 8000 are left intact.

| Scenario | Evidence observed | C001 result |
|---|---|---|
| Baseline | Original topology and approved EU storage regions | **PASS** |
| Regression | Indirect backup reports `us-east-1` | **FAIL** |
| Evidence gap | Backup dependency remains visible and its endpoint returns HTTP 404 | **UNKNOWN** |
| Recovery | Restored backup metadata confirms an approved EU region | **PASS** |

The red boxes in the screenshots are manually added annotations. The dashboard does not draw them.

### Baseline · PASS

![Architecture tab showing the passing baseline and discovered dependency graph](docs/screenshots/01-baseline.png)

*Architecture tab with eight services, nine dependency edges, and zero evidence gaps.* **Takeaway.** All four in-scope stores report approved regions.

### Regression · FAIL

![Architecture tab highlighting the gateway-to-backup path and backup metadata in us-east-1](docs/screenshots/02-regression.png)

*Architecture tab with the gateway-to-backup path highlighted and the backup service metadata visible.* **Takeaway.** The indirect backup reports `us-east-1`, so C001 fails even though the primary store remains in an approved region.

### Evidence gap · UNKNOWN

![Assurance evidence tab showing missing backup metadata and an unresolved coverage gap](docs/screenshots/03-evidence-gap.png)

*Assurance evidence tab showing the backup endpoint's HTTP 404 and the corresponding unverified service.* **Takeaway.** Losing access to the backup metadata leaves a coverage gap that persists until the service can be evaluated again.

### Recovery · PASS

![Changes and timeline tab showing assessment history and verified backup recovery](docs/screenshots/04-recovery.png)

*Changes & timeline tab showing the four assessments and the backup's verified recovery.* **Takeaway.** Fresh evidence confirms the backup is in `eu-central-1`, clearing the gap and restoring C001 to `PASS`.

## Key assurance design decisions

1. **Separate architecture discovery from control applicability.** C001 applies to services that persist data and match the policy's classification, including newly discovered storage types. An approved region yields `PASS`, an unapproved region yields `FAIL`, and an out-of-scope service yields `NOT_APPLICABLE`. An applicability value of `null` means scope could not be determined.
2. **Separate configuration drift from compliance regression.** The comparison records services, edges, region, classification, and persistence changes. A move between approved regions can remain compliant. A missing edge is confirmed only when its source's downstream list is available and complete. A changed policy fingerprint preserves observed differences and both overall statuses while withholding regression and recovery labels. The fingerprint ignores JSON whitespace and object key order.
3. **Treat missing evidence as uncertainty.** Gaps that prevent a scope or region decision or leave downstream dependencies unresolved lead to `UNKNOWN` unless a known violation warrants `FAIL`. Missing ownership is recorded separately because it does not affect residency. A transition from `PASS` or `FAIL` to `UNKNOWN` represents evidence degradation.
4. **Preserve historical coverage gaps.** A previously applicable service that disappears or can no longer be evaluated remains in `assessment.coverage_gaps` and the comparison's unverified-services list. The gap survives repeated absence. Keep using the same history directory for continuity. New assessments reconstruct open gaps from available older snapshots, and archived snapshots retain their original results.
5. **Require fresh compliant evidence for verified recovery.** Recovery requires a current `PASS` for the same service. A broken link, unreachable endpoint, or newly reported out-of-scope classification for a service with an open gap cannot establish decommissioning or resolve the gap. A fresh evaluation can close the coverage gap while a known violation still yields `FAIL`.
6. **Apply one effective assurance status.** The engine applies `FAIL` before `UNKNOWN` before `PASS`, including historical coverage gaps, before saving the snapshot. The CLI, JSON, comparison, and dashboard use that effective status.

## Technology stack

| Technology | Purpose |
|---|---|
| Python 3.12 | Assessment engine, CLI, simulator, and dashboard |
| FastAPI and Uvicorn | Read-only metadata API and local HTTP server |
| Pydantic | Service metadata response schema |
| Requests | HTTP discovery against the localhost simulator |
| NetworkX | Directed dependency graph, shortest paths, and graph layout |
| Streamlit and Plotly | Dashboard, interactive architecture graph, and assessment timeline |
| JSON | Policy, simulator fixtures, and timestamped assessment evidence |
| pytest and Streamlit AppTest | API, assessment, regression, coverage, and dashboard workflow tests |

## Quick start

Run these commands from the repository root using Python 3.12. Skip environment creation if `.venv` already exists.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m streamlit run dashboard.py --server.address 127.0.0.1 --server.port 8501 --server.headless true
```

Open [ClaimGuard on localhost](http://127.0.0.1:8501) and click **Run four-scenario demo**. No separate Uvicorn command is needed for the demo. Use **History source** to switch between CLI history and demo runs, then choose an **Assessment**.

1. Select **Regression** and open **Architecture**. Hover over a node for its metadata and use the violation selector to highlight its dependency path.
2. Open **Changes & timeline** to compare the selected run with its predecessor. Select **Evidence gap** or **Recovery** to inspect the corresponding findings.
3. Open **Assurance evidence** to review per-service findings, evidence gaps, unverified services, and downloadable JSON.

Run the same demonstration from the CLI:

```sh
.venv/bin/python -m claimguard demo
```

### Run individual assessments

Start the simulator in one terminal:

```sh
.venv/bin/python -m uvicorn simulator.main:app --host 127.0.0.1 --port 8000
```

Then assess and inspect history from a second terminal:

```sh
.venv/bin/python -m claimguard assess
.venv/bin/python -m claimguard history
.venv/bin/python -m claimguard compare --output comparison.json
```

Run another assessment to produce a comparison. With one snapshot, `compare` reports that no baseline is available. Use `--history-dir DIR` to select a history, including a demo run, or use `compare --previous OLD_FILE --current NEW_FILE` to compare two snapshots directly. For example, comparing the demo's baseline and evidence-gap files shows `PASS → UNKNOWN`.

Use `assess --port PORT` for another localhost port and `assess --output assessment.json` for an optional snapshot copy. Reusing an export path replaces the export. A completed assessment exits successfully for any assurance status. Read the report status to determine the result.

### Inspect the simulator API

```sh
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/services/gateway
curl http://127.0.0.1:8000/services/primary-storage
curl -i http://127.0.0.1:8000/services/unknown
```

These URLs also work in a browser. Follow `downstream_service_ids` from the gateway to explore the graph. The unknown service returns HTTP 404. To simulate an architecture change manually, edit `simulator/services.json` and restart the simulator.

## Verification

The full suite passed **35 tests** on Python 3.12.10. The localhost demo produced **PASS → FAIL → UNKNOWN → PASS**. The dashboard and its health endpoint returned HTTP 200, and launching Streamlit without an address flag was verified to bind only to `127.0.0.1`.

```sh
.venv/bin/python -m pytest
```

Tests cover API health and metadata responses, unknown services, assessment history, regression, coverage persistence, status precedence, and recovery. The dashboard workflow tests exercise the demo button, snapshot selection, violation path highlighting, and the `UNKNOWN` status with unverified coverage. Tests use temporary localhost servers or synthetic responses and discovery evidence, with test snapshots written to pytest's temporary directory.

## Security and privacy by design

- The simulator uses synthetic metadata, stores no customer payloads, and makes no cloud or external API calls.
- The documented launches and demo bind to localhost. Streamlit defaults to `127.0.0.1` with usage reporting disabled. The dashboard has no user authentication and is intended for local use.
- Git excludes default assessment history and exports, the local virtual environment, caches, and common secret files. Use the ignored history directory for custom evidence outputs you intend to keep local.

## Limitations and future enhancements

ClaimGuard assesses dependencies reachable from the configured gateway and carries forward known historical coverage gaps. It relies on simulator-reported metadata. Regions are JSON labels, and the prototype has no independent evidence of decommissioning or removal from scope.

Discovery makes sequential requests with a three-second timeout and no retries. The graph retains all observed links and reports one shortest path per service. Edges can overlap in dense graphs. Run assessments sequentially within a history directory and keep distinct simulator environments in separate histories.

Continuous assurance is the design objective. The current CLI and dashboard run assessments on demand. Scheduled monitoring, production evidence integrations, and tamper-resistant evidence storage are future enhancements. Current evidence is local, editable JSON with no signing or retention automation. The prototype is unsuitable for production compliance decisions.

## Development methodology

ClaimGuard is an AI-assisted, locally executed customer commitment assurance prototype that runs on demand against synthetic service metadata.
