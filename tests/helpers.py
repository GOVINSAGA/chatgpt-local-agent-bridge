"""Shared setup: every test runs against temporary folders, never the user's live config or workspace."""
import http.client
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "server"))
import bridge_server as bridge  # noqa: E402

TOKEN = "test-token"


class BridgeTest(unittest.TestCase):
    """Points the server module at a throwaway project folder and workspace."""

    def setUp(self):
        root = Path(tempfile.mkdtemp(prefix="bridge-test-")).resolve()
        self.addCleanup(self._remove, root)
        self.project = root / "bridge-project"    # stands in for the real repo
        self.bridge_ws = self.project / "workspace"
        self.ws = root / "my-app"                 # a user's project
        self.outside = root / "outside"
        for d in (self.bridge_ws, self.ws, self.outside):
            d.mkdir(parents=True)
        self.patch(PROJECT_DIR=self.project, BRIDGE_WORKSPACE=self.bridge_ws,
                   CONFIG_PATH=root / "config.json", PUSH_DIR=self.project / ".bridge",
                   JOBS={}, BACKGROUND={}, UNDO_NOTICES={},
                   CFG=dict(bridge.DEFAULT_CONFIG, token=TOKEN, workspace=str(self.ws), mode="auto",
                            workspaces={"bridge": str(self.bridge_ws), "app": str(self.ws)}))
        quiet = mock.patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def patch(self, **names):
        p = mock.patch.multiple(bridge, **names)
        p.start()
        self.addCleanup(p.stop)

    @staticmethod
    def _remove(root):
        bridge.make_writable(root)
        shutil.rmtree(root, ignore_errors=True)

    def put(self, name, data=b"old\n"):
        f = self.ws / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return f

    def job(self, *actions):
        """Run actions given as (tool, args) or (tool, args, body) to completion."""
        job = bridge.Job([{"tool": a[0], "args": a[1], "body": a[2] if len(a) > 2 else ""} for a in actions])
        bridge.JOBS[job.id] = job
        job.run()
        return job

    def wait_for(self, condition, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            value = condition()
            if value:
                return value
            time.sleep(0.01)
        self.fail("timed out waiting for a condition")


class HttpTest(BridgeTest):
    """Adds a real HTTP server on a free port."""

    def setUp(self):
        super().setUp()
        self.server = bridge.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.port = bridge.CFG["port"] = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, token=TOKEN, **headers):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            if token:
                headers["X-Bridge-Token"] = token
            con.request(method, path, json.dumps(body) if body is not None else None, headers)
            res = con.getresponse()
            return res.status, json.loads(res.read())
        finally:
            con.close()
