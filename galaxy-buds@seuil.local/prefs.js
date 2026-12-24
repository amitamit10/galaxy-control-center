// SPDX-License-Identifier: GPL-3.0-or-later
// The settings window: pictures of the devices, and optional global keyboard shortcuts, which
// are unbound by default. Stores no device identifiers or account data.
import Adw from 'gi://Adw';
import Gdk from 'gi://Gdk';
import Gtk from 'gi://Gtk';
import {ExtensionPreferences} from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

import {picturesPage, stamp} from './prefs_pictures.js';

const SHORTCUTS = [
    {
        key: 'toggle-menu-shortcut',
        title: 'Open or close menu',
        subtitle: 'Toggles the Galaxy Control Center top bar menu',
    },
    {
        key: 'cycle-noise-shortcut',
        title: 'Cycle noise control',
        subtitle: 'Steps through available Buds4 Pro noise modes while connected',
    },
];

function formatBinding(accel) {
    if (!accel)
        return 'Not set';
    const [ok, keyval, mods] = Gtk.accelerator_parse(accel);
    return ok && keyval ? Gtk.accelerator_get_label(keyval, mods) : 'Not set';
}

export default class GalaxyPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const settings = this.getSettings();
        window.set_default_size(560, 460);
        window.add(picturesPage(() => settings.set_string('pictures-changed', stamp()),
            text => window.add_toast(new Adw.Toast({title: text, use_markup: false}))));

        const page = new Adw.PreferencesPage({
            title: 'Shortcuts',
            icon_name: 'input-keyboard-symbolic',
        });
        const group = new Adw.PreferencesGroup({
            title: 'Keyboard shortcuts',
            description: 'Optional global shortcuts. Leave empty to avoid conflicts with other apps.',
        });

        for (const item of SHORTCUTS)
            group.add(this._shortcutRow(settings, item));

        page.add(group);
        window.add(page);
    }

    _shortcutRow(settings, {key, title, subtitle}) {
        const row = new Adw.ActionRow({title, subtitle});
        const box = new Gtk.Box({spacing: 6, valign: Gtk.Align.CENTER});
        const bindBtn = new Gtk.Button({css_classes: ['flat']});
        const clearBtn = new Gtk.Button({
            icon_name: 'edit-clear-symbolic',
            tooltip_text: 'Clear shortcut',
            valign: Gtk.Align.CENTER,
        });
        clearBtn.update_property([Gtk.AccessibleProperty.LABEL], [`Clear ${title} shortcut`]);

        let capturing = false;
        const sync = () => {
            const current = settings.get_strv(key)[0] || '';
            bindBtn.label = capturing ? 'Press keys…' : formatBinding(current);
            bindBtn.set_tooltip_text(capturing
                ? 'Press a shortcut with a modifier key, or Esc to cancel'
                : 'Click to set shortcut');
            clearBtn.sensitive = Boolean(current) && !capturing;
        };

        const controller = new Gtk.EventControllerKey();
        controller.connect('key-pressed', (_ctrl, keyval, _keycode, state) => {
            if (!capturing)
                return false;
            const mods = state & Gtk.accelerator_get_default_mod_mask();
            if (keyval === Gdk.KEY_Escape && !mods) {
                capturing = false;
                sync();
                return true;
            }
            if ((keyval === Gdk.KEY_BackSpace || keyval === Gdk.KEY_Delete) && !mods) {
                capturing = false;
                settings.set_strv(key, []);
                sync();
                return true;
            }
            if (!mods || !Gtk.accelerator_valid(keyval, mods))
                return true;
            const accel = Gtk.accelerator_name(keyval, mods);
            capturing = false;
            settings.set_strv(key, accel ? [accel] : []);
            sync();
            return true;
        });
        bindBtn.add_controller(controller);
        const focusCtrl = new Gtk.EventControllerFocus();
        focusCtrl.connect('leave', () => {
            if (capturing) {
                capturing = false;
                sync();
            }
        });
        bindBtn.add_controller(focusCtrl);

        bindBtn.connect('clicked', () => {
            capturing = !capturing;
            sync();
            if (capturing)
                bindBtn.grab_focus();
        });
        clearBtn.connect('clicked', () => {
            capturing = false;
            settings.set_strv(key, []);
            sync();
        });

        const changedId = settings.connect(`changed::${key}`, sync);
        row.connect('destroy', () => settings.disconnect(changedId));
        sync();

        box.append(bindBtn);
        box.append(clearBtn);
        row.add_suffix(box);
        row.set_activatable_widget(bindBtn);
        return row;
    }
}
