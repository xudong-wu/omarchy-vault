"""Exercise snapshot sequencing in a disposable tree, without any mount or block device writes."""

import contextlib
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import controller as c
import worker as w
from fixtures import profile


class Capture(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.stack = stack
        self.tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stage = self.tmp / "staging"
        self.source = self.tmp / "source"
        self.source.mkdir()
        for key, val in (
            ("PROFILE", replace(profile(), home=self.source)),
            ("RUN", self.tmp),
            ("MARKER", self.tmp / "marker"),
            ("STAGE", stage),
            ("ROOT", stage / "root"),
            ("META", self.tmp / "notes"),
            ("MOBILE", self.tmp / "mobile.json"),
        ):
            stack.enter_context(patch.object(w, key, val))
        self.cmd = stack.enter_context(patch.object(w, "cmd"))
        self.stack.enter_context(patch.object(w, "emit"))
        self.stack.enter_context(patch.object(w, "PACKAGE_LOCK", self.tmp / "package.lock"))
        self.stack.enter_context(patch.object(w, "LIB", Path(__file__).resolve().parents[1] / "engine"))

    def test_layout_validates_disk_bounds_and_namespace(self):
        fsid = "12345678-1111-2222-3333-444444444444"
        answers = [
            "btrfs /@ " + fsid,
            "btrfs /@home " + fsid,
            "vfat /",
            "/dev/vda1",
            "/dev/vda",
            "/\0/home\0/var/lib/machines\0",
            "/home\0",
        ]
        self.stack.enter_context(patch.object(Path, "is_block_device", return_value=True))
        self.stack.enter_context(patch.object(w.os, "readlink", side_effect=lambda name: str(name)))
        usage = self.stack.enter_context(
            patch.object(w.shutil, "disk_usage", return_value=SimpleNamespace(free=22 * w.GIB))
        )
        self.cmd.side_effect = answers
        w.layout()
        for index, bad in [
            (0, "ext4 / " + fsid),
            (1, answers[0]),
            (1, "btrfs /@home " + fsid.replace("1111", "bbbb")),
            (2, "btrfs /@boot"),
            (3, "unknown"),
            (4, "/dev/vda\n/dev/vdb"),
            (5, "/\0/unknown\0"),
            (6, "/home/demo/data\0"),
        ]:
            with self.subTest(index=index, value=bad):
                changed = answers.copy()
                changed[index] = bad
                self.cmd.side_effect = changed
                with self.assertRaisesRegex(w.Problem, "layout"):
                    w.layout()
        self.cmd.side_effect = answers
        usage.return_value.free = 4 * w.GIB
        with self.assertRaisesRegex(w.Problem, "space"):
            w.layout()

    def test_snapshot_and_mount_must_be_read_only(self):
        dest = self.tmp / "dest"
        dest.mkdir()
        self.cmd.side_effect = ["", "ro=false"]
        with self.assertRaisesRegex(w.Problem, "layout"):
            w.snap("/home", dest)
        self.cmd.side_effect = ["", "", "rw,relatime", ""]
        with self.assertRaisesRegex(w.Problem, "layout"), contextlib.ExitStack() as mounts:
            w.bind(self.source, dest, mounts)
        self.assertEqual(self.cmd.call_args.args[:2], ("umount", dest))
        alias = self.tmp / "link"
        alias.symlink_to(dest)
        with self.assertRaisesRegex(w.Problem, "layout"), contextlib.ExitStack() as mounts:
            w.bind(self.source, alias, mounts)

    def fake_capture(self, changed=False, missing_efi=False):
        (self.source / "home").mkdir()
        (self.source / "var/lib/machines").mkdir(parents=True)
        (self.source / "var/lib/portables").mkdir()
        self.stack.enter_context(patch.object(w, "SOURCE", self.source))
        self.stack.enter_context(patch.object(w, "boot_disk", return_value="/dev/vda"))
        real_stat = Path.stat

        def snapshot_stat(path, *args, **kwargs):
            info = list(real_stat(path, *args, **kwargs))
            if path in (
                self.source / "home",
                self.source / "var/lib/machines",
                w.ROOT,
                w.STAGE / "machines",
                w.STAGE / "home",
            ):
                info[1] = 256
            if path in (w.STAGE, w.META):
                info[4] = 0
            return os.stat_result(info)

        self.stack.enter_context(patch.object(Path, "stat", snapshot_stat))
        self.stack.enter_context(
            patch.object(Path, "lstat", lambda path: snapshot_stat(path, follow_symlinks=False))
        )

        def fake(*cmd, **kwargs):
            if cmd[0] == "rsync":
                (Path(cmd[3]) / ("file" if missing_efi else "test.efi")).write_bytes(b"test EFI")
            if cmd[:3] == ("btrfs", "subvolume", "snapshot"):
                cmd[-1].mkdir()
                if cmd[-1] == w.ROOT:
                    for name in ("boot", "home", "var/lib/machines"):
                        (w.ROOT / name).mkdir(parents=True)
            if cmd[:3] == ("btrfs", "subvolume", "delete"):
                path = cmd[-1]
                self.assertEqual(path.parent, w.STAGE)
                if path == w.ROOT:
                    for name in ("boot", "home", "var/lib/machines", "var/lib", "var"):
                        (w.ROOT / name).rmdir()
                path.rmdir()
            if cmd[:2] == ("btrfs", "property"):
                return "ro=true"
            if cmd[:2] == ("findmnt", "-n"):
                return "ro,relatime"
            return "recorded"

        self.cmd.side_effect = fake
        original = w.tree_hash

        def hashes(path):
            if path == self.source / "boot":
                return {} if changed else original(w.STAGE / "efi")
            return original(path)

        self.stack.enter_context(patch.object(w, "tree_hash", side_effect=hashes))

    def test_captures_required_and_optional_subvolumes_then_cleans(self):
        self.fake_capture()
        with contextlib.ExitStack() as mounts:
            self.assertEqual(w.capture(mounts), ["home", "var/lib/machines"])
            self.assertTrue(w.MARKER.is_file())
            self.assertIn("test.efi", json.loads((w.META / "boot-sha256.json").read_text()))
            self.assertTrue((w.META / "README.txt").is_file())
        unmounts = [args.args[1] for args in self.cmd.call_args_list if args.args[0] == "umount"]
        self.assertEqual(unmounts, [w.ROOT / "boot", w.ROOT / "var/lib/machines", w.ROOT / "home"])
        w.clean_stage()
        self.assertFalse(any(path.exists() for path in (w.STAGE, w.META, w.MARKER)))
        self.assertTrue((self.source / "home").exists())

    def test_boot_changed_mid_capture(self):
        self.fake_capture(changed=True)
        with self.assertRaisesRegex(w.Problem, "maintenance"), contextlib.ExitStack() as mounts:
            w.capture(mounts)
        self.assertEqual(w.recovery(), 0)
        self.assertFalse(w.MARKER.exists())

    def test_no_efi_file_aborts_before_any_snapshot(self):
        self.fake_capture(missing_efi=True)
        with self.assertRaisesRegex(w.Problem, "layout"), contextlib.ExitStack() as mounts:
            w.capture(mounts)
        self.assertFalse(w.ROOT.exists())
        self.assertEqual(w.recovery(), 0)

    def test_package_transaction_prevents_snapshot(self):
        self.fake_capture()
        w.PACKAGE_LOCK.touch()
        with self.assertRaisesRegex(w.Problem, "maintenance"), contextlib.ExitStack() as mounts:
            w.capture(mounts)
        self.assertFalse(w.ROOT.exists())

    def test_cleanup_refuses_unexpected_session_paths(self):
        session = self.tmp / "session-01234567"
        session.mkdir(mode=0o700)
        for name in (*w.FILES, "excludes"):
            (session / name).touch()
        trap = self.tmp / "outside"
        trap.write_text("untouched")
        (session / "link").symlink_to(trap)
        self.assertEqual(w.recovery(), 1)
        self.assertEqual(trap.read_text(), "untouched")
        self.assertTrue((session / "known_hosts").exists())
        (session / "link").unlink()
        self.assertEqual(w.recovery(), 0)
        self.assertFalse(session.exists())

    def test_unmanaged_mobile_links_and_synthetic_nmcli(self):
        self.cmd.side_effect = [
            '[{"dev":"wlp1"}]',
            '[{"dev":"wwan9"}]',
            "wlp1:wifi:connected\nmodemX:gsm:connected\nbad:ignored\ninvalid device:tun:connected\n",
            "no (guessed)",
        ]
        with patch.object(w, "power"):
            self.assertEqual(w.permitted(c.DEFAULTS, initial=True), ("wifi", "modemX"))

    def test_guard_stops_if_pinned_peer_route_disappears(self):
        session = w.Session.__new__(w.Session)
        session.network_check = 0
        session.cfg = c.DEFAULTS
        session.via = ""
        with (
            patch.object(w, "permitted", return_value=("wifi", False)),
            patch.object(w, "nas_route", side_effect=[None, w.Problem("nas")]),
        ):
            session.guard()
            self.assertEqual(session.via, "wifi")
            session.guard()
            with self.assertRaisesRegex(w.Problem, "nas"):
                session.guard(True)
        with patch.object(w, "stopping", False):
            w.stopping_requested()
            with self.assertRaisesRegex(w.Problem, "cancelled"):
                session.guard()

    def test_tailscale_peer_must_be_online(self):
        w.PROFILE = profile(server="192.0.2.1", tailscale=True)
        for online in (False, True):
            self.cmd.side_effect = [
                '[{"dev":"tailscale0"}]',
                json.dumps(dict(Peer={"peer": dict(Online=online, TailscaleIPs=["192.0.2.1"])})),
            ]
            if online:
                w.nas_online()
            else:
                with self.assertRaisesRegex(w.Problem, "nas"):
                    w.nas_online()


if __name__ == "__main__":
    unittest.main()
