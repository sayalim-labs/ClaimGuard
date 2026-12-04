import socket
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import mkdtemp
from threading import Thread

import uvicorn

from claimguard.history import read_snapshot, record_assessment
from simulator.main import CONFIG_PATH, create_app


@contextmanager
def _serve(records):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(create_app(records), log_level="warning"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 5
            while not server.started and worker.is_alive() and time.monotonic() < deadline:
                time.sleep(0.01)
            if not server.started:
                raise ValueError("The temporary simulator did not start.")
            yield port
        finally:
            server.should_exit = True
            worker.join(timeout=5)


def run_demo(policy, history_root):
    baseline = read_snapshot(CONFIG_PATH)
    if not any(record["service_id"] == "backup" for record in baseline):
        raise ValueError("The demo requires the baseline backup service.")
    regression = [
        {**record, "region": "us-east-1"} if record["service_id"] == "backup" else record
        for record in baseline
    ]
    # Its upstream still points to backup, so HTTP discovery records an explicit 404 gap.
    evidence_gap = [record for record in baseline if record["service_id"] != "backup"]
    scenarios = (
        ("baseline", baseline),
        ("regression", regression),
        ("evidence_gap", evidence_gap),
        ("recovery", baseline),
    )
    history_root.mkdir(parents=True, exist_ok=True)
    directory = Path(mkdtemp(prefix="demo-", dir=history_root))
    for name, records in scenarios:
        with _serve(records) as port:
            yield record_assessment(port, policy, directory, scenario=name)
