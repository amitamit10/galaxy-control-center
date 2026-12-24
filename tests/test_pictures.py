# SPDX-License-Identifier: GPL-3.0-or-later
"""Fetching product pictures: a local stand-in for Samsung's image server, temporary folders only."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf  # noqa: E402

SOURCE = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"

COMMON = """
import GLib from 'gi://GLib';
import GdkPixbuf from 'gi://GdkPixbuf';
import {COLOURS, Pictures, SOURCE} from '%(source)s/pictures.js';
const [url, folder] = ARGV;
const eq = (a, b, what) => { a = JSON.stringify(a); b = JSON.stringify(b);
    if (a !== b) throw new Error(`${what}: expected ${b}, got ${a}`); };
const pictures = new Pictures(folder, url);
const mine = name => `${folder}/${name}.png`;
const file = name => `${folder}/${pictures.folders().at(-1)}/${name}.png`;
const has = name => GLib.file_test(file(name), GLib.FileTest.EXISTS);
const write = (name, text) => { GLib.mkdir_with_parents(folder, 0o755); GLib.file_set_contents(mine(name), text); };
const text = path => new TextDecoder().decode(GLib.file_get_contents(path)[1]);
// Colour at a point, or 'clear'.
const at = (name, x, y) => { const p = GdkPixbuf.Pixbuf.new_from_file(file(name)), d = p.get_pixels();
    const i = y * p.rowstride + x * 4; return d[i + 3] < 128 ? 'clear' : [...d.slice(i, i + 3)]; };
"""

FETCH = COMMON + """
const failed = async promise => { try { await promise; return false; } catch { return true; } };
eq(new URLish(SOURCE).host, 'images.samsung.com', 'the real source');
eq(COLOURS.buds.map(([n]) => n), ['Black', 'White', 'Pink Gold'], 'buds colours');

// Black buds: trimmed, centred, transparent around it.
eq(pictures.folders(), [], 'no folder yet');
write('phone', 'my phone');
write('buds', 'my buds');
await pictures.fetch({buds: 0});
eq([pictures.folders().length, has('buds'), has('buds-pair'), has('phone')], [1, true, true, false], 'only the buds');
const {width, height} = GdkPixbuf.Pixbuf.new_from_file(file('buds'));
eq([width, height], [300, 150], 'size');
eq([at('buds', 150, 75), at('buds', 150, 4), at('buds', 60, 75), at('buds', 240, 75)],
    [[200, 30, 30], [200, 30, 30], 'clear', 'clear'], 'the square fills the height');

// The phone joins them, in a new folder. The pen beside it is left out.
const first = pictures.folders()[0];
await pictures.fetch({phone: 0});
eq([pictures.folders().length, pictures.folders()[0] > first, has('buds'), has('buds-pair')], [1, true, true, true],
    'one new folder with both');
const thumb = GdkPixbuf.Pixbuf.new_from_file(file('phone-thumb'));
eq([thumb.width, thumb.height, at('phone', 150, 75)], [52, 68, [30, 30, 200]], 'phone');
for (let x = 0; x < 300; x++) {
    const c = at('phone', x, 75);
    if (c !== 'clear' && c[1] > 100)
        throw new Error('the pen shows');
}

// One missing picture, or a page instead of one: nothing at all changes.
const before = pictures.folders();
eq(await failed(pictures.fetch({buds: 1, phone: 1})), true, 'White is half missing');
eq(await failed(pictures.fetch({buds: 2})), true, 'a page instead of a picture');
await pictures.fetch({});
eq([pictures.folders(), at('buds', 150, 75)], [before, [200, 30, 30]], 'unchanged');

// Remove deletes the downloads only. My own pictures were never touched.
GLib.file_set_contents(`${folder}/${before[0]}/notes.txt`, 'mine too');
pictures.remove();
eq([pictures.folders(), has('buds'), text(`${folder}/${before[0]}/notes.txt`)], [before, false, 'mine too'], 'kept');
GLib.unlink(`${folder}/${before[0]}/notes.txt`);
pictures.remove();
eq([pictures.folders(), text(mine('phone')), text(mine('buds'))], [[], 'my phone', 'my buds'], 'removed');
print('ok pictures');
""".replace("new URLish(SOURCE).host", "GLib.Uri.parse(SOURCE, GLib.UriFlags.NONE).get_host()")

PAGE = COMMON + """
import Adw from 'gi://Adw';
import {picturesPage} from '%(source)s/prefs_pictures.js';
Adw.init();
write('phone', 'mine');
const window = new Adw.PreferencesWindow();
const said = [];
let changes = 0;
const page = picturesPage(() => changes++, t => said.push(t), pictures);
window.add(page);
window.present();
const [[, budsRow], [, phoneRow]] = page.combos;
const until = async (check, what) => { for (let i = 0; i < 500; i++) { if (check()) return;
    await new Promise(r => GLib.timeout_add(0, 10, () => (r(), false))); } throw new Error(what); };
eq([page.get.sensitive, page.remove.sensitive], [false, false], 'nothing chosen yet');
budsRow.selected = 1;
eq(page.get.sensitive, true, 'chosen');
page.get.emit('clicked');
eq([page.get.sensitive, budsRow.sensitive], [false, false], 'busy');
await until(() => said.length === 1, 'first download');
eq([said[0], changes, budsRow.selected, page.remove.sensitive], ['Done. The menu shows them now.', 1, 0, true], 'done');

budsRow.selected = 2;
page.get.emit('clicked');
await until(() => said.length === 2, 'failure');
eq([said[1], changes, has('buds')], ['Couldn’t get the pictures. Nothing was changed.', 1, true], 'failure');
page.remove.emit('clicked');
eq([pictures.folders(), text(mine('phone')), changes, page.remove.sensitive], [[], 'mine', 2, false], 'removed');
if (GLib.getenv('PICTURES_SHOT')) {
    budsRow.selected = phoneRow.selected = 1;
    await until(() => false, '').catch(() => {});
    GLib.spawn_command_line_sync(`import -window root ${GLib.getenv('PICTURES_SHOT')}`);
}
print('ok page');
"""


def picture(*rects):
    """A 960x640 transparent PNG with coloured rectangles (x, y, w, h, colour)."""
    image = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 960, 640)
    image.fill(0)
    for x, y, w, h, colour in rects:
        image.new_subpixbuf(x, y, w, h).fill(colour)
    return image.save_to_bufferv("png", [], [])[1]


ANSWERS = {
    "ca-galaxy-buds4-r640-sm-r640nzkaxac-550999752": picture((500, 100, 200, 200, 0xc81e1eff)),
    "ca-galaxy-buds4-r640-sm-r640nzkaxac-550999768": picture((100, 100, 400, 200, 0xc81e1eff)),
    "ca-galaxy-buds4-r640-sm-r640nzwaxac-550999773": picture((100, 100, 200, 200, 0xffffffff)),
    "ca-galaxy-buds4-r640-579628-sm-r640nzdaxac-551000459": b"<html>moved</html>",
    # A green pen at the left of a blue phone.
    "ca-galaxy-s26-ultra-s948-sm-s948wlbexac-550817041":
        picture((180, 200, 60, 300, 0x1ec81eff), (300, 50, 400, 540, 0x1e1ec8ff)),
}


class WhichPictureTests(unittest.TestCase):
    def test_fetched_first_then_own(self):
        import sys
        sys.path.insert(0, str(SOURCE))
        import device_art
        with tempfile.TemporaryDirectory() as tmp:
            art = Path(tmp) / "galaxy-buds-seuil" / "art"
            self.assertIsNone(device_art.picture("buds", tmp))
            for file in ("buds.png", "phone.png", "samsung-10/buds.png", "samsung-20/buds.png",
                         "samsung-old/phone.png"):
                (art / file).parent.mkdir(parents=True, exist_ok=True)
                (art / file).write_bytes(b"x")
            self.assertEqual(device_art.picture("phone", tmp), art / "phone.png")
            self.assertEqual(device_art.picture("buds", tmp), art / "samsung-20/buds.png")
            shutil.rmtree(art / "samsung-10")
            shutil.rmtree(art / "samsung-20")
            self.assertEqual(device_art.picture("buds", tmp), art / "buds.png")


@unittest.skipUnless(shutil.which("gjs"), "needs gjs")
class PicturesTests(unittest.TestCase):
    def run_script(self, script, *command):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = ANSWERS.get(self.path.lstrip("/"))
                self.send_response(200 if body else 404)
                self.end_headers()
                self.wfile.write(body or b"")

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory(prefix="pictures-") as tmp:
            driver = Path(tmp) / "driver.js"
            driver.write_text(script.replace("%(source)s", SOURCE.as_uri()))
            env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "XDG_DATA_HOME": f"{tmp}/data",
                   "XDG_CONFIG_HOME": f"{tmp}/config", "XDG_CACHE_HOME": f"{tmp}/cache", "GSETTINGS_BACKEND": "memory", "GTK_A11Y": "none",
                   "GSK_RENDERER": "cairo", "GDK_DEBUG": "gl-disable", "GIO_USE_VFS": "local", "LANG": "C.UTF-8",
                   **({"PICTURES_SHOT": os.environ["PICTURES_SHOT"]} if "PICTURES_SHOT" in os.environ else {})}
            result = subprocess.run([*command, "gjs", "-m", str(driver), f"http://127.0.0.1:{server.server_port}/",
                                     f"{tmp}/art"], env=env, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(result.returncode, 0, result.stderr[-2500:])
        return result.stdout

    def test_fetch_replace_and_remove(self):
        self.assertIn("ok pictures", self.run_script(FETCH))

    @unittest.skipUnless(shutil.which("xvfb-run"), "needs Xvfb")
    def test_settings_page(self):
        self.assertIn("ok page", self.run_script(PAGE, "xvfb-run", "-a", "dbus-run-session", "--"))


if __name__ == "__main__":
    unittest.main()
