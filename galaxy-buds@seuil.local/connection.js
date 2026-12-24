// SPDX-License-Identifier: GPL-3.0-or-later
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {animated, pop, pulse, recount, showPercent} from './motion.js';
import {budsBatteryAccessible, budsBatteryState, budsModel} from './state.js';
import {bolt, followTheme, picture} from './widgets.js';

const CENTER = Clutter.ActorAlign.CENTER;
// buds-open.png, if the user added one: the case opening, 24 frames in 6 columns.
const FRAMES = 24, COLUMNS = 6, FRAME_MS = 67, FIRST_FRAME_MS = 270;
const CELLS = [['left', 'Left'], ['right', 'Right'], ['single', 'Buds'], ['case', 'Case']];

// Shell chrome keeps keyboard focus in the current app. No popup window or
// pointer grab, even over a fullscreen client. Follow the desktop banner policy.
export class ConnectionCard {
    constructor(dir) {
        this._dir = dir;
        this._policy = new Gio.Settings({schema_id: 'org.gnome.desktop.notifications'});
    }

    show(state) {
        this.hide();
        const layout = Main.layoutManager;
        if (Main.sessionMode.isLocked || Main.sessionMode.isGreeter || !layout.primaryMonitor ||
            !this._policy.get_boolean('show-banners'))
            return;
        const model = budsModel(state);
        const card = new St.BoxLayout({vertical: true, reactive: false, opacity: 0,
            style_class: 'buds-popup', translation_y: 26});
        card.set_pivot_point(0.5, 1.0);
        followTheme(card, {fromScheme: true});
        this._card = card;
        const header = new St.BoxLayout({style_class: 'buds-popup-title', x_align: CENTER});
        this._check = new St.Icon({icon_name: 'object-select-symbolic', icon_size: 15,
            style_class: 'buds-popup-check', y_align: CENTER});
        header.add_child(this._check);
        this._titleLabel = new St.Label({text: model.full, y_align: CENTER});
        header.add_child(this._titleLabel);
        card.add_child(header);
        card.add_child(new St.Label({text: 'Connected to this laptop',
            style_class: 'buds-popup-subtitle', x_align: CENTER}));
        this._picture = picture('buds', 'buds-popup-art');
        this._picture.visible = this._picture.ownPicture;
        card.add_child(this._picture);
        this._playOpening(card);
        this._battery = new St.BoxLayout({style_class: 'buds-popup-battery', x_align: CENTER});
        this._cells = {};
        for (const [key, name] of CELLS) {
            const cell = new St.BoxLayout({vertical: true, style_class: 'buds-popup-cell'});
            const line = new St.BoxLayout({style_class: 'buds-popup-line', x_align: CENTER});
            const value = new St.Label({y_align: CENTER, style_class: 'buds-popup-value'});
            const charge = bolt(this._dir, 13);
            line.add_child(value);
            line.add_child(charge);
            cell.add_child(line);
            cell.add_child(new St.Label({text: name, x_align: CENTER, style_class: 'buds-popup-key'}));
            this._battery.add_child(cell);
            this._cells[key] = {cell, value, charge};
        }
        card.add_child(this._battery);
        layout.addChrome(card, {affectsInputRegion: false, affectsStruts: false});
        this.update(state);
        const mode = Clutter.AnimationMode.EASE_OUT_QUART;
        if (animated()) {
            card.set({opacity: 0, translation_y: 26, scale_x: 0.94, scale_y: 0.94});
            card.ease({opacity: 255, translation_y: 0, scale_x: 1, scale_y: 1, duration: 280, mode});
            pop(this._check, 0.55, 300);
            Object.values(this._cells).filter(({cell}) => cell.visible).forEach(({cell}, i) => {
                cell.set({opacity: 0, translation_y: 14});
                cell.ease({opacity: 255, translation_y: 0, delay: 75 + i * 55, duration: 280, mode});
            });
        } else {
            card.set({opacity: 255, translation_y: 0, scale_x: 1, scale_y: 1});
        }
        recount(card);
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 4000, () => {
            this._timer = 0;
            card.ease({opacity: 0, translation_y: 14, scale_x: 0.96, scale_y: 0.96, duration: 220,
                mode: Clutter.AnimationMode.EASE_IN_CUBIC,
                onComplete: () => {
                    if (this._card === card)
                        this.hide();
                }});
            return GLib.SOURCE_REMOVE;
        });
    }

    // Plays the case opening once in place of the still picture, then shows the still again.
    _playOpening(card) {
        if (!St.Settings.get().enable_animations)
            return;
        const sheet = picture('buds-open', 'buds-popup-sheet');
        if (!sheet.ownPicture) {
            sheet.destroy();
            return;
        }
        this._sheet = sheet;
        this._opening = new St.Widget({style_class: 'galaxy-picture buds-popup-art',
            x_align: CENTER, clip_to_allocation: true});
        this._opening.add_child(sheet);
        card.add_child(this._opening);
        this._picture.hide();
        let frame = 0;
        const next = () => {
            if (++frame < FRAMES) {
                this._showFrame(frame);
                return GLib.SOURCE_CONTINUE;
            }
            this._frameTimer = 0;
            this._endOpening();
            return GLib.SOURCE_REMOVE;
        };
        // The closed case stays still while the card slides in.
        this._frameTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, FIRST_FRAME_MS, () => {
            this._frameTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, FRAME_MS, next);
            return GLib.SOURCE_REMOVE;
        });
    }

    _showFrame(frame) {
        this._sheet.translation_x = -(frame % COLUMNS) * this._opening.width;
        this._sheet.translation_y = -Math.floor(frame / COLUMNS) * this._opening.height;
    }

    _endOpening() {
        if (this._frameTimer)
            GLib.Source.remove(this._frameTimer);
        this._frameTimer = 0;
        this._opening?.destroy();
        this._opening = this._sheet = null;
        if (this._picture?.ownPicture)
            this._picture.show();
    }

    update(state) {
        if (!this._card)
            return;
        if (state.connected === false || state.showPopup === false || state.powered === false ||
            state.paired === false || (typeof state.targetStatus === 'string' && state.targetStatus !== 'ready')) {
            this.hide();
            return;
        }
        const model = budsModel(state);
        if (this._titleLabel)
            this._titleLabel.text = model.full;
        const b = budsBatteryState(state, {requireConnected: false});
        const sig = `${model.full}|${b.mode}|${b.left}|${b.right}|${b.single}|${b.case}|${b.leftCharging}|${b.rightCharging}|${b.caseCharging}`;
        if (sig === this._lastSig)
            return;
        this._lastSig = sig;
        const ears = b.mode === 'ears';
        const single = b.mode === 'single';
        this._battery.visible = b.mode !== 'none';
        const setCell = (key, visible, val, charging, solo = false) => {
            const {cell, value, charge} = this._cells[key];
            cell.visible = visible;
            if (!visible)
                return;
            cell.style_class = solo ? 'buds-popup-cell buds-popup-cell-single' : 'buds-popup-cell';
            showPercent(value, val);
            charge.visible = charging;
            if (Boolean(charge._pulsing) !== charging) {
                charge._pulsing = charging;
                pulse(charge, charging);
            }
            value.style_class = 'buds-popup-value' + (charging ? ' buds-charging'
                : val !== null && val <= 15 ? ' buds-low' : '');
        };
        setCell('left', ears, b.left, b.leftCharging);
        setCell('right', ears, b.right, b.rightCharging);
        setCell('single', single, b.single, false, b.case === null);
        setCell('case', b.case !== null, b.case, b.caseCharging, !ears && !single);
        const budsAcc = budsBatteryAccessible(b, {
            leftLabel: 'Left',
            rightLabel: 'Right',
            caseLabel: 'Case',
            budsLabel: 'Buds',
        });
        this._card.accessible_name = `${model.full}, Connected to this laptop${budsAcc ? `, ${budsAcc}` : ''}`;
        const layout = Main.layoutManager;
        const area = layout.getWorkAreaForMonitor(layout.primaryIndex);
        const [, , width, height] = this._card.get_preferred_size();
        this._card.set_position(area.x + Math.round((area.width - width) / 2),
            area.y + area.height - height - 32);
    }

    hide() {
        if (this._timer)
            GLib.Source.remove(this._timer);
        this._timer = 0;
        this._endOpening();
        if (this._card) {
            Main.layoutManager.removeChrome(this._card);
            this._card.destroy();
            this._card = this._titleLabel = this._check = this._battery = this._cells = this._picture = null;
            this._lastSig = '';
        }
    }
}
