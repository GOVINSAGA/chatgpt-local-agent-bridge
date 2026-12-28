import json
import unittest
from pathlib import Path

from helpers import BridgeTest, bridge


class Sandbox(BridgeTest):
    def test_paths_outside_the_workspace_are_refused(self):
        for path in ("../outside/x.txt", str(self.outside / "x.txt"), "a/../../outside/x.txt"):
            with self.subTest(path=path), self.assertRaisesRegex(bridge.ToolError, "sandbox"):
                bridge.t_write_file({"path": path}, "x")
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_sandbox_off_allows_absolute_paths(self):
        bridge.CFG["sandbox"] = False
        bridge.t_write_file({"path": str(self.outside / "x.txt")}, "x")
        self.assertTrue((self.outside / "x.txt").exists())

    def test_workspace_root_cannot_be_deleted(self):
        with self.assertRaises(bridge.ToolError):
            bridge.t_delete({"path": ".", "recursive": "true"}, "")
        self.assertTrue(self.ws.is_dir())


class ReadOnlyMirror(BridgeTest):
    def setUp(self):
        super().setUp()
        bridge.CFG["workspace"] = str(self.bridge_ws)
        (self.project / "server").mkdir()
        (self.project / "server" / "app.py").write_text("v1", encoding="utf-8")
        (self.project / "server" / "config.json").write_text('{"token": "secret"}', encoding="utf-8")
        (self.project / "CREDENTIALS").mkdir()
        (self.project / "CREDENTIALS" / "key.txt").write_text("secret", encoding="utf-8")
        bridge.sync_backup()
        self.mirror = self.bridge_ws / bridge.BACKUP_DIRNAME

    def test_mirror_never_contains_secrets(self):
        files = [f.relative_to(self.mirror).as_posix() for f in self.mirror.rglob("*") if f.is_file()]
        self.assertEqual(files, ["server/app.py"])

    def test_mirror_follows_updates_and_deletes(self):
        (self.project / "server" / "app.py").unlink()
        (self.project / "new.py").write_text("n", encoding="utf-8")
        bridge.sync_backup()
        files = [f.relative_to(self.mirror).as_posix() for f in self.mirror.rglob("*") if f.is_file()]
        self.assertEqual(files, ["new.py"])

    def test_every_write_tool_refuses_the_mirror(self):
        p = f"{bridge.BACKUP_DIRNAME}/server/app.py"
        for tool, args in (("write_file", {"path": p}), ("append_file", {"path": p}),
                           ("replace_in_file", {"path": p}), ("delete", {"path": p}), ("format", {"path": p}),
                           ("mkdir", {"path": f"{bridge.BACKUP_DIRNAME}/new"}), ("move", {"from": p, "to": "x.py"}),
                           ("copy", {"from": p, "to": p + "2"})):
            with self.subTest(tool=tool), self.assertRaisesRegex(bridge.ToolError, "READ-ONLY"):
                bridge.TOOLS[tool](args, "x")
        self.assertEqual((self.mirror / "server" / "app.py").read_text(encoding="utf-8"), "v1")

    def test_copies_of_the_mirror_are_editable(self):
        bridge.t_copy({"from": bridge.BACKUP_DIRNAME, "to": "llm-versions/a"}, "")
        bridge.t_write_file({"path": "llm-versions/a/server/app.py"}, "v2")


class Commands(BridgeTest):
    def test_destructive_commands_are_refused(self):
        for cmd in ("format c:", "rm -rf /", "rm -fr / ", "diskpart", "shutdown /s", "echo hi\nSHUTDOWN /r",
                    "reg delete HKLM\\Software"):
            with self.subTest(cmd=cmd), self.assertRaisesRegex(bridge.ToolError, "refused"):
                bridge.check_blocked(cmd)

    def test_ordinary_commands_are_allowed(self):
        for cmd in ("git status", "rm -rf ./build", "npm run format", "python -m black ."):
            with self.subTest(cmd=cmd):
                bridge.check_blocked(cmd)


class WorkspaceChoice(BridgeTest):
    def test_dangerous_folders_are_refused(self):
        for p in (Path(self.ws.anchor), Path.home(), self.project, self.project.parent, self.ws / "missing", ""):
            with self.subTest(path=str(p)), self.assertRaises(bridge.ToolError):
                bridge.validate_workspace(str(p))

    def test_project_folder_is_accepted(self):
        self.assertEqual(bridge.validate_workspace(str(self.ws)), self.ws)


class Secrets(unittest.TestCase):
    def test_sensitive_files_are_recognised(self):
        for name in ("CREDENTIALS/key.txt", "server/config.json", ".env", "a/.env", "x.token", "workspace/a.txt",
                     ".bridge/undo/1/0"):
            with self.subTest(name=name):
                self.assertTrue(bridge.SENSITIVE_RE.search(name))
        self.assertFalse(bridge.SENSITIVE_RE.search("server/bridge_server.py"))

    def test_default_config_holds_no_token(self):
        self.assertEqual(json.loads(json.dumps(bridge.DEFAULT_CONFIG))["token"], "")


if __name__ == "__main__":
    unittest.main()
