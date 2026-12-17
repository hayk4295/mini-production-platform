"""Run a local, synthetic incident drill with real loopback health checks."""

import argparse
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import sys
from threading import Thread

MODES = {"healthy", "unready", "broken_order", "no_sample"}
ROUTES = ("/health/live", "/health/ready", "/orders/demo")
MAX_TICKS = 120
RECEIPT = {"order_id": "demo-100", "state": "accepted", "total_cents": 1250}


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate field: {key}")
        result[key] = value
    return result


def read_scenario(path):
    with path.open("rb") as source:
        raw = source.read(16_385)
    if len(raw) > 16_384:
        raise ValueError("scenario exceeds 16 KiB")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid scenario encoding or nesting") from exc
    if not isinstance(document, dict) or set(document) != {"open_after", "recover_after", "phases"}:
        raise ValueError("expected open_after, recover_after, and phases")
    for name in ("open_after", "recover_after"):
        if type(document[name]) is not int or not 1 <= document[name] <= MAX_TICKS:
            raise ValueError(f"{name} must be an integer in 1..{MAX_TICKS}")
    phases = document["phases"]
    if not isinstance(phases, list) or not 1 <= len(phases) <= MAX_TICKS:
        raise ValueError("phases must be a nonempty list")
    ticks = []
    for phase in phases:
        if not isinstance(phase, dict) or set(phase) != {"mode", "ticks"}:
            raise ValueError("each phase requires exactly mode and ticks")
        mode, count = phase["mode"], phase["ticks"]
        if not isinstance(mode, str) or mode not in MODES:
            raise ValueError("unknown phase mode")
        if type(count) is not int or not 1 <= count <= MAX_TICKS - len(ticks):
            raise ValueError(f"total ticks must stay within 1..{MAX_TICKS}")
        ticks.extend([mode] * count)
    return document["open_after"], document["recover_after"], ticks


@dataclass(frozen=True)
class Observation:
    statuses: tuple = (None, None, None)
    valid_receipt: bool | None = None

    @property
    def outcome(self):
        if None in self.statuses:
            return "unknown"
        live, ready, order = self.statuses
        if live != 200:
            return "liveness_failed"
        if ready != 200:
            return "not_ready"
        if order != 200 or self.valid_receipt is not True:
            return "order_failed"
        return "healthy"


def request(port, path):
    connection = HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read(1024)
    except (OSError, HTTPException):
        return None, b""
    finally:
        connection.close()


def probe(port):
    checks = [request(port, route) for route in ROUTES]
    try:
        receipt = json.loads(checks[-1][1])
        receipt_matches = (
            isinstance(receipt, dict)
            and receipt == RECEIPT
            and type(receipt["total_cents"]) is int
        )
    except (ValueError, UnicodeError):
        receipt_matches = False
    return Observation(tuple(status for status, _ in checks), receipt_matches)


class MockPlatform(HTTPServer):
    """The caller and server share state only between completed observations."""

    mode = "healthy"


class OrderService(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_GET(self):
        mode = self.server.mode
        if self.path == "/health/live":
            status, body = 200, {"live": True}
        elif self.path == "/health/ready":
            ready = mode != "unready"
            status, body = (200 if ready else 503), {"ready": ready}
        elif self.path == "/orders/demo":
            if mode == "unready":
                status, body = 503, {"error": "not ready"}
            elif mode == "broken_order":
                # A nominal HTTP success can still fail the client contract.
                status, body = 200, {**RECEIPT, "total_cents": 0}
            else:
                status, body = 200, RECEIPT
        else:
            status, body = 404, {"error": "not found"}
        data = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@dataclass
class IncidentJournal:
    open_after: int
    recover_after: int
    failures: int = 0
    recoveries: int = 0
    active_id: int | None = None
    last_id: int = 0
    events: list = field(default_factory=list)

    def record(self, tick, outcome):
        if outcome == "unknown":
            self.failures = self.recoveries = 0
            return
        if outcome == "healthy":
            self.failures = 0
            if self.active_id is None:
                return
            self.recoveries += 1
            if self.recoveries == self.recover_after:
                self.events.append({"tick": tick, "event": "resolved", "id": self.active_id})
                self.active_id, self.recoveries = None, 0
            return
        self.recoveries = 0
        if self.active_id is not None:
            return
        self.failures += 1
        if self.failures == self.open_after:
            self.last_id += 1
            self.active_id = self.last_id
            self.events.append(
                {"tick": tick, "event": "opened", "id": self.active_id, "signal": outcome}
            )


def run_drill(open_after, recover_after, modes):
    journal = IncidentJournal(open_after, recover_after)
    observations = []
    with MockPlatform(("127.0.0.1", 0), OrderService) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        try:
            for tick, mode in enumerate(modes, 1):
                server.mode = mode
                sample = Observation() if mode == "no_sample" else probe(server.server_port)
                journal.record(tick, sample.outcome)
                observations.append({
                    "tick": tick, "mode": mode,
                    "live_status": sample.statuses[0], "ready_status": sample.statuses[1],
                    "order_status": sample.statuses[2], "valid_receipt": sample.valid_receipt,
                    "outcome": sample.outcome,
                })
        finally:
            server.shutdown()
            worker.join()
    return {
        "observations": observations, "events": journal.events,
        "sampled_ticks": sum(o["outcome"] != "unknown" for o in observations),
        "total_ticks": len(observations),
        "final_outcome": observations[-1]["outcome"], "open_incident_id": journal.active_id,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", type=Path, help="local synthetic scenario JSON")
    args = parser.parse_args()
    try:
        report = run_drill(*read_scenario(args.scenario))
    except (ValueError, OSError) as exc:
        print(f"drill error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=2))
    return int(report["open_incident_id"] is not None or report["final_outcome"] != "healthy")


if __name__ == "__main__":
    sys.exit(main())
