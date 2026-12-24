# SPDX-License-Identifier: GPL-3.0-or-later
"""Behavioral test for prefs.js shortcut capture, clearing, focus-leave, and cleanup."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"

STUBS = {
    "adw_stub.js": """
class PreferencesPage {
    constructor(props = {}) { Object.assign(this, props); this.groups = []; }
    add(group) { this.groups.push(group); }
}
class PreferencesGroup {
    constructor(props = {}) { Object.assign(this, props); this.rows = []; }
    add(row) { this.rows.push(row); }
}
class ActionRow {
    constructor(props = {}) {
        Object.assign(this, props);
        this.suffixes = [];
        this._handlers = new Map();
    }
    add_suffix(widget) { this.suffixes.push(widget); }
    set_activatable_widget(widget) { this.activatable = widget; }
    connect(sig, cb) {
        if (!this._handlers.has(sig))
            this._handlers.set(sig, []);
        this._handlers.get(sig).push(cb);
    }
    emit(sig, ...args) {
        for (const cb of this._handlers.get(sig) || [])
            cb(this, ...args);
    }
}
export default {PreferencesPage, PreferencesGroup, ActionRow};
""",
    "prefs_pictures.js": """
export const picturesPage = () => ({pictures: true});
export const stamp = () => '';
""",
    "gdk_stub.js": """
export default {KEY_Escape: 65307, KEY_BackSpace: 65288, KEY_Delete: 65535};
""",
    "gtk_stub.js": """
class Emitter {
    constructor() { this._handlers = new Map(); }
    connect(sig, cb) {
        if (!this._handlers.has(sig))
            this._handlers.set(sig, []);
        this._handlers.get(sig).push(cb);
    }
    emit(sig, ...args) {
        let res = false;
        for (const cb of this._handlers.get(sig) || [])
            res = Boolean(cb(this, ...args)) || res;
        return res;
    }
}
class Box {
    constructor(props = {}) { Object.assign(this, props); this.children = []; }
    append(child) { this.children.push(child); }
}
class Button extends Emitter {
    constructor(props = {}) {
        super();
        Object.assign(this, props);
        this.controllers = [];
        this.sensitive = true;
        this.focused = false;
    }
    update_property() {}
    set_tooltip_text(text) { this.tooltip = text; }
    add_controller(ctrl) { this.controllers.push(ctrl); }
    grab_focus() { this.focused = true; }
}
class EventControllerKey extends Emitter {}
class EventControllerFocus extends Emitter {}
const MOD_MASK = 0x0f;
export default {
    Box,
    Button,
    EventControllerKey,
    EventControllerFocus,
    Align: {CENTER: 1},
    AccessibleProperty: {LABEL: 0},
    accelerator_get_default_mod_mask: () => MOD_MASK,
    accelerator_parse: accel => {
        if (accel === '<Super>g')
            return [true, 103, 0x08];
        return [false, 0, 0];
    },
    accelerator_get_label: (keyval, mods) => mods === 0x08 && keyval === 103 ? 'Super+G' : 'Unknown',
    accelerator_valid: (keyval, mods) => Boolean(mods && keyval >= 32),
    accelerator_name: (keyval, mods) => mods === 0x08 && keyval === 103 ? '<Super>g' : '<Ctrl>x',
};
""",
    "prefs_base_stub.js": """
export class ExtensionPreferences {
    constructor(settings) { this._settings = settings; }
    getSettings() { return this._settings; }
}
""",
    "driver.js": """
import GalaxyPreferences from './prefs.js';

function assert(cond, msg) {
    if (!cond)
        throw new Error(msg);
}

class FakeSettings {
    constructor() {
        this.values = new Map();
        this.handlers = new Map();
        this.nextId = 1;
        this.disconnected = [];
    }
    get_strv(key) { return this.values.get(key) || []; }
    set_strv(key, val) {
        this.values.set(key, [...val]);
        for (const cb of (this.handlers.get(`changed::${key}`) || []).values())
            cb();
    }
    connect(sig, cb) {
        const id = this.nextId++;
        if (!this.handlers.has(sig))
            this.handlers.set(sig, new Map());
        this.handlers.get(sig).set(id, cb);
        return id;
    }
    disconnect(id) {
        this.disconnected.push(id);
        for (const map of this.handlers.values())
            map.delete(id);
    }
}

const settings = new FakeSettings();
const prefs = new GalaxyPreferences(settings);
const win = {
    pages: [],
    set_default_size() {},
    add(page) { this.pages.push(page); },
};
prefs.fillPreferencesWindow(win);
assert(win.pages.length === 2 && win.pages[0].pictures, 'expected pictures, then shortcuts');
const rows = win.pages[1].groups[0].rows;
assert(rows.length === 2, 'expected two shortcut rows');

const row = rows[0];
const [bindBtn, clearBtn] = row.suffixes[0].children;
const [keyCtrl, focusCtrl] = row.suffixes[0].children[0].controllers;

// Initial unbound state.
assert(bindBtn.label === 'Not set', `expected Not set, got ${bindBtn.label}`);
assert(clearBtn.sensitive === false, 'expected Clear disabled when unbound');

// Clicking Set enters capture; Escape cancels without writing.
bindBtn.emit('clicked');
assert(bindBtn.label === 'Press keys…', 'expected capture label');
assert(keyCtrl.emit('key-pressed', 65307, 0, 0) === true, 'Escape should be handled');
assert(bindBtn.label === 'Not set', 'Escape should exit capture');
assert(settings.get_strv('toggle-menu-shortcut').length === 0, 'Escape must not save');

// Focus leave cancels capture cleanly without writing.
bindBtn.emit('clicked');
assert(bindBtn.label === 'Press keys…', 'expected capture label again');
focusCtrl.emit('leave');
assert(bindBtn.label === 'Not set', 'focus leave must cancel capture');
assert(settings.get_strv('toggle-menu-shortcut').length === 0, 'focus leave must not save');

// Bare key without modifier is ignored while capturing.
bindBtn.emit('clicked');
assert(keyCtrl.emit('key-pressed', 103, 0, 0) === true, 'bare key swallowed');
assert(bindBtn.label === 'Press keys…', 'bare key keeps capturing');

// Valid shortcut with modifier saves and formats nicely.
assert(keyCtrl.emit('key-pressed', 103, 0, 0x08) === true, 'shortcut handled');
assert(settings.get_strv('toggle-menu-shortcut')[0] === '<Super>g', 'expected <Super>g saved');
assert(bindBtn.label === 'Super+G', `expected Super+G label, got ${bindBtn.label}`);
assert(clearBtn.sensitive === true, 'expected Clear enabled when bound');

// BackSpace while capturing clears binding.
bindBtn.emit('clicked');
assert(keyCtrl.emit('key-pressed', 65288, 0, 0) === true, 'BackSpace handled');
assert(settings.get_strv('toggle-menu-shortcut').length === 0, 'BackSpace should clear');

// Set again, then Clear button clears.
bindBtn.emit('clicked');
keyCtrl.emit('key-pressed', 103, 0, 0x08);
clearBtn.emit('clicked');
assert(settings.get_strv('toggle-menu-shortcut').length === 0, 'Clear button should clear');

// Destroy disconnects settings listener.
row.emit('destroy');
assert(settings.disconnected.length === 1, 'destroy must disconnect changed handler');

print('ok prefs');
""",
}


class PrefsTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gjs"), "needs gjs")
    def test_shortcut_capture_focus_leave_clear_and_destroy(self):
        with tempfile.TemporaryDirectory(prefix="prefs-test-") as tmp:
            root = Path(tmp)
            for name, content in STUBS.items():
                (root / name).write_text(content)
            text = (SOURCE / "prefs.js").read_text()
            replacements = (
                ("import Adw from 'gi://Adw';", "import Adw from './adw_stub.js';"),
                ("import Gdk from 'gi://Gdk';", "import Gdk from './gdk_stub.js';"),
                ("import Gtk from 'gi://Gtk';", "import Gtk from './gtk_stub.js';"),
                ("import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';",
                 "import {ExtensionPreferences} from './prefs_base_stub.js';"),
            )
            for old, new in replacements:
                self.assertIn(old, text)
                text = text.replace(old, new, 1)
            (root / "prefs.js").write_text(text)
            result = subprocess.run(
                ["gjs", "-m", str(root / "driver.js")],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertIn("ok prefs", result.stdout)


if __name__ == "__main__":
    unittest.main()
