import os
import time
import unittest

from helpers import BridgeTest, HttpTest, bridge


class History(BridgeTest):
    def test_jobs_are_logged_outside_the_project(self):
        self.job(("write_file", {"path": "a.txt"}, "x"), ("run_python", {}, "import sys\nsys.exit(3)"),
                 ("read_file", {"path": "missing.txt"}))
        entry, = bridge.read_history()
        self.assertTrue(entry["changed"])
        self.assertIn("write_file path=a.txt (+1 chars) -> OK", entry["actions"][0])
        self.assertRegex(entry["actions"][1], r"exit code: 3.*import sys sys.exit")
        self.assertIn("-> ERROR |", entry["actions"][2])
        self.assertFalse(bridge.history_path().is_relative_to(self.ws))
        with self.assertRaises(bridge.ToolError):
            bridge.t_write_file({"path": str(bridge.history_path())}, "x")

    def test_every_project_has_its_own_history(self):
        self.job(("mkdir", {"path": "a"}))
        with bridge.use_project(self.outside, "x"):
            self.assertEqual(bridge.read_history(), [])

    def test_history_stays_small_and_survives_a_broken_line(self):
        self.patch(HISTORY_KEEP=3)
        for i in range(7):
            self.job(("mkdir", {"path": f"d{i}"}))
        self.assertIn("d6", bridge.read_history()[-1]["actions"][0])
        self.assertEqual(len(bridge.read_history()), 3)
        with bridge.history_path().open("a", encoding="utf-8") as f:
            f.write('{"time": 1, "act')
        self.assertEqual(len(bridge.read_history()), 3)

    def test_results_survive_a_history_that_cannot_be_written(self):
        bridge.PUSH_DIR.mkdir(parents=True, exist_ok=True)
        (bridge.PUSH_DIR / "history").write_text("a file, not a folder")
        self.assertIn("-> OK", self.job(("mkdir", {"path": "a"})).report)


class Reminder(BridgeTest):
    def reminded(self, *action):
        return "NOTE: " in self.job(action or ("append_file", {"path": "log.txt"}, "x")).report

    def test_missing_notes_are_asked_for_after_three_jobs(self):
        self.assertEqual([self.reminded() for _ in range(10)], [False, False, True] + [False] * 6 + [True])
        self.assertFalse(self.reminded("read_file", {"path": "log.txt"}))  # looking around changes nothing

    def test_old_notes_are_asked_for_after_ten_jobs(self):
        notes = self.put(bridge.NOTES_NAME, b"goal")
        os.utime(notes, (time.time() - 60, time.time() - 60))
        self.assertEqual([self.reminded() for _ in range(10)], [False] * 9 + [True])
        time.sleep(0.05)
        self.put(bridge.NOTES_NAME, b"goal, updated")
        self.assertFalse(any(self.reminded() for _ in range(5)))


class Handover(HttpTest):
    def handover(self, **data):
        status, answer = self.request("POST", "/handover", data)
        self.assertEqual(status, 200)
        return answer["prompt"]

    def test_new_chat_gets_notes_jobs_and_unsent_results(self):
        self.put(bridge.NOTES_NAME, "Goal: a film about {{OS}} and \u092a\u0930\u0940".encode("utf-8"))
        self.job(("mkdir", {"path": "scenes"}))
        text = self.handover(unsent="[BRIDGE RESULTS] Syntax check: PASS")
        for part in ("tool: <tool name>", "a film about {{OS}} and \u092a\u0930\u0940", "mkdir path=scenes -> OK", "Syntax check: PASS",
                     "next step from the notes"):
            self.assertIn(part, text)
        self.assertNotIn("reply only with: READY", text)
        self.assertNotIn("{{START}}", text)

    def test_without_notes_the_new_chat_finds_out_first(self):
        text = self.handover()
        self.assertIn("There are no project notes", text)
        self.assertNotIn("LAST RESULTS", text)

    def test_long_parts_are_shortened(self):
        self.put(bridge.NOTES_NAME, b"START" + b"n" * 50_000 + b"FINISH")
        base = len(self.handover())
        text = self.handover(unsent="FIRST" + "r" * 50_000 + "LAST")
        self.assertLess(len(text) - base, 6500)
        for part in ("START", "FINISH", "FIRST", "LAST", "characters left out"):
            self.assertIn(part, text)

    def test_the_project_of_the_chat_is_used(self):
        bridge.CFG["workspaces"]["other"] = str(self.outside)
        (self.outside / bridge.NOTES_NAME).write_text("notes of other", encoding="utf-8")
        self.assertIn("notes of other", self.handover(project="other"))
        self.assertNotIn("notes of other", self.handover())

    def test_token_is_needed_and_the_normal_prompt_is_unchanged(self):
        self.assertEqual(self.request("POST", "/handover", token=None)[0], 401)
        prompt = self.request("GET", "/prompt")[1]["prompt"]
        self.assertTrue(prompt.rstrip().endswith(bridge.START))


if __name__ == "__main__":
    unittest.main()
