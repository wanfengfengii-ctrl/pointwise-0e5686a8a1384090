"""Loopback request and outage fixtures for the two desks."""
from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from selectors import DefaultSelector, EVENT_READ
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread


HOST = "127.0.0.1"
ROOT = Path(__file__).resolve().parent


def exchange(port, method, path, body=None, headers=None):
    connection = http.client.HTTPConnection(HOST, port, timeout=8)
    try:
        connection.request(method, path, body, headers or {})
        response = connection.getresponse()
        return response.status, response.getheader("Content-Type", "application/json"), response.read()
    finally:
        connection.close()


class Relay:
    def __init__(self):
        self.upstream = None
        self.dropped = []
        self._drop_next = None
        self._lock = Lock()
        relay = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_GET(self):
                self.forward()

            def do_POST(self):
                self.forward()

            def forward(self):
                length = int(self.headers.get("Content-Length", "0"))
                headers = {key: value for key, value in self.headers.items()
                           if key.lower() not in {"host", "connection"}}
                packet = (self.command, self.path, self.rfile.read(length) if length else None, headers)
                with relay._lock:
                    upstream = relay.upstream
                try:
                    if upstream is None:
                        raise ConnectionError("desk stopped")
                    reply = exchange(upstream, *packet)
                except (OSError, http.client.HTTPException):
                    reply = (503, "application/json", b"{\"error\":\"desk_unreachable\"}")
                else:
                    with relay._lock:
                        if relay._drop_next == packet[:2]:
                            relay._drop_next = None
                            relay.dropped.append((packet, reply))
                            self.close_connection = True
                            return
                status, content_type, data = reply
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer((HOST, 0), Handler)
        self.port = self.server.server_port
        self.url = f"http://{HOST}:{self.port}"
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def target(self, port):
        with self._lock:
            self.upstream = port

    def drop_next_reply(self, method, path):
        with self._lock:
            self._drop_next = (method, path)

    def replay_dropped(self, index=-1):
        with self._lock:
            request, _ = self.dropped[index]
        status, _, raw = exchange(self.port, *request)
        return status, json.loads(raw)

    def request(self, method, path, body=None):
        encoded = None if body is None else json.dumps(body).encode("utf-8")
        headers = {} if body is None else {"Content-Type": "application/json"}
        status, _, raw = exchange(self.port, method, path, encoded, headers)
        return status, json.loads(raw)


class Desk:
    def __init__(self, database, relay, role=None, peer=None):
        self.database = database
        self.relay = relay
        self.role = role
        self.peer = peer
        self.process = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *exc):
        self.stop()

    def start(self):
        if self.process is not None:
            raise RuntimeError("desk already started")
        env = os.environ.copy()
        env.pop("STUDIO_ROLE", None)
        env.pop("STUDIO_PEER_URL", None)
        if self.role is not None:
            env.update(STUDIO_ROLE=self.role, STUDIO_PEER_URL=self.peer.url)
        self.process = subprocess.Popen(
            [sys.executable, "-B", "-m", "source.service", "--db", str(self.database), "--port", "0"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True,
        )
        try:
            with DefaultSelector() as selector:
                selector.register(self.process.stdout, EVENT_READ)
                if not selector.select(10):
                    raise RuntimeError("desk startup timed out")
                line = self.process.stdout.readline().strip()
            prefix = f"Listening on http://{HOST}:"
            if not line.startswith(prefix):
                raise RuntimeError(f"unexpected desk startup output: {line!r}")
            port = int(line[len(prefix):])
            assert exchange(port, "GET", "/health")[0] == 200
            self.relay.target(port)
        except BaseException:
            self.stop()
            raise

    def stop(self):
        self.relay.target(None)
        if self.process is None:
            return
        process, self.process = self.process, None
        try:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        finally:
            process.stdout.close()


@contextmanager
def desks(*, controlled=True):
    with TemporaryDirectory(prefix="lesson-desks-") as directory, Relay() as left, Relay() as right:
        recording_role, signing_role = ("recording", "signing") if controlled else (None, None)
        with Desk(Path(directory) / "recording.sqlite3", left, recording_role, right) as recording:
            with Desk(Path(directory) / "signing.sqlite3", right, signing_role, left) as signing:
                yield recording, signing


def create_one_item(recording, manuscript_id="headphones"):
    def post(path, body):
        status, value = recording.relay.request("POST", path, body)
        assert status == 201, (status, value)
        return value

    manuscript = post("/manuscripts", {
        "manuscript_id": manuscript_id, "segments": ["请戴好耳机"], "breakpoint_positions": [],
    })
    return post("/proofs", {"version_id": manuscript["version_id"]})


def smoke():
    with desks(controlled=False) as (recording, signing):
        wire = recording.relay
        proof = create_one_item(recording)
        item, = proof["items"]
        body = {"batch_id": "B", "proof_id": proof["proof_id"], "item_id": item["item_id"], "text": item["text"]}
        status, take = wire.request("POST", "/readings", body)
        assert status == 201, take
        assert signing.relay.request("GET", "/progress?batch_id=B")[0] == 404

        wire.drop_next_reply("POST", "/handoffs")
        try:
            wire.request("POST", "/handoffs", {"batch_id": "B"})
        except http.client.RemoteDisconnected:
            pass
        else:
            raise AssertionError("the first handoff reply was delivered")
        _, (status, _, raw) = wire.dropped[-1]
        first = json.loads(raw)
        assert status == 201, first
        assert first["items"][0]["adopted_from"]["take_id"] == take["take_id"]

        recording.stop()
        assert wire.request("GET", "/health")[0] == 503
        recording.start()
        path = "/handoffs?handoff_id=" + str(first["handoff_id"])
        assert wire.request("GET", path) == (200, first)
        status, second = wire.replay_dropped()
        assert status == 201 and second["handoff_id"] != first["handoff_id"], second
        assert second["items"] == first["items"]
        print(json.dumps({"fixture": "ordinary_handoff", "source_take": take["take_id"],
                          "receipts": [first["receipt"], second["receipt"]]}, ensure_ascii=False))


def smoke_controlled():
    with desks() as (recording, signing):
        proof = create_one_item(recording)
        item, = proof["items"]
        status, batch = recording.relay.request(
            "POST", "/controlled-batches", {"batch_id": "B", "proof_id": proof["proof_id"]})
        assert status == 201, batch
        status, take = recording.relay.request("POST", "/readings", {
            "batch_id": "B", "proof_id": proof["proof_id"],
            "item_id": item["item_id"], "text": item["text"],
        })
        assert status == 201, take
        status, draft = signing.relay.request(
            "POST", "/controlled-handoffs", {"draft_id": "D1", "batch_id": "B"})
        assert status == 201, draft
        assert draft["items"][0]["adopted_from"]["take_id"] == take["take_id"]
        recording.stop()
        status, issued = signing.relay.request("POST", "/controlled-handoff-actions", {
            "request_id": "I1", "draft_id": "D1", "action": "issue",
        })
        assert status == 201, issued
        assert issued["items"][0]["adopted_from"]["take_id"] == take["take_id"]
        recording.start()
        # Re-sending the same action request delivers the already-established outcome.
        status, again = signing.relay.request("POST", "/controlled-handoff-actions", {
            "request_id": "I1", "draft_id": "D1", "action": "issue",
        })
        assert status == 201 and again["handoff_id"] == issued["handoff_id"], again
        signing.stop()
        status, retired = recording.relay.request(
            "POST", "/take-retirements", {"request_id": "R1", "batch_id": "B", "take_id": take["take_id"]})
        assert status == 201, retired
        signing.start()
        status, blocked = signing.relay.request(
            "POST", "/controlled-handoffs", {"draft_id": "D2", "batch_id": "B"})
        assert status == 409 and blocked["error"] == "take_retired", blocked
        print(json.dumps({"fixture": "controlled_retirement", "source_take": take["take_id"],
                          "handoff": issued["receipt"], "retirement": retired["receipt"]},
                         ensure_ascii=False))


if __name__ == "__main__":
    smoke()
    smoke_controlled()
