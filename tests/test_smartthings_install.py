# SPDX-License-Identifier: GPL-3.0-or-later
"""Installer tests with locally built archives in a private HOME. No network."""

import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest

TESTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS_DIR.parent))
sys.path.insert(0, str(TESTS_DIR.parent / "galaxy-buds@seuil.local"))

import install_smartthings as inst  # noqa: E402
import smartthings as st  # noqa: E402

FAKE = b"""#!/usr/bin/python3 -I
import os, sys
assert not os.environ.get("DISPLAY") and not os.environ.get("SMARTTHINGS_TOKEN")
if sys.argv[1:] == ["--version"]:
    print("3.0.1")
elif sys.argv[1:] == ["--help"]:
    print("Commands:\\n  smartthings devices\\n  smartthings scenes")
else:
    sys.exit(9)
"""


def archive(path: Path, members) -> tuple[int, str]:
    with tarfile.open(path, "w:gz") as tar:
        for info, data in members:
            tar.addfile(info, io.BytesIO(data) if data is not None else None)
    raw = path.read_bytes()
    return len(raw), hashlib.sha256(raw).hexdigest()


def regular(name="smartthings", data=FAKE, mode=0o755):
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    return info, data


class InstallerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="smartthings-install-")
        self.home = Path(self.tmp.name)
        self.paths = st.Paths(self.home)
        self.archive = self.home / "download.tgz"

    def tearDown(self):
        self.tmp.cleanup()

    def install(self, members, **kwargs):
        size, sha = archive(self.archive, members)
        return inst.install(self.paths, self.archive, size=kwargs.pop("size", size),
                            sha256=kwargs.pop("sha256", sha), **kwargs)

    def assert_not_installed(self):
        self.assertFalse(self.paths.binary.exists())
        self.assertFalse(self.paths.manifest.exists())
        self.assertEqual([p.name for p in self.paths.install.iterdir()], ["bin"])

    def test_good_install(self):
        info = self.install([regular()])
        self.assertEqual(info["reported"], "3.0.1")
        mode = self.paths.binary.lstat().st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o700)
        for directory in (self.paths.install, self.paths.binary.parent):
            self.assertEqual(stat.S_IMODE(directory.lstat().st_mode), 0o700)
        manifest = json.loads(self.paths.manifest.read_text())
        self.assertEqual(manifest["sha256"], hashlib.sha256(FAKE).hexdigest())
        self.assertEqual(manifest["size"], len(FAKE))
        self.assertEqual(stat.S_IMODE(self.paths.manifest.lstat().st_mode), 0o600)
        self.assertTrue(st.binary_present(self.paths))
        self.assertEqual(sorted(p.name for p in self.paths.install.iterdir()), ["bin", "manifest.json"])
        # The check never touches the private SmartThings config either.
        self.assertFalse(self.paths.root.exists())
        self.assertEqual(inst.check(self.paths)["reported"], "3.0.1")
        inst.remove(self.paths)
        self.assertFalse(st.binary_present(self.paths))

    def test_wrong_hash_or_size(self):
        with self.assertRaises(inst.InstallError):
            self.install([regular()], sha256="0" * 64)
        self.assert_not_installed()
        with self.assertRaises(inst.InstallError):
            self.install([regular()], size=10)
        self.assert_not_installed()

    def test_unsafe_archives(self):
        link = tarfile.TarInfo("smartthings")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        directory = tarfile.TarInfo("smartthings")
        directory.type = tarfile.DIRTYPE
        hard = tarfile.TarInfo("smartthings")
        hard.type = tarfile.LNKTYPE
        hard.linkname = "x"
        cases = [
            [regular(), regular("extra")],
            [regular("../smartthings")],
            [regular("bin/smartthings")],
            [regular("/smartthings")],
            [(link, None)],
            [(directory, None)],
            [(hard, None)],
            [regular(data=b"")],
            [],
        ]
        for members in cases:
            with self.subTest(members=[m[0].name for m in members]):
                with self.assertRaises(inst.InstallError):
                    self.install(members)
                self.assert_not_installed()
        self.assertFalse((self.home / "etc").exists())

    def test_broken_binary_not_installed(self):
        with self.assertRaises(inst.InstallError):
            self.install([regular(data=b"#!/bin/sh\necho 2.9.9\n")])
        self.assert_not_installed()

    def test_symlinked_target_refused(self):
        self.paths.binary.parent.mkdir(parents=True, mode=0o700)
        os.symlink(self.home / "victim", self.paths.binary)
        with self.assertRaises(inst.InstallError):
            self.install([regular()])
        self.assertFalse((self.home / "victim").exists())

    def test_symlinked_share_and_manifest_refused(self):
        outside = self.home / "outside"
        outside.mkdir()
        (self.home / ".local").mkdir(mode=0o700)
        os.symlink(outside, self.home / ".local/share")
        with self.assertRaises(inst.InstallError):
            self.install([regular()])
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_manifest_refused(self):
        self.paths.binary.parent.mkdir(parents=True, mode=0o700)
        os.symlink(self.home / "victim-manifest", self.paths.manifest)
        with self.assertRaises(inst.InstallError):
            self.install([regular()])
        self.assertFalse((self.home / "victim-manifest").exists())

    def test_check_refuses_extra_xdg_open_in_bin(self):
        self.install([regular()])
        dist_bin = self.paths.binary.parent / "dist_bin"
        dist_bin.mkdir(mode=0o700)
        (dist_bin / "xdg-open").write_text("#!/bin/sh\n")
        (dist_bin / "xdg-open").chmod(0o700)
        with self.assertRaises(inst.InstallError):
            inst.check(self.paths)

    def test_download_url_checks(self):
        for url in ("http://github.com/x", "https://evil.example/x", "ftp://github.com/x",
                    "https://github.com.evil.example/x"):
            with self.assertRaises(inst.InstallError):
                inst._check_url(url)
        inst._check_url(inst.RELEASE_URL)
        self.assertEqual(inst.ARCHIVE_SIZE, 49552744)
        self.assertEqual(inst.ARCHIVE_SHA256,
                         "0d5d870f161e07cf04767681c37d5738404bf50a22ea79643744037218d36cae")

    def test_main_handles_http_exception(self):
        import http.client
        from unittest import mock

        stderr = io.StringIO()
        with mock.patch.object(inst, "install", side_effect=http.client.IncompleteRead(b"part", 10)), \
             mock.patch.object(sys, "stderr", stderr):
            rc = inst.main([])
        self.assertEqual(rc, 1)
        self.assertIn("SmartThings CLI:", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
