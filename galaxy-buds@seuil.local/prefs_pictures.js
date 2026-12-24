// SPDX-License-Identifier: GPL-3.0-or-later
// The Pictures page of the settings window.
import Adw from 'gi://Adw';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk';

import {COLOURS, Pictures} from './pictures.js';

const DEVICES = [['buds', 'Galaxy Buds4 Pro'], ['phone', 'Galaxy S26 Ultra']];

// `changed()` is called after the pictures changed, `say(text)` shows a short message.
export function picturesPage(changed, say, pictures = new Pictures()) {
    const page = new Adw.PreferencesPage({title: 'Pictures', icon_name: 'image-x-generic-symbolic'});
    const group = new Adw.PreferencesGroup({
        title: 'Pictures of your devices',
        description: 'Shown in the menu and when the Buds connect. The button downloads them from Samsung’s ' +
            'website (images.samsung.com) to this computer, about 1 MB each. They belong to Samsung and are ' +
            'for your own use. Pictures you added yourself are kept, and come back after Remove.',
    });
    page.add(group);

    const combos = DEVICES.map(([device, title]) => {
        const combo = new Adw.ComboRow({title,
            model: Gtk.StringList.new(['No change', ...COLOURS[device].map(([name]) => name)])});
        group.add(combo);
        return [device, combo];
    });
    const chosen = () => Object.fromEntries(combos.filter(([, combo]) => combo.selected > 0)
        .map(([device, combo]) => [device, combo.selected - 1]));

    const buttons = new Gtk.Box({spacing: 8, halign: Gtk.Align.END, margin_top: 14});
    const spinner = new Gtk.Spinner();
    const remove = new Gtk.Button({label: 'Remove', css_classes: ['pill']});
    const get = new Gtk.Button({label: 'Get pictures', css_classes: ['pill', 'suggested-action']});
    for (const widget of [spinner, remove, get])
        buttons.append(widget);
    group.add(buttons);

    let busy = false;
    const sync = () => {
        get.sensitive = !busy && Object.keys(chosen()).length > 0;
        remove.sensitive = !busy && pictures.folders().length > 0;
        spinner.spinning = busy;
        for (const [, combo] of combos)
            combo.sensitive = !busy;
    };
    for (const [, combo] of combos)
        combo.connect('notify::selected', sync);

    get.connect('clicked', async () => {
        busy = true;
        sync();
        try {
            await pictures.fetch(chosen());
            for (const [, combo] of combos)
                combo.selected = 0;
            changed();
            say('Done. The menu shows them now.');
        } catch (error) {
            console.warn('Galaxy Control Center: pictures', error.message);
            say('Couldn’t get the pictures. Nothing was changed.');
        }
        busy = false;
        sync();
    });
    remove.connect('clicked', () => {
        pictures.remove();
        changed();
        say('The downloaded pictures are gone.');
        sync();
    });
    sync();
    return Object.assign(page, {combos, get, remove});
}

export const stamp = () => String(GLib.get_real_time());
