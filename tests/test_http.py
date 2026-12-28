import threading
import unittest

from helpers import BridgeTest, HttpTest, bridge

WRITE = "@@BRIDGE\ntool: write_file\npath: {0}\n---\nhi\n@@END\n"


class Access(HttpTest):
    def test_token_is_required(self):
        self.assertEqual(self.request("GET", "/config", token=None)[0], 401)
        self.assertEqual(self.request("GET", "/config", token="wrong")[0], 401)
        self.assertEqual(self.request("POST", "/execute", {}, token=None)[0], 401)
        self.assertEqual(self.request("GET", "/config")[0], 200)

    def test_config_never_returns_the_token(self):
        self.assertNotIn("token", self.request("GET", "/config")[1])

    def test_dns_rebinding_is_refused(self):
        self.assertEqual(self.request("GET", "/health", Host="evil.example")[0], 403)

    def test_only_the_first_extension_can_pair(self):
        def pair(origin):
            return self.request("POST", "/pair", token=None, **({"Origin": origin} if origin else {}))
        self.assertEqual(pair(None)[0], 403)
        self.assertEqual(pair("https://chatgpt.com")[0], 403)
        self.assertEqual(pair("chrome-extension://aaa"), (200, {"token": "test-token"}))
        self.assertEqual(pair("chrome-extension://bbb")[0], 403)
        self.assertEqual(pair("chrome-extension://aaa")[0], 200)


class Execute(HttpTest):
    def run_text(self, text):
        jid = self.request("POST", "/execute", {"text": text})[1]["job_id"]
        return jid, lambda: self.request("GET", f"/job?id={jid}")[1]

    def test_auto_mode_runs_and_reports(self):
        _, job = self.run_text(WRITE.format("a.txt"))
        done = self.wait_for(lambda: (j := job())["status"] == "done" and j)
        self.assertTrue(done["report"].startswith("[BRIDGE RESULTS] 1 action(s)"))
        self.assertTrue((self.ws / "a.txt").exists())

    def test_reply_without_blocks_starts_nothing(self):
        self.assertIsNone(self.request("POST", "/execute", {"text": "hello"})[1]["job_id"])

    def test_manual_mode_waits_for_each_decision(self):
        bridge.CFG["mode"] = "manual"
        jid, job = self.run_text(WRITE.format("a.txt") + WRITE.format("b.txt"))
        for index, decision in enumerate(("reject", "approve")):
            self.wait_for(lambda: (p := job()["pending"]) and p["index"] == index)
            self.assertFalse((self.ws / "b.txt").exists())
            self.assertEqual(self.request("POST", "/approve", {"job_id": jid, "decision": decision})[0], 200)
        done = self.wait_for(lambda: (j := job())["status"] == "done" and j)
        self.assertEqual([r["ok"] for r in done["results"]], [False, True])
        self.assertFalse((self.ws / "a.txt").exists())
        self.assertTrue((self.ws / "b.txt").exists())

    def test_reads_need_no_approval_in_manual_mode(self):
        bridge.CFG["mode"] = "manual"
        _, job = self.run_text("@@BRIDGE\ntool: list_dir\n@@END")
        self.wait_for(lambda: job()["status"] == "done")


class Jobs(BridgeTest):
    def test_one_failure_does_not_stop_the_rest(self):
        job = self.job(("nope", {}), ("read_file", {"path": "missing"}), ("mkdir", {"path": "d"}))
        self.assertEqual([r["ok"] for r in job.results], [False, False, True])
        self.assertIn("unknown tool", job.report)

    def test_approve_all_and_reject_all(self):
        bridge.CFG["mode"] = "manual"
        for decision, expected in (("approve_all", True), ("reject_all", False)):
            with self.subTest(decision=decision):
                job = bridge.Job([{"tool": "mkdir", "args": {"path": f"{decision}{i}"}, "body": ""} for i in range(3)])
                t = threading.Thread(target=job.run, daemon=True)
                t.start()
                self.wait_for(lambda: job.pending is not None)
                job.decision = decision
                job.event.set()
                t.join(5)
                self.assertEqual([r["ok"] for r in job.results], [expected] * 3)


if __name__ == "__main__":
    unittest.main()
