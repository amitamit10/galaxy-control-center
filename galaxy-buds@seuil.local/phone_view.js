// SPDX-License-Identifier: GPL-3.0-or-later
// The phone pages of the Galaxy Control Center: the S26 Ultra itself, and its settings on
// this laptop. Everything goes through Zorin Connect; nothing is sent without a click.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {Meter, bars, dance, filmstrip, hover, pop, pulse, reveal, showPercent, turn} from './motion.js';
import {RING, STATUS_TEXT, phoneBatteryText, webLink} from './state.js';
import {CENTER, artFile, box, button, detail, deviceHeading, fileIcon, icon, label, pageHeading, picture, rescueFocus,
    row, selected, setSwitch, showArt, switchRow, usable, valueDetail, wrapped} from './widgets.js';

const PHONE = 'Galaxy S26 Ultra';
const TIP_MS = 5000, SENT_MS = 1800;

export class PhoneView {
    // external(action) closes the menu and sends it; ring() asks before ringing the phone.
    constructor(dir, send, external, launch, go, ring) {
        Object.assign(this, {dir, send, external, launch, go, ring});
        this.galaxy = null;
        this.settingsFrom = 'phone';
        this._sent = '';
        this._sending = new Set();
        this._timers = new Map();
        this.root = box('buds-root galaxy-page', true);
        this.settings = box('buds-root galaxy-page', true);
        this._buildPhone();
        this._buildSettings();
        this.root.connect('destroy', () => {
            for (const id of this._timers.values())
                GLib.source_remove(id);
            this._timers.clear();
        });
    }

    // Runs `done` after `ms`, instead of an earlier one still waiting under the same key.
    _later(key, ms, done) {
        if (this._timers.has(key))
            GLib.source_remove(this._timers.get(key));
        this._timers.set(key, GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
            this._timers.delete(key);
            done();
            return GLib.SOURCE_REMOVE;
        }));
    }

    // ---- the phone ------------------------------------------------------

    _buildPhone() {
        this.picture = picture('phone');
        const heading = deviceHeading(this.dir, PHONE, 'Back to overview', () => this.go('overview'),
            this.picture);
        // Pictures for when it is not connected, if the user has them too.
        this.art = Object.fromEntries(['phone', 'phone-offline', 'phone-unpaired'].map(name => [name, artFile(name)]));
        const searching = this.picture.ownPicture && artFile('phone-searching');
        if (searching) {
            const sheet = new St.Widget();
            showArt(sheet, searching);
            this.search = filmstrip(sheet);
            this.search.visible = false;
            this.picture.add_child(this.search);
        }
        this.back = heading.back;
        this.caption = heading.caption;
        this.root.add_child(heading.head);
        this.notice = wrapped('', 'buds-error');
        this.root.add_child(this.notice);
        this.tip = wrapped('', 'galaxy-info-banner');
        this.tip.visible = false;
        this.root.add_child(this.tip);

        this.help = box('buds-card galaxy-info-card', true);
        this.hint = wrapped('', 'galaxy-info-text');
        this.help.add_child(this.hint);
        this.helpLabel = label('');
        this.helpButton = button('Try again', this.helpLabel, 'buds-secondary galaxy-confirm-button', () => {
            if (['offline', 'unavailable'].includes(this.galaxy.status))
                this.send('phoneReconnect', null);
            else
                this.launch('phoneSetup');
        });
        this.helpButton.x_align = Clutter.ActorAlign.START;
        this.help.add_child(this.helpButton);
        this.root.add_child(this.help);

        this._buildBattery();
        this._buildTiles();
        this._buildMedia();

        const more = box('buds-card', true);
        this.unmount = row(this.dir, more, 'Disconnect phone storage', 'unmount', 'mint',
            label(''), () => this.send('phoneUnmount', null), detail('The phone’s files are open on this laptop'));
        this.settingsRow = row(this.dir, more, 'Phone settings', 'preferences-system-symbolic', 'amber',
            icon(this.dir, 'go-next-symbolic', 16), () => this.go('phoneSettings'),
            detail('Clipboard, calls and alerts'));
        this.root.add_child(more);
    }

    _buildBattery() {
        this.stats = box('buds-card galaxy-power', true);
        const line = box('galaxy-power-line');
        this.battery = label('', 'galaxy-big');
        line.add_child(this.battery);
        this.bolt = icon(this.dir, 'charging', 16);
        this.bolt.add_style_class_name('galaxy-bolt');
        line.add_child(this.bolt);
        line.add_child(new St.Widget({x_expand: true}));
        this.network = label('', 'galaxy-card-value');
        line.add_child(this.network);
        this.signal = new St.Icon({icon_size: 16, y_align: CENTER});
        line.add_child(this.signal);
        this.stats.add_child(line);
        this.meter = new Meter();
        this.stats.add_child(this.meter);
        this.timeLeft = label('', 'galaxy-card-status');
        this.stats.add_child(this.timeLeft);
        this.root.add_child(this.stats);
    }

    _buildTiles() {
        const card = box('buds-card galaxy-tiles', true);
        let line;
        const tile = (name, glyph, action) => {
            if (!line || line.get_n_children() === 4)
                card.add_child(line = box('galaxy-tile-line'));
            const content = box('buds-mode-content', true);
            const disc = new St.Bin({style_class: 'buds-disc galaxy-tile-disc',
                child: icon(this.dir, glyph, 18), x_align: CENTER});
            content.add_child(disc);
            const caption = label(name, 'buds-mode-label');
            caption.x_align = CENTER;
            content.add_child(caption);
            const b = button(name, content, 'buds-mode galaxy-tile', action);
            b.x_expand = true;
            line.add_child(b);
            return Object.assign(b, {caption, disc, title: name});
        };
        this.share = tile('Quick Share', 'quick-share',
            () => this.external(this.galaxy.packet ? 'quickShare' : 'phoneShare'));
        this.messages = tile('Messages', 'messages', () => this.external('phoneMessages'));
        this.gallery = tile('Gallery', 'gallery', () => this.external('phoneGallery'));
        this.files = tile('Files', 'files', () => this.external('phoneFiles'));
        this.clipboard = tile('Clipboard', 'send-clipboard', () => this._sendTo('clipboard', 'phoneClipboardPush', null));
        this.clipboard.accessible_name = 'Send the laptop clipboard to the phone';
        this.link = tile('Open link', 'link', () => this._openLink());
        this.link.accessible_name = 'Open the copied link on the phone';
        this.keyboard = tile('Keyboard', 'keyboard', () => this.external('phoneKeyboard'));
        this.ringTile = tile('Ring', 'ring', () => this.ring());
        this.root.add_child(card);
    }

    _buildMedia() {
        this.media = box('buds-card galaxy-media');
        const art = new St.Widget({style_class: 'buds-badge buds-violet', layout_manager: new Clutter.BinLayout(),
            y_align: CENTER});
        this.mediaNote = icon(this.dir, 'music', 16);
        art.add_child(this.mediaNote);
        art.add_child(this.mediaBars = bars());
        this.media.add_child(art);
        const text = box('buds-description', true);
        text.y_align = CENTER;
        this.mediaTitle = label('', 'buds-row-name');
        this.mediaArtist = detail('');
        text.add_child(this.mediaTitle);
        text.add_child(this.mediaArtist);
        this.media.add_child(text);
        const control = (name, glyph, action) => {
            const b = button(name, icon(this.dir, glyph, 16), 'buds-nudge galaxy-media-button',
                () => this.send(action, null));
            b.y_align = CENTER;
            this.media.add_child(b);
            return b;
        };
        this.mediaPrevious = control('Previous track on the phone', 'media-skip-backward-symbolic',
            'phoneMediaPrevious');
        this.mediaToggle = control('Play on the phone', 'media-playback-start-symbolic', 'phoneMediaToggle');
        this.mediaNext = control('Next track on the phone', 'media-skip-forward-symbolic', 'phoneMediaNext');
        this.media.visible = false;
        this.root.add_child(this.media);
    }

    // Reads the laptop clipboard only here, after the click.
    _openLink() {
        St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => {
            if (!this.root.mapped)
                return;
            const link = webLink(text);
            if (link)
                this._sendTo('link', 'phoneLink', link);
            else
                this._showTip('Copy a web link on this laptop first, then tap Open link.');
        });
    }

    _showTip(text) {
        this.tip.text = text;
        reveal(this.tip, true);
        this._later('tip', TIP_MS, () => reveal(this.tip, false));
    }

    _sendTo(what, action, value) {
        this._sending.add(what);
        this._sent = this.galaxy.sent;  // the helper counts from 1 again after a restart
        this.send(action, value);
    }

    // The helper confirms every send; its tile says so for a moment.
    _showSent(sent) {
        const [what] = sent.split(':');
        if (sent === this._sent)
            return;
        this._sent = sent;
        if (!this._sending.delete(what))
            return;
        const tile = this[what];
        reveal(this.tip, false);
        tile.caption.text = 'Sent';
        pop(tile.disc);
        this._later(tile.title, SENT_MS, () => (tile.caption.text = tile.title));
    }

    // Starts what keeps moving while the page is open, or stops it.
    move(on) {
        this._moving = on;
        this._motion = '';
        this._syncMotion();
    }

    _syncMotion() {
        const on = Boolean(this._moving), g = this.galaxy;
        const live = on && Boolean(g?.live), charging = live && g.charging, playing = live && Boolean(g.media?.playing);
        const searching = on && Boolean(g?.reconnecting);
        const now = [on, live, charging, playing, searching].join();
        if (now === this._motion)
            return;
        this._motion = now;
        hover(this.picture, live);
        pulse(this.bolt, charging);
        dance(this.mediaBars, playing);
        this.search?.play(searching);
    }

    _showPicture(g) {
        const searching = Boolean(this.search && g.reconnecting);
        const still = this.art[{offline: 'phone-offline', unpaired: 'phone-unpaired'}[g.status]];
        this.picture.opacity = g.live || searching || still ? 255 : 120;
        if (this.search)
            this.search.visible = searching;
        if (this.picture.ownPicture)
            showArt(this.picture, searching ? null : still || this.art.phone);
    }

    renderPhone(g, state) {
        this.galaxy = g;
        const [status, hint] = STATUS_TEXT[g.status];
        this.caption.text = g.reconnecting ? 'Looking for your phone…' : status;
        reveal(this.notice, Boolean(state.error));
        this.notice.text = state.error || '';
        this._showPicture(g);

        this.hint.text = hint;
        const help = {offline: 'Try again', unavailable: 'Start Zorin Connect', unpaired: 'Open phone settings',
            ambiguous: 'Open phone settings'}[g.status] ?? '';
        this.helpLabel.text = this.helpButton.accessible_name = g.reconnecting ? 'Looking…' : help;
        if (!hint)
            rescueFocus(this.help, this.back);
        reveal(this.help, Boolean(hint));
        this.helpButton.visible = Boolean(help);
        usable(this.helpButton, help && !g.reconnecting);

        const low = g.battery !== null && g.battery <= 15 && !g.charging;
        reveal(this.stats, g.live && (g.battery !== null || g.signal !== null || Boolean(g.network)));
        showPercent(this.battery, g.battery);
        this.battery.style_class = `galaxy-big${low ? ' buds-low' : ''}`;
        this.bolt.visible = g.charging && g.battery !== null;
        this.network.visible = Boolean(g.network);
        this.network.text = g.network;
        this.signal.visible = g.signal !== null;
        if (g.signal !== null)
            this.signal.gicon = fileIcon(this.dir, `signal-${g.signal}`);
        this.meter.visible = this.timeLeft.visible = g.battery !== null;
        this.meter.style_class = `galaxy-meter${g.charging ? ' galaxy-meter-charging' : low ? ' galaxy-meter-low' : ''}`;
        this.meter.show_level((g.battery ?? 0) / 100);
        this.timeLeft.text = phoneBatteryText(g);
        this.stats.accessible_name = [`Battery ${g.battery === null ? 'unknown' : `${g.battery} percent`}`,
            this.timeLeft.text, g.network, g.signal === null ? '' : `signal ${g.signal} of 4`].filter(Boolean).join(', ');

        const zorinShare = !g.packet && g.share;
        this.share.caption.text = this.share.accessible_name = zorinShare ? 'Send file' : 'Quick Share';
        usable(this.share, g.packet || zorinShare);
        usable(this.messages, g.live && g.messages);
        usable(this.gallery, g.live && g.gallery && !g.galleryBusy);
        usable(this.files, g.live && g.gallery && !g.galleryBusy);
        this.gallery.caption.text = g.galleryBusy ? 'Opening…' : 'Gallery';
        this.gallery.accessible_name = g.galleryBusy ? 'Gallery, opening' : 'Gallery';
        usable(this.clipboard, g.clipboardPush);
        usable(this.link, g.link);
        usable(this.keyboard, g.live && g.keyboard);
        usable(this.ringTile, g.ring);
        this._showSent(g.sent);

        const m = g.media;
        if (!m)
            rescueFocus(this.media, this.back);
        reveal(this.media, Boolean(m));
        if (m) {
            this.mediaTitle.text = m.title;
            this.mediaArtist.text = m.artist || 'Playing on your phone';
            this.mediaNote.visible = !m.playing;
            this.mediaBars.visible = m.playing;
            this.mediaToggle.child.icon_name = `media-playback-${m.playing ? 'pause' : 'start'}-symbolic`;
            if (this._lastPlaying !== undefined && this._lastPlaying !== m.playing && this._moving)
                pop(this.mediaToggle.child, 0.78, 260);
            this._lastPlaying = m.playing;
            this.mediaToggle.accessible_name = `${m.playing ? 'Pause' : 'Play'} on the phone`;
            usable(this.mediaToggle, m.toggle);
            usable(this.mediaNext, m.next);
            usable(this.mediaPrevious, m.previous);
        } else {
            this._lastPlaying = undefined;
        }

        const mounted = g.galleryMounted && g.canUnmount && !g.galleryBusy;
        if (!mounted)
            rescueFocus(this.unmount, this.back);
        reveal(this.unmount, mounted);
        this._syncMotion();
    }

    // ---- its settings on this laptop ------------------------------------

    _buildSettings() {
        const heading = pageHeading(this.dir, 'Phone settings', 'Back', () => this.go(this.settingsFrom));
        this.settingsBack = heading.back;
        heading.caption.text = PHONE;
        this.settings.add_child(heading.head);
        this.settingsNotice = wrapped('', 'buds-error');
        this.settings.add_child(this.settingsNotice);
        this.settingsEmpty = wrapped('', 'galaxy-info-banner');
        this.settings.add_child(this.settingsEmpty);
        this.sections = [];
        this.pickers = [];

        // A titled card whose rows each show one value from the phone state.
        const section = title => {
            const name = label(title, 'buds-section');
            const card = box('buds-card', true);
            this.settings.add_child(name);
            this.settings.add_child(card);
            const part = {name, card, rows: []};
            this.sections.push(part);
            return part;
        };
        const flip = (part, title, spoken, glyph, color, key, action, note = null) => {
            const r = switchRow(this.dir, part.card, title, glyph, color,
                () => this.send(action, !this.galaxy[key]), note && detail(note));
            part.rows.push({key, r, spoken});
            return r;
        };

        const clipboard = section('Clipboard');
        this.clipSend = flip(clipboard, 'Laptop → phone', 'Clipboard from laptop to phone', 'clipboard', 'violet',
            'clipboardSend', 'phoneClipboardSend', 'Sends all copied text, even passwords');
        this.clipReceive = flip(clipboard, 'Phone → laptop', 'Clipboard from phone to laptop', 'galaxy-phone', 'violet',
            'clipboardReceive', 'phoneClipboardReceive', 'Tap Send Clipboard on the phone');

        const ringing = section('When the phone rings');
        flip(ringing, 'Pause media', 'Pause media when the phone rings', 'media-playback-pause-symbolic', 'mint',
            'callPause', 'phoneCallPause');
        this.ringVolume = this._volumePicker(ringing, 'when the phone rings', 'ringVolume', 'phoneRingVolume');

        const talking = section('During calls');
        flip(talking, 'Pause media', 'Pause media during calls', 'media-playback-pause-symbolic', 'mint',
            'talkPause', 'phoneTalkPause');
        this.talkVolume = this._volumePicker(talking, 'during calls', 'talkVolume', 'phoneTalkVolume');
        flip(talking, 'Mute laptop microphone', 'Mute laptop microphone during calls', 'mic-mute', 'mint',
            'talkMic', 'phoneTalkMic');

        const alerts = section('Alerts');
        flip(alerts, 'Phone fully charged', 'Alert when the phone is fully charged', 'charging', 'blue',
            'batteryFull', 'phoneBatteryFull');
        flip(alerts, 'Phone battery low', 'Alert when the phone battery is low', 'battery-alert', 'blue',
            'batteryLow', 'phoneBatteryLow');
        flip(alerts, 'Laptop alerts on the phone', 'Show laptop notifications on the phone',
            'preferences-system-notifications-symbolic', 'blue', 'laptopAlerts', 'phoneLaptopAlerts');

        const foot = box('buds-foot');
        const more = button('More phone settings', label('More phone settings'), 'buds-footer',
            () => this.launch('phoneSetup'));
        more.x_expand = true;
        foot.add_child(more);
        const pictures = button('Device pictures', label('Device pictures'), 'buds-footer',
            () => this.launch('pictures'));
        pictures.x_expand = true;
        foot.add_child(pictures);
        this.settings.add_child(foot);
    }

    _volumePicker(part, context, key, action) {
        const value = valueDetail('—');
        const arrow = icon(this.dir, 'pan-down-symbolic', 14);
        const choices = box('buds-presets', true);
        const show = on => {
            reveal(choices, on);
            turn(arrow, on);
        };
        const r = row(this.dir, part.card, 'Laptop volume', 'call', 'mint', arrow, () => show(!choices.visible), value);
        const buttons = [];
        for (const pair of [RING.slice(0, 2), RING.slice(2)]) {
            const line = box('buds-preset-line');
            for (const [id, , long] of pair) {
                const b = button(`Laptop volume ${context}: ${long}`, label(long), 'buds-preset buds-choice', () => {
                    show(false);
                    r.grab_key_focus();
                    if (this.galaxy[key] !== id)
                        this.send(action, id);
                });
                b.x_expand = true;
                b.accessible_role = Atk.Role.RADIO_BUTTON;
                b.volume = id;
                line.add_child(b);
                buttons.push(b);
            }
            choices.add_child(line);
        }
        part.card.add_child(choices);
        show(false);
        part.rows.push({key, r});
        const picker = {r, key, context, value, choices, buttons, arrow, show};
        this.pickers.push(picker);
        return picker;
    }

    collapse() {
        for (const picker of this.pickers)
            picker.show(false);
        reveal(this.tip, false);
        for (const actor of [this.unmount]) {
            actor.remove_transition('opacity');
            actor.remove_transition('translation-y');
            actor.set({opacity: 255, translation_y: 0});
        }
        for (const picker of this.pickers) {
            picker.arrow.remove_transition('rotation-angle-z');
            picker.arrow.rotation_angle_z = 0;
        }
        this._lastPlaying = undefined;
        this._sending.clear();
    }

    renderSettings(g, state) {
        this.galaxy = g;
        reveal(this.settingsNotice, Boolean(state.error));
        this.settingsNotice.text = state.error || '';
        for (const {key, context, value, choices, buttons, show} of this.pickers) {
            const choice = RING.find(([id]) => id === g[key]);
            value.text = choice ? choice[1] : '—';
            const {r} = this.pickers.find(p => p.key === key);
            r.accessible_name = `Laptop volume ${context}, ${choice ? choice[2] : 'unknown'}`;
            if (!choice && choices.visible) {
                rescueFocus(choices, this.settingsBack);
                show(false);
            }
            for (const b of buttons)
                selected(b, b.volume === g[key]);
        }
        // Only what the phone link offers now is listed.
        for (const {name, card, rows} of this.sections) {
            const shown = rows.filter(({key}) => g[key] !== null);
            if (shown.length < rows.length)
                rescueFocus(card, this.settingsBack);
            for (const {key, r, spoken} of rows) {
                r.visible = g[key] !== null;
                if (r.toggle)
                    setSwitch(r, spoken, g[key]);
            }
            name.visible = card.visible = shown.length > 0;
        }
        reveal(this.settingsEmpty, !this.sections.some(({card}) => card.visible));
        this.settingsEmpty.text = STATUS_TEXT[g.status][1] || 'Zorin Connect offers no settings for this phone.';
    }
}
