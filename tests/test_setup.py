"""Test offline setup, operator error handling and installation without elevation."""

import contextlib
import hashlib
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_config
from fixtures import DOC, profile

import configure
import install


class Setup(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.stack = stack
        self.addCleanup(stack.close)
        self.addCleanup(os.umask, os.umask(0o077))
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.directory = self.home / ".local/share/omarchy-vault"
        self.directory.mkdir(parents=True, mode=0o700)
        for name in vault_config.FILES:
            (self.directory / name).write_text("fixture " + name)
        self.target = self.home / ".local/state/omarchy-vault/profile.json"
        self.uid = os.getuid()
        self.account = SimpleNamespace(pw_dir=str(self.home), pw_uid=self.uid, pw_name="demo")
        self.data = {
            **DOC,
            "credentials": str(self.directory),
            "known_hosts_sha256": hashlib.sha256(
                (self.directory / "known_hosts").read_bytes()
            ).hexdigest(),
        }
        self.stdout = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def setup_answers(self, verified="yes", tail="n"):
        answers = [
            "laptop",
            DOC["server"],
            tail,
            DOC["user"],
            str(DOC["port"]),
            DOC["path"],
            "",
            verified,
            "Laptop",
            "Home NAS",
            DOC["repository_id"],
        ]
        with (
            patch.object(configure.pwd, "getpwuid", return_value=self.account),
            patch("builtins.input", side_effect=answers),
            patch.object(configure.config, "parse") as parse,
        ):
            configure.main()
            parse.assert_called_once()

    def test_setup_is_offline_and_never_writes_secret_values(self):
        with patch.object(install.subprocess, "run") as call:
            self.setup_answers()
            call.assert_not_called()
        self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.target.parent.stat().st_mode), 0o700)
        doc = json.loads(self.target.read_text())
        for key, value in self.data.items():
            self.assertEqual(doc[key], value)
        for name in vault_config.FILES:
            self.assertNotIn("fixture " + name, self.target.read_text() + self.stdout.getvalue())
        with self.assertRaisesRegex(SystemExit, "already exists"):
            self.setup_answers()

    def test_requires_verified_key(self):
        with self.assertRaisesRegex(SystemExit, "Verify the host"):
            self.setup_answers(verified="no")
        self.assertFalse(self.target.exists())
        with self.assertRaisesRegex(SystemExit, "Enter y or n"):
            self.setup_answers(tail="uncertain")

    def test_setup_rejects_unsafe_credential_files(self):
        file = self.directory / "id_ed25519"
        file.chmod(0o644)
        with self.assertRaisesRegex(SystemExit, "permissions"):
            self.setup_answers()
        file.chmod(0o600)
        os.link(file, self.home / "unsafe-copy")
        with self.assertRaisesRegex(SystemExit, "permissions"):
            self.setup_answers()
        self.assertFalse(self.target.exists())

    def test_offline_checks(self):
        from dataclasses import replace

        self.setup_answers()
        cfg = replace(
            profile(), credentials=self.directory, known_hosts_sha256=self.data["known_hosts_sha256"]
        )
        with (
            patch.object(install, "validate", return_value=cfg),
            patch.object(sys, "argv", ["install.py", "--check", str(self.target)]),
            patch.object(install, "deploy") as deploy,
        ):
            install.main()
            self.assertIn("No connection made", self.stdout.getvalue())
            (self.directory / "known_hosts").write_text("tampered")
            with self.assertRaises(SystemExit):
                install.main()
            (self.directory / "repository.pass").chmod(0o644)
            with self.assertRaises(SystemExit):
                install.main()
            self.target.chmod(0o644)
            with self.assertRaises(SystemExit):
                install.main()
            deploy.assert_not_called()

    def test_reject_profile_inside_checkout(self):
        with (
            patch.object(
                sys,
                "argv",
                [
                    "install.py",
                    "--check",
                    str(install.Path(install.__file__).resolve().parent / "profile.json"),
                ],
            ),
            self.assertRaises(SystemExit),
        ):
            install.main()

    def test_validate_real_bundle_and_optional_tools(self):
        files = install.sources(Path(install.__file__).parent)
        account = SimpleNamespace(pw_dir="/home/demo", pw_uid=4242, pw_gid=4242)
        with (
            patch.dict(sys.modules),
            patch.object(configure.pwd, "getpwnam", return_value=account),
            patch.object(
                install.shutil, "which", side_effect=lambda tool: tool if tool != "tailscale" else None
            ),
        ):
            self.assertEqual(install.validate(files, DOC).uid, 4242)
            with self.assertRaisesRegex(RuntimeError, "Missing tailscale"):
                install.validate(files, {**DOC, "tailscale": True, "server": "192.0.2.9"})
            with self.assertRaises(SyntaxError):
                install.validate({**files, "ctl": "def invalid!"}, DOC)

    def test_root_profile_must_be_private(self):
        fake = self.home / "profile.json"
        fake.write_text(json.dumps(DOC))
        with (
            patch.object(vault_config, "CONFIG", fake),
            patch.object(vault_config, "parse", return_value=profile()),
        ):
            with self.assertRaisesRegex(ValueError, "permissions"):
                vault_config.load()
            original = os.fstat

            def as_root(fd):
                raw = list(original(fd))
                raw[4] = 0
                return os.stat_result(raw)

            with patch.object(os, "fstat", side_effect=as_root):
                self.assertEqual(vault_config.load(), profile())
                fake.chmod(0o644)
                with self.assertRaisesRegex(ValueError, "permissions"):
                    vault_config.load()

    def test_unsafe_directory_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "Unsafe installation"):
            install.safe_dir(self.home)

    def test_installer_is_not_self_elevating(self):
        with self.assertRaisesRegex(SystemExit, "requires root"):
            install.deploy({}, DOC)

    def test_readiness_requires_live_socket_and_matching_profile(self):
        cfg = profile()
        status = self.home / "status.json"
        status.write_text(json.dumps(dict(source=cfg.source, destination=cfg.destination)))
        with (
            patch.object(install, "STATUS", status),
            patch.object(install.time, "sleep"),
            patch.object(install, "run") as run,
        ):
            with self.assertRaisesRegex(RuntimeError, "startup errors"):
                install.wait_ready(cfg)
            run.assert_not_called()
            with patch.object(Path, "is_socket", return_value=True):
                self.assertEqual(install.wait_ready(cfg)["source"], cfg.source)
                self.assertEqual(run.call_count, 2)
                with self.assertRaisesRegex(RuntimeError, "startup errors"):
                    install.wait_ready(profile(destination="Other"))


if __name__ == "__main__":
    unittest.main()
