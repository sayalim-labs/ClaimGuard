from collections import deque
from urllib.parse import quote

import networkx as nx
import requests


TEXT_FIELDS = ("service_id", "service_name", "owner", "service_type", "region", "data_classification")


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def is_service_id(value):
    # A service ID has to fit into one path segment of the existing API.
    return is_text(value) and "/" not in value and value not in {".", ".."}


def _fetch_metadata(session, url, service_id):
    try:
        response = session.get(url, timeout=3, allow_redirects=False)
    except requests.Timeout:
        return None, "Request timed out."
    except requests.ConnectionError:
        return None, "Could not connect to the simulator."
    except requests.RequestException as error:
        return None, f"Request failed ({type(error).__name__})."

    if response.status_code != 200:
        return None, f"Simulator returned HTTP {response.status_code}."
    try:
        metadata = response.json()
    except ValueError:
        return None, "Simulator response was invalid JSON."
    if not isinstance(metadata, dict):
        return None, "Simulator response was not a metadata object."
    if metadata.get("service_id") != service_id:
        return None, "Response service_id was missing or did not match the requested service."
    return metadata, None


def discover(port=8000):
    """Follow the simulator's links and serialize the graph and evidence gaps."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Port must be an integer from 1 to 65535.")

    gateway = "gateway"
    graph = nx.DiGraph()
    graph.add_node(gateway)
    pending = deque([gateway])
    gaps = []

    with requests.Session() as session:
        # Ignore environment proxy settings so traffic stays on the loopback interface.
        session.trust_env = False
        while pending:
            service_id = pending.popleft()
            url = f"http://127.0.0.1:{port}/services/{quote(service_id, safe='')}"
            metadata, error = _fetch_metadata(session, url, service_id)
            graph.nodes[service_id]["metadata"] = metadata
            if error:
                gaps.append({"service_id": service_id, "field": "metadata", "reason": error})
                continue

            missing_fields = [field for field in TEXT_FIELDS if not is_text(metadata.get(field))]
            if not isinstance(metadata.get("persists_data"), bool):
                missing_fields.append("persists_data")

            downstream = metadata.get("downstream_service_ids")
            if not isinstance(downstream, list):
                missing_fields.append("downstream_service_ids")
                downstream = []
            elif any(not is_service_id(child) for child in downstream):
                missing_fields.append("downstream_service_ids")

            for field in missing_fields:
                gaps.append({
                    "service_id": service_id,
                    "field": field,
                    "reason": f"Missing or invalid {field}.",
                })
            for child in downstream:
                if is_service_id(child):
                    # Adding a node when we queue it makes a second visit unnecessary.
                    if child not in graph:
                        pending.append(child)
                    graph.add_edge(service_id, child)

    paths = nx.single_source_shortest_path(graph, gateway)
    return {
        "entry_point": gateway,
        "nodes": [
            {"service_id": service_id, "metadata": metadata, "dependency_path": paths[service_id]}
            for service_id, metadata in graph.nodes(data="metadata")
        ],
        "edges": [{"source": source, "target": target} for source, target in graph.edges],
        "evidence_gaps": [
            {**gap, "dependency_path": paths[gap["service_id"]]} for gap in gaps
        ],
    }
