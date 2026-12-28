import sys
import tempfile
import time
import unittest
from pathlib import Path

from helpers import BridgeTest, bridge


def edit(old, new):
    return f"<<<<<<< FIND\n{old}\n=======\n{new}\n>>>>>>> REPLACE"


class FileTools(BridgeTest):
    def test_write_creates_folders_and_ends_with_newline(self):
        self.assertIn("created", bridge.t_write_file({"path": "a/b.txt"}, "hi"))
        self.assertEqual((self.ws / "a/b.txt").read_bytes(), b"hi\n")
        self.assertIn("overwrote", bridge.t_write_file({"path": "a/b.txt"}, "yo"))

    def test_empty_write_is_refused_and_keeps_the_file(self):
        f = self.put("a.txt")
        with self.assertRaisesRegex(bridge.ToolError, "nothing was written"):
            bridge.t_write_file({"path": "a.txt"}, "  \n")
        self.assertEqual(f.read_bytes(), b"old\n")
        bridge.t_write_file({"path": "a.txt", "allow_empty": "true"}, "")
        self.assertEqual(f.read_bytes(), b"")

    def test_append(self):
        f = self.put("a.txt")
        bridge.t_append_file({"path": "a.txt"}, "new")
        self.assertEqual(f.read_bytes(), b"old\nnew\n")

    def test_replace(self):
        f = self.put("a.txt", b"x\ny\nx\n")
        with self.assertRaisesRegex(bridge.ToolError, "2 times"):
            bridge.t_replace_in_file({"path": "a.txt"}, edit("x", "z"))
        with self.assertRaisesRegex(bridge.ToolError, "not found"):
            bridge.t_replace_in_file({"path": "a.txt"}, edit("nope", "z"))
        bridge.t_replace_in_file({"path": "a.txt", "all": "true"}, edit("x", "z"))
        self.assertEqual(f.read_text(encoding="utf-8"), "z\ny\nz\n")

    def test_delete_needs_recursive_for_full_folders(self):
        self.put("d/a.txt")
        with self.assertRaisesRegex(bridge.ToolError, "recursive"):
            bridge.t_delete({"path": "d"}, "")
        bridge.t_delete({"path": "d", "recursive": "true"}, "")
        self.assertFalse((self.ws / "d").exists())

    def test_move_and_copy(self):
        self.put("a.txt")
        bridge.t_copy({"from": "a.txt", "to": "sub/b.txt"}, "")
        bridge.t_move({"from": "a.txt", "to": "c.txt"}, "")
        self.assertEqual(sorted(f.name for f in self.ws.rglob("*.txt")), ["b.txt", "c.txt"])

    def test_read_list_and_search(self):
        self.put("src/a.py", b"one\ntwo\nthree\n")
        self.put("node_modules/x.py", b"two\n")
        self.assertIn("    2| two", bridge.t_read_file({"path": "src/a.py", "start": "2", "end": "2"}, ""))
        self.assertIn("a.py", bridge.t_list_dir({}, ""))
        hits = bridge.t_search({"pattern": "TWO", "glob": "*.py"}, "")
        self.assertIn("a.py:2: two", hits)
        self.assertNotIn("node_modules", hits)

    def test_binary_files_are_not_dumped(self):
        self.put("x.bin", b"\x00\x01")
        self.assertIn("binary", bridge.t_read_file({"path": "x.bin"}, ""))

    def test_format_json(self):
        f = self.put("a.json", b'{"b":1}')
        bridge.t_format({"path": "a.json"}, "")
        self.assertEqual(f.read_text(encoding="utf-8"), '{\n  "b": 1\n}\n')

    def test_edits_keep_the_line_endings_of_the_file(self):
        for eol in (b"\n", b"\r\n"):
            with self.subTest(eol=eol):
                f = self.put("a.txt", eol.join([b"one", b"two", b"three", b""]))
                bridge.t_replace_in_file({"path": "a.txt"}, edit("one\ntwo", "1\n2"))
                self.assertEqual(f.read_bytes(), eol.join([b"1", b"2", b"three", b""]))
                j = self.put("a.json", b'{"b":' + eol + b"1}" + eol)
                bridge.t_format({"path": "a.json"}, "")
                self.assertEqual(j.read_bytes(), eol.join([b"{", b'  "b": 1', b"}", b""]))

    def test_replace_leaves_mixed_line_endings_alone(self):
        f = self.put("a.txt", b"one\r\ntwo\nthree\r\n")
        bridge.t_replace_in_file({"path": "a.txt"}, edit("two", "2"))
        self.assertEqual(f.read_bytes(), b"one\r\n2\nthree\r\n")

    def test_replacement_text_is_literal(self):
        f = self.put("a.txt", b"x\n")
        bridge.t_replace_in_file({"path": "a.txt"}, edit("x", r"\1 \n \g<0>"))
        self.assertEqual(f.read_bytes(), rb"\1 \n \g<0>" + b"\n")


class Processes(BridgeTest):
    def test_python_output_and_exit_code(self):
        self.assertIn("4", bridge.t_run_python({}, "print(2 + 2)"))
        with self.assertRaisesRegex(bridge.ToolError, "exit code: 3"):
            bridge.t_run_python({}, "raise SystemExit(3)")

    def test_timeout_stops_the_command(self):
        started = time.time()
        with self.assertRaisesRegex(bridge.ToolError, "timed out after 1s"):
            bridge.t_run_python({"timeout": "1"}, "import time; time.sleep(60)")
        self.assertLess(time.time() - started, 20)

    def test_background_child_does_not_hang_the_job(self):
        code = ("import subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(8)'])\n"
                "print('started')")
        started = time.time()
        out = bridge.run_process([sys.executable, "-c", code], Path(tempfile.gettempdir()), 30)
        self.assertIn("started", out)
        self.assertLess(time.time() - started, 7)


if __name__ == "__main__":
    unittest.main()
