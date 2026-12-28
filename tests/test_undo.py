import os
import stat
import threading
import unittest
from pathlib import Path
from unittest import mock

from helpers import BridgeTest, HttpTest, bridge


def edit(old, new):
    return f"<<<<<<< FIND\n{old}\n=======\n{new}\n>>>>>>> REPLACE"


class UndoTest(BridgeTest):
    def snapshot(self):
        return {p.relative_to(self.ws).as_posix(): p.read_bytes() if p.is_file() else None
                for p in self.ws.rglob("*")}

    def undo(self):
        return bridge.undo_job(bridge.undo_info()["id"])


class EveryTool(UndoTest):
    def check(self, *actions):
        """The job must change something, and undo must bring back exactly what was there."""
        before = self.snapshot()
        job = self.job(*actions)
        self.assertTrue(all(r["ok"] for r in job.results), job.report)
        self.assertNotEqual(self.snapshot(), before)
        result = self.undo()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((result["skipped"], result["failed"]), ([], []))
        self.assertFalse(bridge.undo_info()["available"])

    def test_write_new_file_in_new_folders(self):
        self.check(("write_file", {"path": "a/b/c.txt"}, "x"))

    def test_overwrite_append_replace(self):
        self.put("a.txt", b"one\r\ntwo\r\n")
        self.check(("write_file", {"path": "a.txt"}, "x"))
        self.check(("append_file", {"path": "a.txt"}, "x"))
        self.check(("replace_in_file", {"path": "a.txt"}, edit("two", "2")))

    def test_mkdir(self):
        self.check(("mkdir", {"path": "a/b"}))

    def test_delete_file_and_folder(self):
        self.put("a.txt", b"\x00\xff binary")
        self.put("d/sub/b.txt")
        (self.ws / "d/empty").mkdir()
        self.check(("delete", {"path": "a.txt"}))
        self.check(("delete", {"path": "d", "recursive": "true"}))

    def test_move(self):
        self.put("a.txt")
        self.put("d/sub/b.txt")
        (self.ws / "target").mkdir()
        self.check(("move", {"from": "a.txt", "to": "new/b.txt"}))
        self.check(("move", {"from": "a.txt", "to": "target"}))
        self.check(("move", {"from": "d", "to": "e"}))
        self.check(("move", {"from": "d", "to": "target"}))

    def test_move_over_an_existing_file(self):
        self.put("a.txt", b"a")
        self.put("b.txt", b"b")
        self.check(("move", {"from": "a.txt", "to": "b.txt"}))

    def test_copy(self):
        self.put("a.txt", b"a")
        self.put("d/b.txt", b"b")
        self.put("e/b.txt", b"different")
        self.put("e/keep.txt")
        self.check(("copy", {"from": "a.txt", "to": "e"}))
        self.check(("copy", {"from": "d", "to": "new/f"}))
        self.check(("copy", {"from": "d", "to": "e"}))  # merges into e and overwrites e/b.txt

    def test_format(self):
        self.put("a.json", b'{"b":1}')
        self.put("d/c.json", b'{"c":1}')
        self.check(("format", {"path": "a.json"}))
        self.check(("format", {"path": "d"}))

    def test_many_steps_on_the_same_files(self):
        self.put("a.txt")
        self.check(("write_file", {"path": "a.txt"}, "1"), ("append_file", {"path": "a.txt"}, "2"),
                   ("move", {"from": "a.txt", "to": "d/a.txt"}), ("write_file", {"path": "a.txt"}, "3"),
                   ("delete", {"path": "d", "recursive": "true"}), ("write_file", {"path": "d"}, "now a file"))


class History(UndoTest):
    def test_undo_again_steps_further_back(self):
        f = self.put("a.txt", b"0\n")
        for text in "123":
            self.job(("write_file", {"path": "a.txt"}, text))
        for expected in (b"2\n", b"1\n", b"0\n"):
            self.undo()
            self.assertEqual(f.read_bytes(), expected)
        self.assertFalse(bridge.undo_info()["available"])

    def test_jobs_that_changed_nothing_are_not_recorded(self):
        self.put("a.txt")
        self.job(("read_file", {"path": "a.txt"}), ("write_file", {"path": "a.txt"}, ""),
                 ("delete", {"path": "missing"}), ("write_file", {"path": "../outside/x"}, "x"),
                 ("write_file", {"path": "a.txt"}, "old"))
        self.assertFalse(bridge.undo_info()["available"])

    def test_rejected_actions_are_not_recorded(self):
        bridge.CFG["mode"] = "manual"
        with mock.patch.object(bridge.Job, "wait_decision", return_value=(False, "no")):
            self.job(("write_file", {"path": "a.txt"}, "x"))
        self.assertFalse(bridge.undo_info()["available"])

    def test_only_the_newest_jobs_are_kept(self):
        bridge.CFG["undo_keep"] = 2
        for text in "1234":
            self.job(("write_file", {"path": "a.txt"}, text))
        self.assertEqual(len(list((self.project / ".bridge" / "undo").iterdir())), 2)

    def test_undo_keep_zero_turns_it_off(self):
        bridge.CFG["undo_keep"] = 0
        self.job(("write_file", {"path": "a.txt"}, "x"))
        self.assertFalse((self.project / ".bridge" / "undo").exists())

    def test_each_project_has_its_own_history(self):
        self.job(("write_file", {"path": "a.txt"}, "x"))
        bridge.CFG["workspace"] = str(self.bridge_ws)
        self.assertFalse(bridge.undo_info()["available"])
        bridge.CFG["workspace"] = str(self.ws)
        self.assertEqual(bridge.undo_info()["paths"], ["a.txt"])

    def test_backups_are_outside_the_sandbox(self):
        self.put("a.txt")
        self.job(("write_file", {"path": "a.txt"}, "x"))
        self.assertEqual(list(self.snapshot()), ["a.txt"])
        with self.assertRaisesRegex(bridge.ToolError, "sandbox"):
            bridge.resolve_path(str(self.project / ".bridge" / "undo"))


class UserEdits(UndoTest):
    def test_files_the_user_changed_are_skipped(self):
        a, b = self.put("a.txt"), self.put("b.txt")
        self.job(("write_file", {"path": "a.txt"}, "llm"), ("write_file", {"path": "a.txt"}, "llm 2"),
                 ("write_file", {"path": "b.txt"}, "llm"))
        a.write_bytes(b"mine")
        result = self.undo()
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b"mine", b"old\n"))
        self.assertEqual((result["restored"], result["skipped"]), (["b.txt"], ["a.txt"]))

    def test_new_folder_with_user_files_is_kept(self):
        self.job(("write_file", {"path": "d/llm.txt"}, "x"))
        self.put("d/mine.txt")
        result = self.undo()
        self.assertEqual(self.snapshot(), {"d": None, "d/mine.txt": b"old\n"})
        self.assertEqual(result["skipped"], ["d"])

    def test_deleted_file_the_user_recreated_is_kept(self):
        f = self.put("a.txt")
        self.job(("delete", {"path": "a.txt"}))
        f.write_bytes(b"mine")
        self.assertEqual(self.undo()["skipped"], ["a.txt"])
        self.assertEqual(f.read_bytes(), b"mine")

    def test_file_already_restored_by_the_user_is_fine(self):
        f = self.put("a.txt")
        self.job(("write_file", {"path": "a.txt"}, "llm"))
        f.write_bytes(b"old\n")
        self.assertEqual(self.undo()["skipped"], [])

    def test_locked_file_can_be_retried(self):
        a, b = self.put("a.txt"), self.put("b.txt")
        self.job(("write_file", {"path": "a.txt"}, "1"), ("write_file", {"path": "a.txt"}, "2"),
                 ("write_file", {"path": "b.txt"}, "1"))
        real = bridge.os.replace

        def locked(src, dst):
            if Path(dst) == a:
                raise PermissionError("in use")
            return real(src, dst)
        with mock.patch.object(bridge.os, "replace", locked):
            result = self.undo()
        self.assertEqual((result["restored"], result["failed"]), (["b.txt"], ["a.txt"]))
        self.assertEqual(a.read_bytes(), b"2\n")
        self.assertEqual(self.undo()["restored"], ["a.txt"])
        self.assertEqual(sorted(self.snapshot()), ["a.txt", "b.txt"])
        self.assertEqual((a.read_bytes(), b.read_bytes()), (b"old\n", b"old\n"))


class Limits(UndoTest):
    def test_too_large_still_runs_but_is_reported(self):
        bridge.CFG["undo_max_mb"] = 0.001
        self.put("big/x.bin", b"x" * 5000)
        self.put("small.txt")
        job = self.job(("delete", {"path": "big", "recursive": "true"}), ("write_file", {"path": "small.txt"}, "x"))
        self.assertFalse((self.ws / "big").exists())
        self.assertIn("larger than", job.public()["undo_notes"][0])
        result = self.undo()
        self.assertEqual(result["restored"], ["small.txt"])
        self.assertEqual(len(result["notes"]), 1)

    def test_abandoned_backup_leaves_nothing_behind(self):
        bridge.CFG["undo_max_mb"] = 0.001
        self.put("a.txt", b"x" * 5000)
        self.job(("write_file", {"path": "../outside/a.txt"}, "x"), ("move", {"from": "a.txt", "to": "."}))
        self.assertFalse(bridge.undo_info()["available"])
        self.put("d/1.txt", b"x" * 600)
        self.put("d/2.txt", b"x" * 600)
        self.job(("delete", {"path": "d", "recursive": "true"}))
        self.assertEqual([f.name for f in (self.project / ".bridge").rglob("*") if f.is_file()], ["manifest.json"])

    def test_failed_backup_never_blocks_the_job(self):
        self.put("a.txt")
        with mock.patch.object(bridge.shutil, "copyfile", side_effect=OSError("disk full")):
            job = self.job(("write_file", {"path": "a.txt"}, "x"))
        self.assertTrue(job.results[0]["ok"])
        self.assertIn("disk full", job.public()["undo_notes"][0])

    def test_commands_are_flagged(self):
        self.job(("run_python", {}, "open('made.txt', 'w').close()"))
        info = bridge.undo_info()
        self.assertEqual((info["available"], info["commands"], info["files"]), (True, True, 0))
        self.undo()
        self.assertTrue((self.ws / "made.txt").exists())
        self.assertFalse(bridge.undo_info()["available"])

    def test_partly_failed_action_is_undone(self):
        self.put("d/a.txt")
        self.put("d/b.txt")

        def half(path):
            (Path(path) / "a.txt").unlink()
            raise PermissionError("b.txt in use")
        before = self.snapshot()
        with mock.patch.object(bridge.shutil, "rmtree", half):
            self.job(("delete", {"path": "d", "recursive": "true"}))
        self.undo()
        self.assertEqual(self.snapshot(), before)

    def test_read_only_flag_comes_back(self):
        f = self.put("a.txt")
        os.chmod(f, stat.S_IREAD)
        self.addCleanup(bridge.make_writable, f.parent)
        self.job(("move", {"from": "a.txt", "to": "b.txt"}))
        self.undo()
        self.assertFalse(os.stat(f).st_mode & stat.S_IWRITE)


class Report(UndoTest):
    def test_the_llm_is_told_once(self):
        self.job(("write_file", {"path": "a.txt"}, "x"))
        self.undo()
        self.assertIn("a.txt", self.job(("info", {})).report.split("---")[0])
        self.assertNotIn("Undo", self.job(("info", {})).report)

    def test_there_is_no_undo_tool(self):
        self.assertNotIn("undo", bridge.TOOLS)


class UndoOverHttp(HttpTest):
    def test_round_trip(self):
        self.assertEqual(self.request("GET", "/undo")[1], {"available": False})
        self.job(("write_file", {"path": "a.txt"}, "x"))
        info = self.request("GET", "/undo")[1]
        self.assertEqual((info["files"], info["paths"]), (1, ["a.txt"]))
        self.assertEqual(self.request("POST", "/undo", {"id": info["id"]})[1]["restored"], ["a.txt"])
        self.assertFalse((self.ws / "a.txt").exists())

    def test_needs_the_token(self):
        self.assertEqual(self.request("GET", "/undo", token=None)[0], 401)
        self.assertEqual(self.request("POST", "/undo", {}, token=None)[0], 401)

    def test_only_the_job_that_was_shown_is_undone(self):
        self.job(("write_file", {"path": "a.txt"}, "x"))
        shown = self.request("GET", "/undo")[1]["id"]
        self.job(("write_file", {"path": "b.txt"}, "x"))
        status, data = self.request("POST", "/undo", {"id": shown})
        self.assertEqual(status, 409)
        self.assertTrue((self.ws / "b.txt").exists())

    def test_refused_while_a_job_is_running(self):
        self.job(("write_file", {"path": "a.txt"}, "x"))
        info = self.request("GET", "/undo")[1]
        bridge.CFG["mode"] = "manual"
        job = bridge.Job([{"tool": "mkdir", "args": {"path": "d"}, "body": ""}])
        bridge.JOBS[job.id] = job
        t = threading.Thread(target=job.run, daemon=True)
        t.start()
        self.wait_for(lambda: job.pending is not None)
        self.assertEqual(self.request("POST", "/undo", {"id": info["id"]})[0], 409)
        job.decision = "reject"
        job.event.set()
        t.join(5)
        self.assertEqual(self.request("POST", "/undo", {"id": info["id"]})[0], 200)


if __name__ == "__main__":
    unittest.main()
