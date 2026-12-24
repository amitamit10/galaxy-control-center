// SPDX-License-Identifier: GPL-3.0-or-later
import Gio from 'gi://Gio';
// GJS 1.80 (GNOME 46) still logs one "Gio.UnixInputStream/OutputStream has moved"
// warning when Gio.Subprocess hands out its pipes. It is harmless and cannot be
// avoided from JS here: the pipe objects are looked up through the Gio typelib.
import 'gi://GioUnix';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import * as Util from 'resource:///org/gnome/shell/misc/util.js';

import {GalaxyCenter} from './center.js';
import {ConnectionCard} from './connection.js';
import {orderedNoise} from './state.js';

const SHORTCUT_KEYS = ['toggle-menu-shortcut', 'cycle-noise-shortcut'];

// A controller that ran this long before stopping gets a fresh set of quick retries.
const STABLE_US = 60 * GLib.USEC_PER_SEC;
const ENCODER = new TextEncoder();

// Also enabled on the lock screen (session-modes in metadata.json), only so the controller
// keeps running: pause on removal, battery alerts and the Buds settings channel would
// otherwise stop at every lock. The panel itself is hidden and does nothing while locked.
export default class GalaxyControlCenter extends Extension {
    enable() {
        this._retry = 0;
        this._failures = 0;
        this._card = new ConnectionCard(this.dir);
        this._addPanel();
        this._settings = this.getSettings();
        this._settings.connectObject('changed::pictures-changed', () => this._showNewPictures(), this);
        this._bindShortcuts();
        this._sessionChanged = Main.sessionMode.connect('updated', () => this._syncSession());
        this._syncSession();
        this._start();
    }

    _addPanel() {
        this._button = new PanelMenu.Button(0.5, 'Galaxy Control Center');
        this._button.add_style_class_name('galaxy-button');
        this._view = new GalaxyCenter(this._button, this.dir,
            (name, value) => this._send(name, value), name => this._launch(name));
        this._button.menu.connect('open-state-changed', (_menu, open) => {
            if (open) {
                this._send('refresh');
                this._view?.arrive();
            } else
                this._view?.reset();
        });
        Main.panel.addToStatusArea(this.uuid, this._button, 0, 'right');
    }

    _removePanel() {
        this._view?.destroy();
        this._button?.destroy();
        this._button = this._view = null;
    }

    // Pictures are read when the menu is built, so it is built again. The controller stays.
    _showNewPictures() {
        const {state} = this._view;
        this._removePanel();
        this._addPanel();
        this._syncSession();
        this._view.render(state);
    }

    _bindShortcuts() {
        if (!this._settings)
            return;
        const mode = Shell.ActionMode.NORMAL | Shell.ActionMode.POPUP;
        Main.wm.addKeybinding('toggle-menu-shortcut', this._settings, Meta.KeyBindingFlags.NONE, mode, () => {
            if (!this._locked && this._button)
                this._button.menu.toggle();
        });
        Main.wm.addKeybinding('cycle-noise-shortcut', this._settings, Meta.KeyBindingFlags.NONE, mode, () => {
            if (!this._locked)
                this._cycleNoise();
        });
    }

    _cycleNoise() {
        const controls = this._view?._budsControls;  // current even while the menu is closed
        if (!controls?.noiseAvailable || this._view?.state?.busy)
            return;
        const modes = orderedNoise(controls.noiseOptions);
        if (modes.length < 2)
            return;
        const idx = modes.findIndex(m => m.index === controls.noise);
        const next = modes[(idx + 1) % modes.length];
        if (next)
            this._send('noise', next.index);
    }

    _syncSession() {
        const locked = Main.sessionMode.isLocked || Main.sessionMode.isGreeter;
        if (locked) {
            // Before _locked is set: closing may still cancel a pending SmartThings action.
            this._button.menu.close();
            this._card.hide();
        }
        this._locked = locked;
        // The panel hides only its own indicators on the lock screen, never an extension's.
        this._button.visible = this._button.container.visible = !locked;
    }

    _start() {
        this._retry = 0;
        if (!this._button)
            return;
        try {
            const flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDIN_PIPE;
            const proc = Gio.Subprocess.new(['/usr/bin/python3', '-B',
                this.dir.get_child('bridge.py').get_path(), '--shell'], flags);
            const input = proc.get_stdout_pipe();
            const output = proc.get_stdin_pipe();
            if (!input || !output) {
                proc.force_exit();
                throw new Error('Could not open local controller pipes');
            }
            const stream = new Gio.DataInputStream({base_stream: input});
            const cancellable = new Gio.Cancellable();
            this._helper = {proc, stream, output, cancellable, writes: [], writing: false,
                started: GLib.get_monotonic_time()};
            this._read(this._helper);
        } catch (error) {
            this._failed(error);
        }
    }

    _read(helper) {
        helper.stream.read_line_async(GLib.PRIORITY_DEFAULT, helper.cancellable, (stream, result) => {
            if (helper !== this._helper) {
                // Stopped or replaced: this read was cancelled, release the pipe now.
                stream.close_async(GLib.PRIORITY_DEFAULT, null, null);
                return;
            }
            try {
                const [line] = stream.read_line_finish_utf8(result);
                if (line === null)
                    throw new Error('Galaxy controller stopped');
                let state;
                try {
                    state = JSON.parse(line);
                } catch {
                    // One unreadable line is not worth restarting the Bluetooth link for.
                    state = null;
                }
                if (!state || typeof state !== 'object') {
                    this._read(helper);
                    return;
                }
                if (state.event === 'connected')
                    this._card.show(state);
                else {
                    this._view.render(state);
                    this._card.update(state);
                }
                this._read(helper);
            } catch (error) {
                stream.close_async(GLib.PRIORITY_DEFAULT, null, null);
                this._failed(error);
            }
        });
    }

    _send(action, value = null) {
        const helper = this._helper;
        if (!helper || this._locked || helper.writes.length >= 8)
            return;
        helper.writes.push(ENCODER.encode(JSON.stringify({action, value}) + '\n'));
        this._write(helper);
    }

    _write(helper) {
        if (helper.writing || !helper.writes.length)
            return;
        helper.writing = true;
        helper.output.write_all_async(helper.writes.shift(),
            GLib.PRIORITY_DEFAULT, null, (stream, result) => {
                helper.writing = false;
                if (helper !== this._helper) {
                    stream.close_async(GLib.PRIORITY_DEFAULT, null, null);
                    return;
                }
                try {
                    stream.write_all_finish(result);
                    this._write(helper);
                } catch (error) {
                    this._failed(error);
                }
            });
    }

    _launch(name) {
        if (this._locked)
            return;
        this._button.menu.close();
        const python = file => ['/usr/bin/python3', '-B', this.dir.get_child(file).get_path()];
        // Fixed commands only: advanced phone preferences and battery history keep
        // their own windows, everything else in the menu works in place.
        if (name === 'phoneSetup')
            Util.spawn([...python('phone.py'), '--page', 'setup']);
        else if (name === 'history')
            Util.spawn(python('buds_history.py'));
        else if (name === 'settings')
            Util.spawn([GLib.build_filenamev([GLib.get_home_dir(), '.local', 'bin', 'seuil-control'])]);
        else if (name === 'sound' || name === 'bluetooth')
            Util.spawn(['/usr/bin/gnome-control-center', name]);
        else if (name === 'pictures')
            this.openPreferences();
    }

    _failed(error) {
        // A controller that ran well for a while, even silently, starts the back-off afresh.
        if (this._helper && GLib.get_monotonic_time() - this._helper.started > STABLE_US)
            this._failures = 0;
        this._stop();
        this._card?.hide();
        if (!this._button)
            return;
        console.warn('Galaxy Control Center', error.message);
        // Nothing from the last controller is kept: no stale phone or Buds levels.
        this._view.render({error: 'Reconnecting to Galaxy controls…'});
        const delay = Math.min(60, 2 ** Math.min(++this._failures, 6));
        this._retry = GLib.timeout_add_seconds(GLib.PRIORITY_DEFAULT, delay, () => {
            this._start();
            return GLib.SOURCE_REMOVE;
        });
    }

    _stop() {
        const helper = this._helper;
        this._helper = null;
        if (helper) {
            helper.cancellable.cancel();
            if (!helper.writing)
                helper.output.close_async(GLib.PRIORITY_DEFAULT, null, null);
            // Closing stdin already ends the controller. SIGTERM also covers a controller
            // that is still starting or stuck, so a restart never leaves two behind: it
            // releases the Bluetooth profile and closes any connection card it opened.
            helper.proc.send_signal(15);
        }
        if (this._retry)
            GLib.Source.remove(this._retry);
        this._retry = 0;
    }

    // unlock-dialog: the controller keeps running behind the lock screen, so that pausing on
    // removal and battery alerts go on and the earbuds are not asked for everything again.
    // Nothing of the panel can be seen or used there (_syncSession).
    disable() {
        for (const key of SHORTCUT_KEYS)
            Main.wm.removeKeybinding(key);
        this._settings.disconnectObject(this);
        this._settings = null;
        if (this._sessionChanged)
            Main.sessionMode.disconnect(this._sessionChanged);
        this._sessionChanged = 0;
        this._stop();
        this._card?.hide();
        this._card = null;
        this._removePanel();
    }
}
