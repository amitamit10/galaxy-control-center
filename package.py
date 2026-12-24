#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the GNOME 46 archive and optionally update the local user's files."""
import argparse
from io import BytesIO
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


UUID = "galaxy-buds@seuil.local"
SOURCE = Path(__file__).resolve().parent / UUID
EXTRA = (
    "icons", "prefs.js", "prefs_pictures.js", "pictures.js", "view.js", "center.js", "find_view.js",
    "phone_view.js", "smartthings_view.js", "state.js",
    "widgets.js", "motion.js", "connection.js", "bridge.py", "bluetooth_link.py", "buds2.py",
    "buds4pro.py", "buds_target.py", "buds_features.py", "buds_history.py", "buds_popup.py",
    "phone.py", "phone_service.py", "phone_center.py", "phone_media.py", "smartthings.py", "device_art.py",
    "quick_share.py", "share_view.js",
)
SCHEMA_XML = "schemas/org.gnome.shell.extensions.galaxy-buds.gschema.xml"
SCHEMA_COMPILED = "schemas/gschemas.compiled"
LICENSE_FILE = next(folder / "LICENSE" for folder in SOURCE.parents if (folder / "LICENSE").is_file())
LICENSE_NAME = "LICENSE"
APPS = (
    ("GalaxyPhone", "Galaxy Phone", "phone", "galaxy-phone",
     "Advanced settings for your Galaxy S26 Ultra: messages, photos, clipboard and calls",
     "Galaxy;Samsung;Zorin Connect;S26;SMS;Messages;Quick Share;Clipboard;Keyboard;Gallery;"),
    ("BudsHistory", "Galaxy Buds4 Pro Battery History", "buds_history", "buds-history",
     "Check battery levels and charging history for your Galaxy Buds4 Pro and case",
     "Galaxy;Samsung;Buds;Buds4;Buds4 Pro;SM-R640;Battery;Charging;Headphones;History;"),
)


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    try:
        os.chmod(tmp.name, 0o644)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def pack(out):
    out.mkdir(parents=True, exist_ok=True)
    archive = out / (UUID + ".shell-extension.zip")
    # Only include application sources and original SVG art. Packaging never
    # needs the Seuil configuration, Bluetooth identifiers or user data.
    expected = {"metadata.json", "extension.js", "stylesheet.css", *EXTRA} - {"icons"}
    expected.update("icons/" + path.name for path in (SOURCE / "icons").glob("*.svg"))
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["gnome-extensions", "pack", "--out-dir", tmp,
                        "--schema=" + str(SOURCE / SCHEMA_XML),
                        *("--extra-source=" + name for name in EXTRA), str(SOURCE)], check=True)
        compiled_dir = Path(tmp) / "compiled"
        compiled_dir.mkdir()
        subprocess.run(["glib-compile-schemas", "--targetdir", str(compiled_dir),
                        str(SOURCE / "schemas")], check=True)
        compiled_data = (compiled_dir / "gschemas.compiled").read_bytes()
        license_data = LICENSE_FILE.read_bytes()
        bundle = Path(tmp) / archive.name
        # GNOME's staging directory can change entry timestamps between builds.
        # Keep the checked files in a stable order with fixed archive metadata.
        pack_expected = expected | {SCHEMA_XML}
        release_expected = pack_expected | {SCHEMA_COMPILED, LICENSE_NAME}
        out_bytes = BytesIO()
        with ZipFile(bundle) as doc, ZipFile(out_bytes, "w") as release:
            if {i.filename for i in doc.infolist() if not i.is_dir()} != pack_expected:
                raise RuntimeError("Unexpected contents in the panel package")
            for name in sorted(release_expected):
                if name == SCHEMA_COMPILED:
                    data = compiled_data
                elif name == LICENSE_NAME:
                    data = license_data
                else:
                    data = doc.read(name)
                if name in expected and data != (SOURCE / name).read_bytes():
                    raise RuntimeError(f"Archive mismatch in {name}")
                if name == SCHEMA_XML and data != (SOURCE / SCHEMA_XML).read_bytes():
                    raise RuntimeError(f"Archive mismatch in {name}")
                entry = ZipInfo(name)
                entry.external_attr = 0o100644 << 16
                release.writestr(entry, data, compress_type=ZIP_DEFLATED)
        put(archive, out_bytes.getvalue())
    return archive


def install(archive):
    """Install only what this project owns: its extension folder and two launchers.

    Safe to repeat. Unchanged files are left alone, files an older version installed
    and this one no longer has are removed from the extension folder, and nothing
    outside it or the two .desktop files is touched.
    """
    prefix = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    directory = prefix / "gnome-shell/extensions" / UUID
    if not prefix.is_absolute() or any(c in str(prefix) for c in '\n\r"$`\\%'):
        raise ValueError("Unsupported desktop application path")
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        # A development link to a source tree: never write through it.
        raise ValueError(f"{directory} is not a plain folder; remove it first")
    with ZipFile(archive) as doc:
        names = set()
        for entry in doc.infolist():
            name = PurePosixPath(entry.filename)
            if name.is_absolute() or ".." in name.parts:
                raise ValueError(f"Unsafe path in the package: {entry.filename}")
            target = directory.joinpath(*name.parts)
            if any(parent.is_symlink() for parent in target.parents
                   if parent.is_relative_to(directory) and parent != directory):
                raise ValueError(f"{target.parent} is a link; remove it first")
            if not entry.is_dir():
                names.add(name)
                put(target, doc.read(entry))
    for path in sorted(directory.rglob("*"), reverse=True):
        relative = PurePosixPath(path.relative_to(directory).as_posix())
        if path.is_symlink() or path.is_file():
            if relative not in names:
                path.unlink()
        elif path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    for app_id, name, script, icon, comment, keywords in APPS:
        desktop = prefix / "applications" / f"local.seuil.{app_id}.desktop"
        content = f"""[Desktop Entry]
Type=Application
Name={name}
Comment={comment}
TryExec=/usr/bin/python3
Exec=/usr/bin/python3 -B "{directory}/{script}.py"
Icon={directory}/icons/{icon}.svg
Categories=Utility;GTK;
Keywords={keywords}
Terminal=false
StartupNotify=true
"""
        put(desktop, content.encode())
        print(desktop)
    print(directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", type=Path, default=Path.cwd())
    parser.add_argument("--install", action="store_true",
                        help="Update the current user's extension files and app shortcuts")
    args = parser.parse_args()
    bundle = pack(args.out_dir.resolve())
    print(bundle)
    if args.install:
        install(bundle)
