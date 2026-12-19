"""Portable profiles, state, network policy, and a simulated installer transaction."""

import contextlib
import hashlib
import json
import os
import stat
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import controller as c
import worker as w
from fixtures import DOC, profile, snapshot

import install

BASE = Path(__file__).resolve().parents[1]


class Profiles(unittest.TestCase):
    def test_pinned_endpoint(self):
        cfg = profile(server="192.0.2.42", tailscale=True)
        self.assertEqual(cfg.repository, "sftp:backup@192.0.2.42:/backups/laptop")
        self.assertEqual(cfg.port, 2222)
        with patch.object(w, "PROFILE", cfg), patch.object(w, "cmd", return_value='[{"dev":"enp1"}]'):
            with self.assertRaisesRegex(w.Problem, "nas"):
                w.nas_route()
        with patch.object(w, "PROFILE", profile()), patch.object(w, "cmd") as call:
            w.nas_online()
            call.assert_not_called()

    def test_reject_unsafe_and_unknown_options(self):
        for key, value in (
            ("owner", "root/other"),
            ("user", "-i"),
            ("user", "backup@test"),
            ("server", "host -oProxyCommand=foo"),
            ("host", "-x"),
            ("server", "localhost;echo"),
            ("port", False),
            ("port", 0),
            ("port", 65536),
            ("path", "../escape"),
            ("path", "/a/../etc"),
            ("credentials", "/home/demo"),
            ("credentials", "/etc/ssh"),
            ("credentials", "/home/elsewhere/.keys/backup"),
            ("destination", "<img>"),
            ("source", "src\n"),
            ("source", "x" * 25),
            ("tailscale", True),
            ("tailscale", "false"),
            ("repository_id", "a" * 63),
            ("known_hosts_sha256", "z" * 64),
            ("extra_args", []),
            ("password", "plaintext"),
            ("exclude", ["/etc"]),
            ("exclude", ["/home/demo/**"]),
            ("sample_files", ["/etc/shadow\n--stdin"]),
            ("check_paths", ["relative"]),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                profile(**{key: value})

    def test_power_and_ac(self):
        with tempfile.TemporaryDirectory() as tmp:
            supplies = Path(tmp)
            w.power(True, supplies)
            battery = supplies / "BAT9"
            battery.mkdir()
            (battery / "type").write_text("Battery")
            (battery / "capacity").write_text("20")
            with self.assertRaisesRegex(w.Problem, "battery"):
                w.power(False, supplies)
            (battery / "capacity").write_text("21")
            w.power(False, supplies)
            with self.assertRaisesRegex(w.Problem, "power"):
                w.power(True, supplies)
            adapter = supplies / "AC_ADAPTER"
            adapter.mkdir()
            (adapter / "type").write_text("Mains")
            (adapter / "online").write_text("1")
            w.power(True, supplies)

    def test_modem_selection_is_conservative(self):
        devices = {"wl-test": ["wifi", "connected"], "cell-one": ["gsm", "connected"]}
        routes = [{"dev": "wl-test"}, {"dev": "wwan9"}]
        self.assertEqual(w.policy(routes, devices, False, True)[1], "cell-one")
        devices["cell-two"] = ["gsm", "connected"]
        with self.assertRaisesRegex(w.Problem, "mobile"):
            w.policy(routes, devices, False, True)
        with self.assertRaisesRegex(w.Problem, "mobile"):
            w.policy(routes, {"wl-test": devices["wl-test"]}, False, True)

    def test_credential_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            keys = root / "keys"
            dest = root / "session"
            keys.mkdir(mode=0o700)
            dest.mkdir(mode=0o700)
            key = keys / "known_hosts"
            key.write_bytes(b"synthetic public fixture")
            cfg = replace(
                profile(),
                uid=os.getuid(),
                credentials=keys,
                known_hosts_sha256=hashlib.sha256(key.read_bytes()).hexdigest(),
            )
            with patch.object(w, "PROFILE", cfg):
                key.chmod(0o644)
                with self.assertRaisesRegex(w.Problem, "credentials"):
                    w.credential(key.name, dest)
                key.chmod(0o600)
                w.credential(key.name, dest)
                self.assertEqual(key.read_bytes(), (dest / key.name).read_bytes())
                key.write_bytes(b"changed")
                with self.assertRaisesRegex(w.Problem, "credentials"):
                    w.credential(key.name, dest)
                (keys / "id_ed25519").symlink_to(key)
                with self.assertRaises(OSError):
                    w.credential("id_ed25519", dest)
            link = root / "link"
            link.symlink_to(keys)
            with patch.object(w, "PROFILE", replace(cfg, credentials=link)):
                with self.assertRaises(OSError):
                    w.credential("known_hosts", dest)

    def test_first_run_never_claims_success(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(c, "STATE", Path(tmp) / "state"),
            patch.object(c, "STATUS", Path(tmp) / "status"),
            patch.object(c.os, "fchown"),
        ):
            app = c.Controller(profile())
            self.assertIsNone(app.s["last"])
            self.assertEqual(c.due_at(app.s), 1)
            app.finish("offline", {})
            view = json.loads(c.STATUS.read_text())
            self.assertIsNone(view["last"])
            self.assertEqual(view["recent"], [])
            self.assertEqual(view["source"], "Laptop")
            self.assertNotIn("identity", view)
            self.assertNotIn(DOC["server"], c.STATUS.read_text())
            self.assertNotIn(DOC["repository_id"], c.STATUS.read_text())
            self.assertEqual(stat.S_IMODE(c.STATE.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(c.STATUS.stat().st_mode), 0o640)
            with self.assertRaisesRegex(ValueError, "different profile"):
                c.Controller(profile(host="another-host"))
            app.finish("", dict(last=snapshot(), recent=[snapshot()], count=1))
            self.assertTrue(c.Controller(profile()).s["last"])


class Installer(unittest.TestCase):
    def test_package_scope(self):
        files = install.sources(BASE)
        self.assertEqual(set(files), install.EXPECTED)
        self.assertNotIn("profile.json", files)
        with self.assertRaisesRegex(ValueError, "Unexpected installer"):
            install.validate(dict(files, unexpected="bad"), DOC)

    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.target = root / "lib"
        self.config = root / "config/profile.json"
        self.unit = root / "omarchy-vault.service"
        self.saved_cwd = os.getcwd()
        self.addCleanup(os.chdir, self.saved_cwd)
        self.addCleanup(os.umask, os.umask(0o077))
        stack.enter_context(patch.dict(os.environ))
        for key, val in [
            ("TARGET", self.target),
            ("CONFIG", self.config),
            ("UNIT", self.unit),
            ("STAMP", self.target / ".vault-install"),
            ("STATUS", root / "status"),
        ]:
            stack.enter_context(patch.object(install, key, val))
        stack.enter_context(patch.object(install.os, "geteuid", return_value=0))
        stack.enter_context(patch.object(install, "safe_dir"))
        stack.enter_context(patch.object(install, "system_state", return_value=True))
        self.run_command = stack.enter_context(patch.object(install, "run"))
        self.wait = stack.enter_context(patch.object(install, "wait_ready"))
        self.stack = stack

    def test_new_install_rollback(self):
        self.stack.enter_context(patch.object(install, "validate", return_value=profile()))
        self.wait.side_effect = RuntimeError("failed to start")
        with self.assertRaisesRegex(RuntimeError, "failed to start"):
            install.deploy(install.sources(BASE), DOC)
        self.assertFalse(self.unit.exists())
        self.assertFalse(self.target.exists())
        self.assertFalse(self.config.exists())
        self.run_command.assert_any_call("systemctl", "disable", self.unit.name)

    def test_restore_previous_files_after_update_failure(self):
        self.stack.enter_context(patch.object(install, "validate", return_value=profile()))
        files = install.sources(BASE)
        install.deploy(files, DOC)
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.target / "ctl").stat().st_mode), 0o755)
        original = self.config.read_bytes()
        self.wait.side_effect = RuntimeError("failed to start")
        # Simulate root-owned managed files in this unprivileged fixture.
        original_lstat = Path.lstat

        def owner(path):
            fields = list(original_lstat(path))
            fields[4] = 0
            return os.stat_result(fields)

        with patch.object(Path, "lstat", owner), self.assertRaisesRegex(RuntimeError, "failed to start"):
            install.deploy({**files, "ctl": "version 2"}, {**DOC, "destination": "Other NAS"})
        self.assertEqual((self.target / "ctl").read_text(), files["ctl"])
        self.assertEqual(self.config.read_bytes(), original)
        self.run_command.assert_any_call("systemctl", "start", self.unit.name)


if __name__ == "__main__":
    unittest.main()
