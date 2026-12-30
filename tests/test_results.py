import unittest

from helpers import HttpTest, bridge


class SavedResults(HttpTest):
    """The results of a finished job outlive the server process."""

    def test_results_survive_a_restart(self):
        job = self.job(("run_python", {}, "print(6 * 7)"))
        live = self.request("GET", f"/job?id={job.id}")
        bridge.JOBS.clear()  # a new process knows no jobs
        self.assertEqual(self.request("GET", f"/job?id={job.id}"), live)
        self.assertIn("42", live[1]["report"])

    def test_only_the_latest_are_kept(self):
        self.patch(RESULTS_KEEP=2)
        jobs = [self.job(("list_dir", {})) for _ in range(4)]
        bridge.JOBS.clear()
        self.assertEqual(len(list(bridge.results_dir().iterdir())), 2)
        self.assertEqual(self.request("GET", f"/job?id={jobs[-1].id}")[0], 200)

    def test_unknown_and_strange_ids(self):
        for jid in ("0123456789", "", "../history/x", "..%2Fconfig"):
            with self.subTest(jid=jid):
                self.assertEqual(self.request("GET", f"/job?id={jid}")[0], 404)

    def test_a_job_ends_even_if_its_results_cannot_be_saved(self):
        bridge.PUSH_DIR.mkdir(parents=True, exist_ok=True)
        bridge.results_dir().write_text("a file, not a folder")
        self.assertEqual(self.job(("list_dir", {})).status, "done")


if __name__ == "__main__":
    unittest.main()
