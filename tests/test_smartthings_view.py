# SPDX-License-Identifier: GPL-3.0-or-later
"""Behavioral test for SmartThingsView pagination cache invalidation (plain gjs)."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"

STUBS = {
    "clutter_stub.js": """
export default {
    ActorAlign: {FILL: 0, CENTER: 1, START: 2, END: 3},
    KEY_Escape: 65307,
    EVENT_STOP: true,
    EVENT_PROPAGATE: false,
};
""",
    "pango_stub.js": """
export default {WrapMode: {WORD_CHAR: 0}};
""",
    "motion_stub.js": """
export function reveal(actor, show) {
    actor.visible = Boolean(show);
}
export function pop(actor) {
    actor.popped = (actor.popped || 0) + 1;
}
export function slide(actor, dx = 0) {
    actor.lastSlide = dx;
}
""",
    "st_stub.js": """
class TextBuf {
    constructor() {
        this._handlers = new Map();
    }
    connect(sig, cb) {
        if (!this._handlers.has(sig))
            this._handlers.set(sig, []);
        this._handlers.get(sig).push(cb);
    }
    emit(sig, ...args) {
        for (const cb of this._handlers.get(sig) || []) {
            if (cb(this, ...args) === true)
                return true;
        }
        return false;
    }
}
class Entry {
    constructor(props = {}) {
        Object.assign(this, props);
        this.text = '';
        this.visible = true;
        this.parent = null;
        this.clutter_text = new TextBuf();
    }
    get_text() { return this.text; }
    set_text(value) {
        this.text = String(value);
        this.clutter_text.emit('text-changed');
    }
    get_parent() { return this.parent; }
    grab_key_focus() { globalThis.__focused = this; }
}
export default {Entry};
""",
    "widgets_stub.js": """
export const CENTER = 1;
class Actor {
    constructor(props = {}) {
        Object.assign(this, props);
        this.children = [];
        this.parent = null;
        this.visible = true;
        this.reactive = true;
        this.can_focus = true;
        this.opacity = 255;
        this.destroyCount = 0;
        this.clutter_text = {line_wrap: false, ellipsize: 0, line_wrap_mode: 0};
    }
    add_child(child) {
        child.parent = this;
        this.children.push(child);
    }
    destroy_all_children() {
        this.destroyCount += 1;
        for (const child of this.children)
            child.parent = null;
        this.children = [];
    }
    get_parent() { return this.parent; }
    grab_key_focus() { globalThis.__focused = this; }
    has_key_focus() { return globalThis.__focused === this; }
}
export function selected(widget, active) {
    widget.checked = Boolean(active);
}
export function box(style_class = '', vertical = false) {
    return new Actor({style_class, vertical});
}
export function icon() {
    return new Actor();
}
export function label(text = '', style_class = '') {
    return new Actor({text, style_class});
}
export function wrapped(text = '', style_class = '') {
    return new Actor({text, style_class});
}
export function button(accessible_name, child, style_class, action) {
    return new Actor({accessible_name, child, style_class, action});
}
export function usable(widget, active) {
    widget.reactive = widget.can_focus = Boolean(active);
    widget.opacity = active ? 255 : 120;
}
export function pageHeading(_dir, title) {
    const head = box('heading');
    const back = button('Back', label('<'), 'back', () => {});
    const caption = label('', 'caption');
    head.add_child(back);
    head.add_child(caption);
    return {head, back, caption, title: label(title)};
}
""",
    "driver.js": """
import {SmartThingsView} from './smartthings_view.js';

function assert(cond, msg) {
    if (!cond)
        throw new Error(msg);
}

const makeDevices = count => Array.from({length: count}, (_, i) => ({
    key: `device_key_${String(i).padStart(8, '0')}`,
    label: `Lamp ${i + 1}`,
    switchable: true,
}));
const makeScenes = count => Array.from({length: count}, (_, i) => ({
    key: `scene__key_${String(i).padStart(8, '0')}`,
    label: `Scene ${i + 1}`,
}));

const view = new SmartThingsView({}, () => {}, () => {}, () => {}, () => true);

// 5 devices / 5 scenes -> single page, no Prev/Next controls.
view.render({status: 'ready', devices: makeDevices(5), scenes: makeScenes(5), pending: null, message: ''}, {});
assert(view.devicesPageLabel.text === '5', `expected devices label '5', got ${view.devicesPageLabel.text}`);
assert(view.devicesNext.visible === false, 'expected devicesNext hidden at 5');
assert(view.scenesPageLabel.text === '5', `expected scenes label '5', got ${view.scenesPageLabel.text}`);
assert(view.scenesNext.visible === false, 'expected scenesNext hidden at 5');

// Re-rendering the exact same snapshot does not rebuild lists.
const dRebuilds = view.devicesCard.destroyCount;
const sRebuilds = view.scenesCard.destroyCount;
view.render({status: 'ready', devices: makeDevices(5), scenes: makeScenes(5), pending: null, message: ''}, {});
assert(view.devicesCard.destroyCount === dRebuilds, 'unchanged devices list rebuilt');
assert(view.scenesCard.destroyCount === sRebuilds, 'unchanged scenes list rebuilt');

// Adding a 6th device/scene keeps page 0 items identical but must update totals & Next button.
view.render({status: 'ready', devices: makeDevices(6), scenes: makeScenes(6), pending: null, message: ''}, {});
assert(view.devicesPageLabel.text === '1/2', `expected devices label '1/2', got ${view.devicesPageLabel.text}`);
assert(view.devicesNext.visible === true, 'expected devicesNext visible at 6');
assert(view.devicesNext.can_focus === true, 'expected devicesNext focusable at 6');
assert(view.scenesPageLabel.text === '1/2', `expected scenes label '1/2', got ${view.scenesPageLabel.text}`);
assert(view.scenesNext.visible === true, 'expected scenesNext visible at 6');
assert(view.scenesNext.can_focus === true, 'expected scenesNext focusable at 6');

// Removing back to 5 must collapse back to a single page.
view.render({status: 'ready', devices: makeDevices(5), scenes: makeScenes(5), pending: null, message: ''}, {});
assert(view.devicesPageLabel.text === '5', `expected devices label '5' again, got ${view.devicesPageLabel.text}`);
assert(view.devicesNext.visible === false, 'expected devicesNext hidden again at 5');
assert(view.scenesPageLabel.text === '5', `expected scenes label '5' again, got ${view.scenesPageLabel.text}`);
assert(view.scenesNext.visible === false, 'expected scenesNext hidden again at 5');

print('ok smartthings_view pagination');

// Search filter resets page to 0, matches case-insensitively, and Clear restores all items.
const sent = [];
const view2 = new SmartThingsView({}, (name, val) => sent.push([name, val]), () => {}, () => {}, () => true);
const devices8 = makeDevices(8).map((d, i) => i === 7 ? {...d, label: 'Kitchen Fan'} : d);
view2.render({status: 'ready', devices: devices8, scenes: makeScenes(6), pending: null, message: '', pinned: []}, {});
view2.devicesNext.action();
assert(view2.devicesPageLabel.text === '2/2', `expected page 2/2, got ${view2.devicesPageLabel.text}`);
assert(view2.devicesCard.lastSlide === 14, `expected forward slide 14, got ${view2.devicesCard.lastSlide}`);
view2.devicesPrev.action();
assert(view2.devicesCard.lastSlide === -14, `expected backward slide -14, got ${view2.devicesCard.lastSlide}`);
view2.devicesNext.action();
view2.searchEntry.set_text('kitchen');
assert(view2.searchClear.visible === true, 'expected Clear visible during search');
assert(view2.devicesPageLabel.text === '1', `expected filtered count 1, got ${view2.devicesPageLabel.text}`);
assert(view2.scenesPageLabel.text === '0', `expected filtered scenes 0, got ${view2.scenesPageLabel.text}`);
view2.searchClear.action();
assert(view2.searchClear.visible === false, 'expected Clear hidden after clear');
assert(view2.devicesPageLabel.text === '1/2', 'expected page reset to 1/2 after clear');

// Escape clears active search filter.
view2.searchEntry.set_text('lamp 1');
assert(view2.searchEntry.clutter_text.emit('key-press-event', {get_key_symbol: () => 65307}) === true,
    'expected Escape to stop event');
assert(view2.searchEntry.get_text() === '', 'expected Escape to clear entry');

// Pinned items sort first and clicking pin button emits smartPin.
// Initial render does not pop pin buttons; pinning pops only the flipped row.
assert(!view2.devicesCard.children[0].children[0].popped, 'initial render must not pop pin');
view2.render({status: 'ready', devices: devices8, scenes: makeScenes(2), pending: null, message: '',
    pinned: ['Kitchen Fan']}, {});
const firstRow = view2.devicesCard.children[0];
assert(firstRow.children[1].text === 'Kitchen Fan', `expected pinned device first, got ${firstRow.children[1].text}`);
assert(firstRow.children[0].popped === 1, 'newly pinned button should pop once');
assert(!view2.devicesCard.children[1].children[0].popped, 'unchanged row must not pop');
firstRow.children[0].action();
assert(sent[0][0] === 'smartPin' && sent[0][1].label === 'Kitchen Fan' && sent[0][1].pinned === false,
    `unexpected unpin payload: ${JSON.stringify(sent[0])}`);
const secondRow = view2.devicesCard.children[1];
secondRow.children[0].action();
assert(sent[1][0] === 'smartPin' && sent[1][1].pinned === true,
    `unexpected pin payload: ${JSON.stringify(sent[1])}`);

// Sign-out confirmation defaults focus to Cancel; Cancel sends nothing; Confirm sends smartSignOut once.
sent.length = 0;
assert(view2.signOutSection.visible === true, 'expected signOut visible when ready');
assert(view2.signOutConfirm.visible === false, 'expected signOutConfirm hidden initially');
view2.signOutBtn.action();
assert(view2.signOutConfirm.visible === true, 'expected signOutConfirm open');
assert(globalThis.__focused === view2.signOutCancel, 'expected Cancel focused by default');
view2.signOutCancel.action();
assert(view2.signOutConfirm.visible === false, 'expected Cancel to close confirm');
assert(sent.length === 0, 'Cancel must not send smartSignOut');
view2.signOutBtn.action();
view2.markDismissed();
assert(view2.signOutConfirm.visible === false, 'markDismissed must close signOutConfirm');
view2.signOutBtn.action();
view2.signOutConfirmBtn.action();
assert(sent.length === 1 && sent[0][0] === 'smartSignOut' && sent[0][1] === null,
    `unexpected signOut send: ${JSON.stringify(sent)}`);
view2.render({status: 'signedOut', devices: [], scenes: [], pending: null, message: '', pinned: ['Kitchen Fan']}, {});
assert(view2.signOutSection.visible === false, 'expected signOut hidden when signedOut');

// Stale filter query clears on signedOut so signing back in shows every device again.
view2.render({status: 'ready', devices: devices8, scenes: makeScenes(2), pending: null, message: '', pinned: []}, {});
view2.searchEntry.set_text('kitchen');
assert(view2.devicesPageLabel.text === '1', 'expected filtered count 1 before sign-out');
view2.render({status: 'signedOut', devices: [], scenes: [], pending: null, message: '', pinned: []}, {});
assert(view2.searchEntry.get_text() === '', 'expected search entry cleared on signedOut');
view2.render({status: 'ready', devices: devices8, scenes: makeScenes(2), pending: null, message: '', pinned: []}, {});
assert(view2.devicesPageLabel.text === '1/2', `expected all 8 devices after re-sign-in, got ${view2.devicesPageLabel.text}`);

print('ok smartthings_view features');
""",
}


class SmartThingsViewTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gjs"), "needs gjs")
    def test_pagination_updates_when_off_page_totals_change(self):
        with tempfile.TemporaryDirectory(prefix="st-view-") as tmp:
            root = Path(tmp)
            for name, content in STUBS.items():
                (root / name).write_text(content)
            (root / "state.js").write_text((SOURCE / "state.js").read_text())
            text = (SOURCE / "smartthings_view.js").read_text()
            replacements = (
                ("import Clutter from 'gi://Clutter';", "import Clutter from './clutter_stub.js';"),
                ("import Pango from 'gi://Pango';", "import Pango from './pango_stub.js';"),
                ("import St from 'gi://St';", "import St from './st_stub.js';"),
                ("from './motion.js';", "from './motion_stub.js';"),
                ("from './widgets.js';", "from './widgets_stub.js';"),
            )
            for old, new in replacements:
                self.assertIn(old, text)
                text = text.replace(old, new, 1)
            (root / "smartthings_view.js").write_text(text)
            result = subprocess.run(
                ["gjs", "-m", str(root / "driver.js")],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
            self.assertIn("ok smartthings_view pagination", result.stdout)
            self.assertIn("ok smartthings_view features", result.stdout)


if __name__ == "__main__":
    unittest.main()
