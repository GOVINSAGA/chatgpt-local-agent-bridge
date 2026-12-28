import threading
import unittest
from urllib.parse import quote

from helpers import BridgeTest, HttpTest, bridge

WRITE = "@@BRIDGE\ntool: write_file\npath: who.txt\n---\n{0}\n@@END"


class Projects(HttpTest):
    """Every chat names its project; the server keeps them apart."""

    def setUp(self):
        super().setUp()
        self.dirs = {"app": self.ws}
        for name in ("one", "two", "three"):
            self.dirs[name] = self.ws.parent / name
            self.dirs[name].mkdir()
            bridge.CFG["workspaces"][name] = str(self.dirs[name])

    def execute(self, project, text):
        status, data = self.request("POST", "/execute", {"text": text, "project": project})
        self.assertEqual(status, 200, data)
        return bridge.JOBS[data["job_id"]]

    def finish(self, job):
        self.wait_for(lambda: job.status == "done", 20)
        self.assertTrue(all(r["ok"] for r in job.results), job.report)
        return job.report

    def test_parallel_jobs_stay_in_their_own_project(self):
        # each command waits until all three have started: this only ends if they really run side by side
        flags = self.outside.as_posix()
        code = ("import pathlib, time\nflags = pathlib.Path('{0}')\n(flags / '{1}').touch()\n"
                "end = time.time() + 15\n"
                "while len(list(flags.iterdir())) < 3:\n    assert time.time() < end, 'not parallel'\n    time.sleep(0.05)\n"
                "pathlib.Path('ran.txt').write_text('{1}')")
        names = ("one", "two", "three")
        jobs = [self.execute(n, WRITE.format(n) + "\n@@BRIDGE\ntool: run_python\n---\n" + code.format(flags, n) + "\n@@END")
                for n in names]
        for name, job in zip(names, jobs):
            self.assertIn(f"project={name}", self.finish(job))
            self.assertEqual((self.dirs[name] / "who.txt").read_text(encoding="utf-8"), name + "\n")
            self.assertEqual((self.dirs[name] / "ran.txt").read_text(encoding="utf-8"), name)
        self.assertFalse((self.ws / "who.txt").exists())

    def test_switching_does_not_move_a_running_job(self):
        bridge.CFG["mode"] = "manual"
        job = self.execute("one", WRITE.format("x"))
        self.wait_for(lambda: job.pending is not None)
        self.request("POST", "/config", {"workspace_name": "two", "project": "one"})
        self.request("POST", "/approve", {"job_id": job.id, "decision": "approve", "project": "two"})
        self.finish(job)
        self.assertTrue((self.dirs["one"] / "who.txt").exists())
        self.assertFalse((self.dirs["two"] / "who.txt").exists())

    def test_without_a_project_the_last_selected_one_is_used(self):
        self.request("POST", "/config", {"workspace_name": "two"})
        self.finish(self.execute("", WRITE.format("x")))
        self.assertTrue((self.dirs["two"] / "who.txt").exists())

    def test_config_and_prompt_describe_the_project_of_the_chat(self):
        (self.dirs["one"] / "only-in-one.txt").write_text("x", encoding="utf-8")
        self.assertEqual(self.request("GET", "/config?project=one")[1]["workspace_name"], "one")
        self.assertEqual(self.request("GET", "/config")[1]["workspace_name"], "app")
        self.assertIn("only-in-one.txt", self.request("GET", "/prompt?project=one")[1]["prompt"])
        self.assertNotIn("only-in-one.txt", self.request("GET", "/prompt?project=two")[1]["prompt"])
        data = self.request("POST", "/config", {"mode": "auto", "project": "one"})[1]
        self.assertEqual(data["workspace_name"], "one")  # changing the mode must not change the project
        self.assertEqual(self.request("POST", "/config", {"workspace_name": "two", "project": "one"})[1]["workspace_name"], "two")

    def test_unknown_or_missing_project_never_falls_back(self):
        self.dirs["two"].rmdir()
        for name in ("nope", "two"):
            with self.subTest(name=name):
                status, data = self.request("POST", "/execute", {"text": WRITE.format("x"), "project": name})
                self.assertEqual(status, 409)
                self.assertIn(f"project '{name}' is not available", data["error"])
        self.assertFalse((self.ws / "who.txt").exists())
        self.assertFalse(self.dirs["two"].exists())

    def test_names_with_other_alphabets(self):
        bridge.CFG["workspaces"]["\u092a\u0930\u0940"] = str(self.dirs["one"])
        name = "\u092a\u0930\u0940"
        self.assertEqual(self.request("GET", "/config?project=" + quote(name))[1]["workspace_name"], name)

    def test_undo_belongs_to_the_project(self):
        self.finish(self.execute("one", WRITE.format("x")))
        self.finish(self.execute("two", WRITE.format("x")))
        info = self.request("GET", "/undo?project=one")[1]
        self.assertEqual(self.request("POST", "/undo", {"id": info["id"], "project": "two"})[0], 409)
        self.assertEqual(self.request("POST", "/undo", {"id": info["id"], "project": "one"})[0], 200)
        self.assertFalse((self.dirs["one"] / "who.txt").exists())
        self.assertTrue((self.dirs["two"] / "who.txt").exists())

    def test_undo_does_not_wait_for_other_projects(self):
        self.finish(self.execute("one", WRITE.format("x")))
        bridge.CFG["mode"] = "manual"
        job = self.execute("two", WRITE.format("x"))
        self.wait_for(lambda: job.pending is not None)
        info = self.request("GET", "/undo?project=one")[1]
        self.assertEqual(self.request("POST", "/undo", {"id": info["id"], "project": "one"})[0], 200)
        self.request("POST", "/approve", {"job_id": job.id, "decision": "approve"})
        self.finish(job)

    def test_sandbox_keeps_projects_apart(self):
        job = self.execute("one", "@@BRIDGE\ntool: write_file\npath: ../two/x.txt\n---\nx\n@@END")
        self.wait_for(lambda: job.status == "done")
        self.assertIn("sandbox", job.report)


class BackgroundPrograms(BridgeTest):
    def test_same_name_in_two_projects(self):
        other = self.ws.parent / "other"
        other.mkdir()

        def in_other(tool, args, body=""):
            with bridge.use_project(other, "other"):
                return bridge.TOOLS[tool](args, body)
        command = "python -c \"import time; time.sleep(30)\""
        args = {"name": "web", "wait": "0.1"}
        bridge.t_start(dict(args), command)
        self.addCleanup(bridge.t_stop, {"name": "web"}, "")
        self.assertIn("no background", in_other("ps", {}))
        in_other("start", dict(args), command)
        in_other("stop", {"name": "web"})
        self.assertIn("running", bridge.t_ps({}, ""))

    def test_the_project_is_only_set_for_its_own_thread(self):
        seen = []
        with bridge.use_project(self.outside, "x"):
            t = threading.Thread(target=lambda: seen.append(bridge.workspace()))
            t.start()
            t.join()
            self.assertEqual(bridge.workspace(), self.outside)
        self.assertEqual(seen + [bridge.workspace()], [self.ws, self.ws])


if __name__ == "__main__":
    unittest.main()
