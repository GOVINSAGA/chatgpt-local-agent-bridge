import unittest

from helpers import bridge


def parse_one(text):
    actions = bridge.parse_blocks(text)
    assert len(actions) == 1, actions
    return actions[0]


class ParseBlocks(unittest.TestCase):
    def test_header_and_body(self):
        a = parse_one("hi\n@@BRIDGE\ntool: write_file\npath: a/b.py\n---\nprint('x')\n@@END\nbye")
        self.assertEqual(a, {"tool": "write_file", "args": {"path": "a/b.py"}, "body": "print('x')"})

    def test_several_blocks_keep_their_order(self):
        text = "@@BRIDGE\ntool: mkdir\npath: a\n@@END\n@@BRIDGE\ntool: list_dir\n@@END"
        self.assertEqual([a["tool"] for a in bridge.parse_blocks(text)], ["mkdir", "list_dir"])

    def test_body_is_verbatim(self):
        body = "def f():\n    return '```'\n\n---\nkey: value"
        self.assertEqual(parse_one(f"@@BRIDGE\ntool: write_file\npath: x\n---\n{body}\n@@END")["body"], body)

    def test_windows_line_endings(self):
        a = parse_one("@@BRIDGE\r\ntool: run\r\n---\r\ndir\r\n@@END")
        self.assertEqual((a["tool"], a["body"]), ("run", "dir"))

    def test_yaml_style_content(self):
        a = parse_one("@@BRIDGE\ntool: write_file\npath: x\ncontent: |\n  if a:\n    b()\n@@END")
        self.assertEqual(a["body"], "if a:\n  b()")
        self.assertEqual(a["args"], {"path": "x"})

    def test_inline_command(self):
        self.assertEqual(parse_one("@@BRIDGE\ntool: run\ncommand: dir /b\n@@END")["body"], "dir /b")

    def test_forgotten_separator(self):
        self.assertEqual(parse_one("@@BRIDGE\ntool: run_python\nprint(1)\nprint(2)\n@@END")["body"],
                         "print(1)\nprint(2)")

    def test_unfinished_block_is_ignored(self):
        self.assertEqual(bridge.parse_blocks("@@BRIDGE\ntool: delete\npath: x\n"), [])


if __name__ == "__main__":
    unittest.main()
