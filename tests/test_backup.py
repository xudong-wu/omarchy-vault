"""Run without administrator access. No writes to the NAS, devices or system configuration."""

import contextlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import controller as c
import worker as w
from fixtures import profile, snapshot

lib = Path(__file__).resolve().parents[1] / "engine"


def fixture():
    return c.initial(snapshot())


class Policy(unittest.TestCase):
    wifi = {"wlan0": ["wifi", "connected"]}
    lte = {"modem_test": ["gsm", "connected"]}

    def test_wifi(self):
        self.assertEqual(
            w.policy([{"dev": "wlan0"}], self.wifi, False, True), ("wifi", False, {"wlan0"})
        )

    def test_only_cell(self):
        with self.assertRaisesRegex(w.Problem, "mobile"):
            w.policy([{"dev": "wwan0"}], self.lte, False, True)
        self.assertEqual(w.policy([{"dev": "wwan0"}], self.lte, True, False), ("mobile", False, set()))

    def test_dual(self):
        routes = [{"dev": "wlan0"}, {"dev": "wwan0"}]
        devices = self.wifi | self.lte
        self.assertEqual(w.policy(routes, devices, False, True)[:2], ("wifi", "modem_test"))
        with self.assertRaisesRegex(w.Problem, "mobile"):
            w.policy(routes, devices, False, False)
        self.assertEqual(w.policy(routes, devices, True, False)[:2], ("mixed", False))
        self.assertTrue(w.policy([{"dev": "wlan0"}], devices, False, True)[1])

    def test_ethernet_and_unknown(self):
        self.assertEqual(
            w.policy([{"dev": "enp0s2"}], {"enp0s2": ["ethernet", "connected"]}, False, True)[0], "lan"
        )
        for routes in ([], [{"dev": "wlan0"}, {"dev": "tun8"}]):
            with self.assertRaisesRegex(w.Problem, "offline"):
                w.policy(routes, self.wifi, False, True)

    def test_metered_wifi(self):
        with (
            patch.object(w, "power"),
            patch.object(w, "network", return_value=([{"dev": "wlan0"}], self.wifi)),
            patch.object(w, "cmd", return_value="yes (guessed)"),
        ):
            with self.assertRaisesRegex(w.Problem, "metered"):
                w.permitted(c.DEFAULTS)
            self.assertEqual(w.permitted({**c.DEFAULTS, "cellular": True})[0], "wifi")

    def test_reconnect_on_errors(self):
        uid = "12345678-0000-1111-2222-123456789abc"
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(w, "MOBILE", Path(tmp) / "mobile.json"),
            patch.object(w, "MARKER", Path(tmp) / "marker"),
            patch.object(w, "RUN", Path(tmp)),
            patch.object(w, "mobile_id", side_effect=[uid, "--", uid]),
            patch.object(w, "emit") as out,
            patch.object(w, "permitted", side_effect=[("wifi", "modem_test"), ("wifi", False)]),
            patch.object(w, "nas_online"),
            patch.object(w, "nas_route"),
            patch.object(w, "layout"),
            patch.object(w, "cmd") as command,
            patch.object(w, "Session") as session,
            patch.object(w.subprocess, "Popen") as popen,
        ):
            popen.return_value.poll.return_value = None
            session.return_value.run_backup.side_effect = w.Problem("transfer")
            w.perform(c.DEFAULTS)
            self.assertEqual(command.call_count, 2)
            self.assertIn("disconnect", command.call_args_list[0].args)
            self.assertIn(uid, command.call_args_list[1].args)
            self.assertFalse(w.MOBILE.exists())
            self.assertEqual(out.call_args.kwargs["reason"], "transfer")
            popen.return_value.stdin.close.assert_called_once()

    def test_never_connect_unused_modem(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(w, "MOBILE", Path(tmp) / "none"),
            patch.object(w, "cmd") as command,
        ):
            w.reconnect()
            command.assert_not_called()

    def test_recovery_respects_user_selected_profile(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(w, "MOBILE", Path(tmp) / "mobile"),
            patch.object(w, "emit"),
            patch.object(w, "cmd") as command,
            patch.object(w, "mobile_id", return_value="12345678-0000-1111-2222-123456789abc"),
        ):
            w.MOBILE.write_text(
                json.dumps({"device": "modem_test", "uuid": "12345678-0000-1111-2222-123456789abb"})
            )
            w.reconnect()
            command.assert_not_called()

    def test_refuse_unowned_staging(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(w, "MARKER", Path(tmp) / "marker"),
            patch.object(w, "STAGE", Path(tmp)),
            patch.object(w, "cmd") as command,
        ):
            with self.assertRaisesRegex(w.Problem, "busy"):
                w.clean_stage()
            command.assert_not_called()


class Control(unittest.TestCase):
    def setUp(self):
        state = fixture()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path = Path(self.tmp.name) / "state.json"
        path.write_text(json.dumps(state))
        for name, val in [("STATE", path), ("RUN", Path(self.tmp.name))]:
            mod = patch.object(c, name, val)
            mod.start()
            self.addCleanup(mod.stop)
        self.app = c.Controller(profile())
        self.app.publish = lambda *a, **k: None

    def test_schedule(self):
        s = self.app.s
        self.assertEqual(c.due_at(s), s["last"]["end"] + 21600)
        self.assertEqual(self.app.command({"op": "set", "key": "enabled", "value": False}), "ok")
        self.assertEqual(c.due_at(s), 0)
        self.assertEqual(self.app.command({"op": "set", "key": "hours", "value": 168}), "ok")
        self.assertEqual(self.app.command({"op": "set", "key": "enabled", "value": True}), "ok")
        self.assertEqual(c.due_at(s), s["last"]["end"] + 604800)

    def test_control_surface(self):
        for k, v in [
            ("cellular", 1),
            ("hours", True),
            ("hours", -1),
            ("alert", 1),
            ("limit", 100000),
            ("repo", "/tmp"),
            ("hours", "6"),
            ("hours", 2.0),
            ("enabled", None),
            ("limit", {}),
            ("h", []),
        ]:
            self.assertEqual(self.app.command({"op": "set", "key": k, "value": v}), "invalid")
        for obj in [
            None,
            {},
            ["start"],
            {"op": "start", "command": "x"},
            {"op": "purge"},
            {"op": "shell"},
        ]:
            self.assertEqual(self.app.command(obj), "invalid")
        self.app.busy = True
        self.assertEqual(self.app.command({"op": "start"}), "busy")
        self.assertEqual(self.app.s["settings"], c.DEFAULTS)

    def test_retry_and_success(self):
        old = self.app.s["last"]
        self.app.finish("mobile", {})
        self.assertEqual(self.app.s["last"], old)
        self.assertLessEqual(self.app.s["retry"] - c.now(), 120)
        self.assertEqual(self.app.s["failures"], 0)
        self.app.finish("transfer", {})
        self.assertEqual(self.app.s["failures"], 1)
        self.app.finish("", dict(last=old, recent=[old], count=1))
        self.assertEqual(self.app.s["retry"], 0)
        self.assertEqual(self.app.s["reason"], "")

    def test_cancel_does_not_restart_immediately(self):
        self.app.s["finished"] = 1
        self.app.finish("cancelled", {})
        self.assertGreater(c.due_at(self.app.s), c.now() + 21597)

    def test_crash(self):
        self.app.s["inflight"] = True
        c.write_json(c.STATE, self.app.s)
        other = c.Controller(profile())
        self.assertEqual(other.s["reason"], "interrupted")
        self.assertGreater(other.s["retry"], c.now())


class LocalIntegration(unittest.TestCase):
    def test_disposable_repo(self):
        self.exercise_repo()

    def test_disposable_sftp_repo(self):
        # OpenSSH speaks SFTP over stdin/stdout. No SSH listener, sockets, NAS or personal keys.
        server = next(
            (
                p
                for p in (Path("/usr/lib/ssh/sftp-server"), Path("/usr/lib/openssh/sftp-server"))
                if p.is_file()
            ),
            None,
        )
        if not server:
            self.skipTest("OpenSSH sftp-server missing")
        self.exercise_repo(server)

    def exercise_repo(self, server=None):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            tmp = Path(tmp)
            run = tmp / "session"
            base = tmp / "source"
            stage = tmp / "stage"
            root = stage / "root"
            meta = root / ".omarchy-vault-recovery"
            cache = tmp / "cache"
            for name, path in [("ROOT", root), ("STAGE", stage), ("META", meta), ("LIB", lib)]:
                stack.enter_context(patch.object(w, name, path))
            for p in (
                run,
                base,
                root,
                meta,
                cache,
                root / "home",
                root / "var/lib/machines",
                root / "var/lib/portables",
            ):
                p.mkdir(parents=True, exist_ok=True)
            for name in [
                "usr/bin/bash",
                "etc/fstab",
                "boot/EFI/boot/test.efi",
                "home/demo/.config/omarchy/shell.json",
                "home/demo/.cache/sample",
                "home/demo/Documents/report.md",
                "home/demo/Documents/日本語.txt",
                "home/demo/Private/ignored.txt",
                "home/demo/.config/Browser/Profile 1/Cache/file",
                "home/demo/Documents/cache/keep.txt",
                "home/demo/Documents/Report [1].md",
                "home/demo/.local/share/omarchy-vault/known_hosts",
                "home/demo/.local/share/omarchy-vault/id_ed25519",
                "home/demo/.local/share/omarchy-vault/repository.pass",
                "etc/omarchy-vault/profile.json",
                "home/demo/.local/state/omarchy-vault/profile.json",
                ".omarchy-vault-recovery/disk-layout.sfdisk",
                ".omarchy-vault-recovery/packages.txt",
                "home/demo/src/repo/cache/main.c",
                "var/lib/omarchy-vault/state.json",
                "var/log/file",
                "swap/swapfile",
            ]:
                f = root / name
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_bytes(os.urandom(500))
            (root / "usr/bin/bash").write_bytes(os.urandom(2 * 1024**2))
            pw = run / "test.pass"
            pw.write_text(secrets.token_hex(32))
            repo = [
                "/usr/bin/restic",
                "-r",
                str(tmp / "restic"),
                "-p",
                str(pw),
                "--cache-dir",
                str(cache),
            ]
            if server:
                repo[2] = "sftp:local:" + str(tmp / "restic")
                repo.extend(["-o", "sftp.command=" + str(server)])
            # Ignore ambient Restic variables, including the user's real repository and password.
            stack.enter_context(
                patch.dict(
                    os.environ, {"PATH": "/usr/bin", "LC_ALL": "C.UTF-8", "HOME": str(tmp)}, clear=True
                )
            )
            subprocess.run(
                repo + ["init", "--repository-version", "2"],
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=60,
            )
            rid = json.loads(subprocess.check_output(repo + ["cat", "config"]))["id"]
            stack.enter_context(
                patch.object(
                    w,
                    "PROFILE",
                    profile(
                        repository_id=rid,
                        exclude=["/home/demo/Private"],
                        check_paths=["/home/demo/Documents/cache"],
                        sample_files=["/home/demo/Documents/report.md"],
                    ),
                )
            )
            stack.enter_context(patch.object(w, "credential"))
            stack.enter_context(patch.object(w, "capture", return_value=[p for p, _ in w.SUBVOLS]))
            stack.enter_context(patch.object(w, "clean_stage"))
            stack.enter_context(patch.object(w.Session, "guard"))
            stack.enter_context(patch.object(w, "emit"))
            session = w.Session(dict(**c.DEFAULTS, checked=0), run)
            self.assertIn("sftp:backup@backup.example.org:/backups/laptop", session.client)
            self.assertIn("-p 2222 -s backup@backup.example.org sftp", " ".join(session.client))
            self.assertIn("StrictHostKeyChecking=yes", " ".join(session.client))
            session.client = repo
            original = w.PROFILE
            w.PROFILE = replace(original, repository_id="d" * 64)
            with self.assertRaisesRegex(w.Problem, "config"):
                session.run_backup()
            w.PROFILE = original
            result = session.run_backup()
            self.assertEqual(result["count"], 1)
            self.assertGreater(result["stored"], 0)
            self.assertGreater(result["last"]["samples"], 3)
            self.assertGreater(result["checked"], 0)
            names = subprocess.check_output(repo + ["ls", "latest"], text=True)
            self.assertIn("/home/demo/src/repo/cache/main.c", names)
            self.assertNotIn("id_ed25519", names)
            self.assertNotIn("profile.json", names)
            self.assertNotIn("known_hosts", names)
            self.assertNotIn("ignored.txt", names)
            self.assertNotIn("Profile 1/Cache", names)
            self.assertIn("Documents/cache/keep.txt", names)
            self.assertIn("日本語.txt", names)
            self.assertIn("Report [1].md", names)
            self.assertEqual(
                (stage / "verify/home/demo/Documents/report.md").read_bytes(),
                (root / "home/demo/Documents/report.md").read_bytes(),
            )
            self.assertNotIn("repository.pass", names)
            self.assertNotIn("/.cache/sample", names)
            self.assertNotIn("swapfile", names)
            self.assertNotIn("/var/lib/omarchy-vault", names)
            (stage / "verify").rename(stage / "verify1")
            (root / "home/demo/Documents/report.md").write_text("updated")
            session.cfg["checked"] = result["checked"]
            result2 = session.run_backup()
            self.assertEqual(result2["count"], 2)
            self.assertGreater(result2["last"]["unchanged"], 3)
            self.assertLess(result2["last"]["added"], result["last"]["added"])
            self.assertEqual(result2["last"]["changed"], 1)
            self.assertEqual(result2["checked"], result["checked"])
            self.assertEqual((stage / "verify/home/demo/Documents/report.md").read_text(), "updated")
            self.assertNotEqual(
                (stage / "verify1/home/demo/Documents/report.md").read_bytes(),
                (stage / "verify/home/demo/Documents/report.md").read_bytes(),
            )
            # Retain both versions, then deliberately test the wrong one against today's source.
            (stage / "verify").rename(stage / "verify2")
            with self.assertRaisesRegex(w.Problem, "restore"):
                session.verify(result["last"]["id"])
            self.assertEqual((root / "home/demo/Documents/report.md").read_text(), "updated")
            self.assertFalse(subprocess.check_output(repo + ["list", "locks"], timeout=30).strip())
            self.assertIn(result["last"]["id"], [r["id"] for r in result2["recent"]])


if __name__ == "__main__":
    unittest.main()
