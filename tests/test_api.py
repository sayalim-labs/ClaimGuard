import socket
import threading
import time

import pytest
import requests
import uvicorn

from simulator.main import app


@pytest.fixture(scope="module")
def base_url():
    # Let the operating system choose an unused localhost port.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and thread.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert server.started, "Test server did not start"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)


def test_health(base_url):
    response = requests.get(f"{base_url}/health", timeout=5)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_gateway_metadata(base_url):
    response = requests.get(f"{base_url}/services/gateway", timeout=5)
    assert response.status_code == 200
    assert response.json() == {
        "service_id": "gateway",
        "service_name": "API Gateway",
        "owner": "Edge Platform",
        "service_type": "api_gateway",
        "region": "eu-west-1",
        "data_classification": "customer_content",
        "persists_data": False,
        "downstream_service_ids": ["app"],
    }


def test_storage_metadata(base_url):
    response = requests.get(f"{base_url}/services/replica", timeout=5)
    assert response.status_code == 200
    service = response.json()
    assert service["service_id"] == "replica"
    assert service["persists_data"] is True
    assert service["downstream_service_ids"] == []


def test_unknown_service(base_url):
    response = requests.get(f"{base_url}/services/unknown", timeout=5)
    assert response.status_code == 404
    assert response.json() == {"detail": "Service not found"}
