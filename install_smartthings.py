#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install Samsung's official SmartThings CLI for this user only (no sudo).

    install_smartthings.py               download, verify and install v3.0.1
    install_smartthings.py --archive F   install from an already downloaded archive
    install_smartthings.py --check       verify the installed binary (offline)
    install_smartthings.py --remove      remove the CLI (sign-in data is kept)

Target: ~/.local/share/galaxy-control-center/smartthings/bin/smartthings (x86_64 Linux).
The archive must match the pinned size and SHA-256 before anything is extracted. Only
its single regular file ``smartthings`` is written, never following links, then the
binary is checked with ``--version`` in a throwaway private environment (no network
use, no sign-in, nothing read from the real home).

It never signs in, lists, or changes anything else. Sign-in happens later, from the
menu's SmartThings Connect button.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent / "galaxy-buds@seuil.local"))
from smartthings import CLI_VERSION, Paths, sha256_file  # noqa: E402

RELEASE_URL = ("https://github.com/SmartThingsCommunity/smartthings-cli/releases/download/"
               "%40smartthings/cli%403.0.1/smartthings-linux-x64.tgz")
ARCHIVE_SIZE = 49552744
ARCHIVE_SHA256 = "0d5d870f161e07cf04767681c37d5738404bf50a22ea79643744037218d36cae"
DOWNLOAD_HOSTS = {"github.com", "objects.githubusercontent.com",
                  "release-assets.githubusercontent.com"}
MEMBER = "smartthings"
MAX_BINARY = 400 * 1024 * 1024


class InstallError(Exception):
    pass


class _HostCheck(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in DOWNLOAD_HOSTS:
        raise InstallError("download redirected to an unexpected host")


def download(url: str, target: Path, size: int) -> None:
    _check_url(url)
    opener = urllib.request.build_opener(_HostCheck)
    request = urllib.request.Request(url, headers={"User-Agent": "galaxy-control-center"})
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out, opener.open(request, timeout=60) as response:
        total = 0
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            total += len(block)
            if total > size:
                raise InstallError("download is larger than the pinned release")
            out.write(block)


def verify_archive(archive: Path, size: int, sha256: str) -> None:
    info = os.lstat(archive)
    if not stat.S_ISREG(info.st_mode):
        raise InstallError("archive is not a regular file")
    if info.st_size != size:
        raise InstallError(f"archive size {info.st_size} != pinned {size}")
    actual = sha256_file(archive)
    if actual != sha256:
        raise InstallError("archive SHA-256 does not match the pinned release")


def extract_binary(archive: Path, staging: Path) -> Path:
    """Write the one expected regular file to ``staging`` (0700). Nothing else is extracted."""
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        if len(members) != 1:
            raise InstallError("archive does not contain exactly one file")
        member = members[0]
        if member.name != MEMBER or not member.isreg() or not 0 < member.size <= MAX_BINARY:
            raise InstallError("archive member is not the expected regular file")
        source = tar.extractfile(member)
        if source is None:
            raise InstallError("archive member is unreadable")
        target = staging / MEMBER
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700)
        with os.fdopen(fd, "wb") as out, source:
            shutil.copyfileobj(source, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(target, 0o700)
        if os.lstat(target).st_size != member.size:
            raise InstallError("extracted size mismatch")
        return target


def _owned_dir(path: Path) -> None:
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise InstallError(f"{path} is not a directory owned by you")


def _safe_dir(path: Path) -> None:
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise InstallError(f"{path} is not a directory owned by you")
    if stat.S_IMODE(info.st_mode) != 0o700:
        os.chmod(path, 0o700)


def offline_version(binary: Path) -> str:
    """Run ``--version`` (and ``--help``) in a throwaway HOME with a stripped environment."""
    with tempfile.TemporaryDirectory(prefix="smartthings-check-") as scratch:
        env = {"HOME": scratch, "PATH": "/usr/bin:/bin", "TMPDIR": scratch,
               "XDG_CONFIG_HOME": f"{scratch}/config", "XDG_DATA_HOME": f"{scratch}/data",
               "XDG_STATE_HOME": f"{scratch}/state", "XDG_CACHE_HOME": f"{scratch}/cache",
               "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
               "CI": "1"}
        results = []
        for flag in ("--version", "--help"):
            proc = subprocess.run([str(binary), flag], env=env, cwd=scratch,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=60,
                                  umask=0o077, start_new_session=True)
            if proc.returncode != 0:
                raise InstallError(f"`smartthings {flag}` exited with {proc.returncode}")
            results.append(proc.stdout.decode("utf-8", "replace"))
        version = results[0].strip()
        if version != CLI_VERSION and not version.endswith(f"/{CLI_VERSION}") \
                and CLI_VERSION not in version.split():
            raise InstallError(f"unexpected version output: {version[:80]!r}")
        if "devices" not in results[1] or "scenes" not in results[1]:
            raise InstallError("help output is missing expected commands")
        return version


def install(paths: Paths, archive: Path | None, size: int = ARCHIVE_SIZE,
            sha256: str = ARCHIVE_SHA256, url: str = RELEASE_URL, check_run: bool = True) -> dict:
    if not sys.platform.startswith("linux") or platform.machine() != "x86_64":
        raise InstallError("this installer is for x86_64 Linux only")
    _owned_dir(paths.install.parent.parent.parent)  # ~/.local
    _owned_dir(paths.install.parent.parent)         # ~/.local/share
    for directory in (paths.install.parent, paths.install, paths.binary.parent):
        _safe_dir(directory)
    staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=paths.install))
    try:
        if archive is None:
            archive = staging / "smartthings-linux-x64.tgz"
            print("Downloading the SmartThings CLI…")
            download(url, archive, size)
        verify_archive(archive, size, sha256)
        binary = extract_binary(archive, staging)
        if check_run:
            version = offline_version(binary)
        else:
            version = CLI_VERSION
        binary_sha = sha256_file(binary)
        manifest = {"version": CLI_VERSION, "archiveSha256": sha256, "sha256": binary_sha,
                    "size": os.lstat(binary).st_size, "source": url}
        if paths.binary.is_symlink() or paths.manifest.is_symlink():
            raise InstallError("install target is a symbolic link")
        os.replace(binary, paths.binary)
        temp = staging / "manifest.json"
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(manifest, out, indent=2)
        os.replace(temp, paths.manifest)
        return dict(manifest, reported=version)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def check(paths: Paths) -> dict:
    from smartthings import binary_present, read_manifest
    manifest = read_manifest(paths)
    if manifest is None or not binary_present(paths):
        raise InstallError("SmartThings CLI is not installed (or its files changed)")
    if sha256_file(paths.binary) != manifest["sha256"]:
        raise InstallError("installed binary does not match its manifest")
    return dict(manifest, reported=offline_version(paths.binary))


def remove(paths: Paths) -> None:
    for path in (paths.binary, paths.manifest):
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--archive", type=Path, help="use this already downloaded archive")
    group.add_argument("--check", action="store_true", help="verify the installed CLI")
    group.add_argument("--remove", action="store_true", help="remove the CLI binary")
    args = parser.parse_args(argv)
    os.umask(0o077)
    paths = Paths()
    try:
        if args.remove:
            remove(paths)
            print("Removed the SmartThings CLI. Sign-in data was kept in "
                  f"{paths.root} (delete that folder to sign out).")
            return 0
        info = check(paths) if args.check else install(paths, args.archive)
    except (InstallError, OSError, http.client.HTTPException, tarfile.TarError, subprocess.SubprocessError) as error:
        print(f"SmartThings CLI: {error}", file=sys.stderr)
        return 1
    print(f"SmartThings CLI {info['version']} OK: {paths.binary}")
    print(f"  binary sha256 {info['sha256']}")
    print(f"  archive sha256 {info['archiveSha256']}")
    print(f"  reported version: {info['reported']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
