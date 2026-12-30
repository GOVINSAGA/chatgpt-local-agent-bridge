import unittest

from helpers import BridgeTest


class Outcome(BridgeTest):
    """What the panel gets to recognise a step that fails again and again."""

    def results(self, *actions):
        return self.job(*actions).public()["results"]

    def test_failed_means_an_error_or_an_exit_code(self):
        r = self.results(("run_python", {}, "raise SystemExit(2)"), ("run_python", {}, "print('exit code: 2')"),
                         ("read_file", {"path": "none.txt"}), ("mkdir", {"path": "a"}), ("list_dir", {}))
        self.assertEqual([x["failed"] for x in r], [True, False, True, False, False])
        self.assertEqual([x["exit"] for x in r], ["2", "0", "", "", ""])
        self.assertEqual([x["changes"] for x in r], [False, True, False, True, False])

    def test_same_error_is_recognised_in_spite_of_times(self):
        code = "import time, sys\nprint('took', time.time())\nsys.exit(1)"
        a, b, other = self.results(*[("run_python", {}, code)] * 2, ("run_python", {}, code + "0"))
        self.assertEqual((a["step"], a["same"]), (b["step"], b["same"]))
        self.assertNotEqual(a["step"], other["step"])

    def test_edits_of_one_file_are_one_step(self):
        self.put("a.txt")
        body = "<<<<<<< FIND\n{}\n=======\nx\n>>>>>>> REPLACE"
        a, b = self.results(*[("replace_in_file", {"path": "a.txt"}, body.format(t)) for t in ("no", "nope")])
        self.assertTrue(a["failed"] and b["failed"])
        self.assertEqual(a["step"], b["step"])
        self.assertNotEqual(a["same"], b["same"])


if __name__ == "__main__":
    unittest.main()
