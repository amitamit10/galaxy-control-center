# SPDX-License-Identifier: GPL-3.0-or-later
"""Where the user's device pictures are. The same rule as artFile() in widgets.js."""
from pathlib import Path


def picture(name, data_dir):
    """`buds` or `phone`: the fetched picture first, then the user's own, or None."""
    art = Path(data_dir) / "galaxy-buds-seuil" / "art"
    fetched = sorted(p for p in art.glob("samsung-*") if p.name[8:].isdigit())
    for folder in (*fetched[-1:], art):
        file = folder / f"{name}.png"
        if file.is_file():
            return file
    return None
