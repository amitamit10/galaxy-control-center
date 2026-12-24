// SPDX-License-Identifier: GPL-3.0-or-later
// The Galaxy Buds4 Pro pages of the Control Center: the Buds page (battery,
// adaptive noise controls, equalizer, pinch & swipe, audio output and Auto Switch)
// and Buds settings (Pinch and hold, Swipe for volume, laptop features).
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import Pango from 'gi://Pango';
import St from 'gi://St';

import {Gauge, Marked, hover, pop, pulse, reveal, showPercent, toggle, turn} from './motion.js';
import {DEFAULT_BUDS_MODEL, budsBatteryAccessible, budsBatteryState, budsControlsState,
    noiseModeMeta, orderedNoise, sanitizeText} from './state.js';
import {CENTER, bolt, box, button, detail, deviceHeading, icon, label, pageHeading, picture, row, selected, usable,
    valueDetail, wrapped} from './widgets.js';

const ALERT_PRESET_CHOICES = [
    ['standard', 'Standard', 'Standard (20/10%, case 10%)'],
    ['early', 'Early', 'Early (30/15%, case 15%)'],
    ['low', 'Low', 'Low (15%, case 10%)'],
];

export class BudsView {
    // go(page) switches the Control Center page: 'overview', 'buds' or 'budsSettings'.
    constructor(dir, send, launch, go) {
        this.dir = dir;
        this.send = send;
        this.launch = launch;
        this.go = go;
        this.state = {};
        this._banners = new Gio.Settings({schema_id: 'org.gnome.desktop.notifications'});
        this._controls = budsControlsState({});
        this._target = this._controls.target;
        this._modeSig = '';
        this._ambientSig = '';
        this._eqSig = '';

        this.root = box('buds-root galaxy-page', true);
        this.picture = picture(['buds-pair', 'buds']);
        const heading = deviceHeading(dir, DEFAULT_BUDS_MODEL, 'Back to overview', () => go('overview'),
            this.picture);
        this.back = heading.back;
        this.headingTitle = heading.title;
        this.status = heading.caption;
        this.status.text = 'Checking Bluetooth…';
        this.connectLabel = label('Connect');
        this.connect = button('Connect', this.connectLabel, 'buds-connect', () => {
            if (!this._target?.canConnect || this.state.busy)
                return;
            send(this.state.connected ? 'disconnect' : 'connect');
        });
        heading.bar.add_child(this.connect);
        this.root.add_child(heading.head);
        this.battery = box('buds-battery');
        this.battery.x_align = CENTER;
        this.chips = {};
        for (const [key, name] of [['left', 'Left'], ['right', 'Right'], ['single', 'Buds'], ['case', 'Case']]) {
            const chip = box('buds-cell', true);
            const gauge = new Gauge(this._icon(key === 'case' ? 'buds-case' : 'buds', 20));
            chip.add_child(gauge);
            const line = box('buds-cell-line');
            line.x_align = CENTER;
            const side = label(name, 'buds-side');
            line.add_child(side);
            const value = label('—', 'buds-percent');
            line.add_child(value);
            const charge = bolt(dir, 12);
            line.add_child(charge);
            chip.add_child(line);
            this.battery.add_child(chip);
            this.chips[key] = {chip, gauge, value, charge, name: side};
        }
        this.root.add_child(this.battery);
        this.hint = wrapped('Open your case to connect', 'buds-hint');
        this.hint.x_align = CENTER;
        this.hint.clutter_text.set_line_alignment(Pango.Alignment.CENTER);
        this.root.add_child(this.hint);
        this.bluetoothBtn = button('Bluetooth settings', label('Bluetooth settings'), 'buds-secondary', () => {
            if (this._target?.needsBluetooth && !this.state.busy)
                launch('bluetooth');
        });
        this.root.add_child(this.bluetoothBtn);
        this.notice = wrapped('', 'buds-error');
        this.root.add_child(this.notice);

        this.noiseCard = box('buds-card buds-noise', true);
        this.modesBox = box('buds-modes');
        this.modes = [];
        this.modeMarker = new Marked(this.modesBox, new St.Widget({style_class: 'buds-mode-mark',
            x_expand: true, y_expand: true, x_align: CENTER, y_align: Clutter.ActorAlign.START}),
        btn => pop(btn?.disc, 0.78, 280));
        this.noiseCard.add_child(this.modeMarker);
        this.ambient = box('buds-ambient', true);
        this.ambient.add_child(label('Ambient sound volume', 'buds-row-name'));
        const slider = box('buds-slider');
        this.ambient.add_child(slider);
        this.ambientBtns = box('');
        this.ambientLevels = [];
        this.levelMarker = new Marked(this.ambientBtns, new St.Widget({style_class: 'buds-level-knob',
            x_expand: true, y_expand: true, x_align: CENTER, y_align: CENTER}),
        () => pop(this.levelMarker.mark.child, 0.84, 240));
        this.levelMarker.set({style_class: 'buds-levels', y_align: CENTER});
        const nudge = (name, glyph, by) => button(name, this._icon(glyph, 14), 'buds-nudge', () => {
            const next = this.ambientLevels[this._ambientAt() + by];
            if (next && this._controls?.ambientAvailable && !this.state.busy)
                send('ambient', next.ambientIndex);
        });
        this.ambientLess = nudge('Less ambient sound', 'list-remove-symbolic', -1);
        this.ambientMore = nudge('More ambient sound', 'list-add-symbolic', 1);
        slider.add_child(this.ambientLess);
        slider.add_child(this.levelMarker);
        slider.add_child(this.ambientMore);
        this.noiseCard.add_child(this.ambient);
        this.root.add_child(this.noiseCard);

        this.tools = box('buds-card buds-tools', true);
        this.eqName = valueDetail('—');
        this.eqArrow = this._icon('pan-down-symbolic', 14);
        this.eq = this._row(this.tools, 'Equalizer', 'tune', 'violet', this.eqArrow, () => {
            this.showEq(!this.presets.visible);
        }, this.eqName);
        this.presets = box('buds-presets', true);
        this.eqButtons = [];
        this.tools.add_child(this.presets);
        this.showEq(false);
        this.touchToggle = toggle();
        this.touch = this._row(this.tools, 'Pinch & swipe', 'input-touchpad-symbolic', 'mint',
            this.touchToggle, () => {
                if (this._controls?.touchAvailable && !this.state.busy)
                    send('touch', this._controls.touch === 1 ? 0 : 1);
            });
        this.touch.accessible_role = Atk.Role.CHECK_BOX;
        this.root.add_child(this.tools);
        this.profile = button('Retry Buds controls', label('Retry Buds controls'), 'buds-secondary',
            () => send('profile'));
        this.root.add_child(this.profile);

        this.serviceCard = box('buds-card', true);
        this.audioLabel = valueDetail();
        this.output = this._row(this.serviceCard, 'Audio output', 'audio-speakers-symbolic', 'blue',
            this._icon('swap', 16), () => send('output', this.state.output === 'buds' ? 'speaker' : 'buds'),
            this.audioLabel);
        this.autoToggle = toggle();
        // Auto Switch is the Seuil Buds handoff service. It is not the Zorin
        // Connect phone link shown on the Phone page.
        this.phone = label('', 'buds-detail');
        this.phone.opacity = 195;
        this.auto = this._row(this.serviceCard, 'Auto Switch', 'swap', 'blue', this.autoToggle, () => {
            if (this._controls?.installed && !this.state.busy)
                send('auto', !this._controls.auto);
        }, this.phone);
        this.auto.accessible_role = Atk.Role.CHECK_BOX;
        this.root.add_child(this.serviceCard);

        const more = box('buds-card', true);
        this.preferencesButton = this._row(more, 'Buds settings', 'preferences-system-symbolic', 'amber',
            this._icon('go-next-symbolic', 16), () => go('budsSettings'));
        this._row(more, 'Sound settings', 'audio-volume-high-symbolic', 'violet',
            this._icon('go-next-symbolic', 16), () => launch('sound'));
        this.root.add_child(more);

        this.autoFoot = box('buds-foot');
        this.retry = button('Retry Auto Switch', label('Retry Auto Switch'), 'buds-footer', () => {
            if (this._controls?.installed && !this.state.busy)
                send('retry');
        });
        this.retry.x_expand = true;
        this.autoFoot.add_child(this.retry);
        this.autoSetup = button('Open Auto Switch settings', label('Auto Switch setup'), 'buds-footer',
            () => launch('settings'));
        this.autoSetup.x_expand = true;
        this.autoFoot.add_child(this.autoSetup);
        this.root.add_child(this.autoFoot);

        this._buildPreferences(launch);
        this.render({});
    }

    _buildPreferences(launch) {
        this.preferences = box('buds-root galaxy-page', true);
        const heading = pageHeading(this.dir, 'Buds settings', `Back to ${DEFAULT_BUDS_MODEL}`, () => this.go('buds'));
        heading.caption.text = DEFAULT_BUDS_MODEL;
        this.prefsBack = heading.back;
        this.prefsCaption = heading.caption;
        this.preferences.add_child(heading.head);
        this.feedback = wrapped('', 'buds-error');
        this.preferences.add_child(this.feedback);
        this.gesturesSection = label('Pinch and hold', 'buds-section');
        this.preferences.add_child(this.gesturesSection);
        this.gestures = box('buds-card', true);
        this.gestureHelp = wrapped('', 'buds-gesture-hint');
        this.gestures.add_child(this.gestureHelp);
        this.switches = [];
        const addSwitch = (group, key, title, glyph, color, hint = '') => {
            const knob = toggle();
            const detail = hint ? wrapped(hint, 'buds-detail') : null;
            if (detail)
                detail.opacity = 205;
            const r = this._row(group, title, glyph, color, knob, () => {
                if (this.state.busy || typeof this._controls?.[key] !== 'boolean')
                    return;
                this.send(key, !this._controls[key]);
            }, detail);
            r.accessible_role = Atk.Role.CHECK_BOX;
            const entry = {row: r, toggle: knob, title, key, detail};
            this.switches.push(entry);
            return entry;
        };
        this.holdSwitch = addSwitch(this.gestures, 'holdGesture', 'Pinch and hold', 'buds', 'mint',
            'Runs the actions below');
        this.pickers = [];
        for (const [key, side] of [['holdL', 'Left'], ['holdR', 'Right']]) {
            const value = valueDetail('—');
            const arrow = this._icon('pan-down-symbolic', 14);
            const r = this._row(this.gestures, side, 'buds', 'mint', arrow, () => {
                this._showChoices(this.openPicker === key ? null : key);
            }, value);
            this.pickers.push({key, side, row: r, value, arrow});
        }
        this.choices = box('buds-presets', true);
        this.choices.hide();
        this.gestures.add_child(this.choices);
        this.swipeSwitch = addSwitch(this.gestures, 'swipeVolume', 'Swipe for volume',
            'audio-volume-high-symbolic', 'violet', 'Swipe up or down on the blade');
        this.gestureReadOnly = box('buds-gesture-readonly', true);
        this.gestureReadOnlySummary = wrapped('', 'buds-row-name');
        this.gestureReadOnlyNote = wrapped('', 'buds-detail');
        this.gestureReadOnlyNote.opacity = 205;
        this.gestureReadOnly.add_child(this.gestureReadOnlySummary);
        this.gestureReadOnly.add_child(this.gestureReadOnlyNote);
        this.gestureReadOnly.hide();
        this.gestures.add_child(this.gestureReadOnly);
        this.preferences.add_child(this.gestures);

        this.gestureGuide = box('buds-card galaxy-info-card', true);
        this.gestureGuide.add_child(label('Blade gestures', 'buds-row-name'));
        this.gestureGuide.add_child(wrapped(
            'Pinch once to play/pause or answer calls · twice for next track · 3× for previous · ' +
            'Pinch & hold to decline calls or run your shortcut · Swipe blade up/down for volume.',
            'galaxy-info-text'));
        this.preferences.add_child(this.gestureGuide);

        this.preferences.add_child(label('On this laptop', 'buds-section'));
        const local = box('buds-card', true);
        addSwitch(local, 'pauseOnRemove', 'Pause on removal', 'media-playback-pause-symbolic', 'blue');
        // Both stay on but show nothing on screen under Do Not Disturb: say so.
        this.quietHints = [
            addSwitch(local, 'showPopup', 'Connection pop-up', 'buds', 'violet',
                'Hidden while Do Not Disturb is on'),
            addSwitch(local, 'lowAlerts', 'Low battery alerts', 'battery-alert', 'mint',
                'Silent while Do Not Disturb is on'),
        ].map(entry => entry.detail);
        this.alertPresetValue = valueDetail('Standard');
        this.alertPresetArrow = this._icon('pan-down-symbolic', 14);
        this.alertPresetRow = this._row(local, 'Alert levels',
            'battery-alert', 'mint', this.alertPresetArrow,
            () => this._showAlertPresets(!this.alertPresetChoices.visible), this.alertPresetValue);
        this.alertPresetChoices = box('buds-presets', true);
        this.alertPresetButtons = [];
        for (const [id, short, long] of ALERT_PRESET_CHOICES) {
            const b = button(`Low battery alert levels: ${long}`, label(long),
                'buds-preset buds-choice', () => {
                    this._showAlertPresets(false);
                    if (this.preferences.visible)
                        this.alertPresetRow.grab_key_focus();
                    if (this.state.lowAlertPreset !== id)
                        this.send('lowAlertPreset', id);
                });
            b.x_expand = true;
            b.accessible_role = Atk.Role.RADIO_BUTTON;
            b.presetId = id;
            b.short = short;
            this.alertPresetChoices.add_child(b);
            this.alertPresetButtons.push(b);
        }
        local.add_child(this.alertPresetChoices);
        this._showAlertPresets(false);
        this.testPopupRow = this._row(local, 'Preview connection pop-up', 'buds', 'violet',
            this._icon('go-next-symbolic', 16), () => this.send('testPopup', null),
            detail('Hidden while Do Not Disturb is on'));
        this._syncQuiet();
        this.preferences.add_child(local);
        const history = box('buds-card', true);
        this._row(history, 'Battery history', 'battery-good-symbolic', 'blue',
            this._icon('go-next-symbolic', 16), () => launch('history'));
        this._row(history, 'Device pictures', 'gallery', 'violet',
            this._icon('go-next-symbolic', 16), () => launch('pictures'));
        this.preferences.add_child(history);
    }

    _rescueFocus(container, fallback) {
        if (!fallback)
            return;
        let actor = typeof global !== 'undefined' ? (global.stage?.get_key_focus?.() ?? null) : null;
        while (actor) {
            if (actor === container) {
                fallback.grab_key_focus();
                return;
            }
            actor = actor.get_parent();
        }
    }

    _makeModeButton(meta) {
        const content = box('buds-mode-content', true);
        // Discs stay on one line whether a label takes one line or two.
        content.set({y_expand: true, y_align: Clutter.ActorAlign.START});
        // The discs are joined by a line; _rebuildModes hides its two loose ends.
        const step = box('buds-step');
        const line = () => new St.Widget({style_class: 'buds-step-line', x_expand: true, y_align: CENTER});
        const before = line(), after = line();
        const disc = new St.Bin({style_class: 'buds-disc', child: this._icon(meta.glyph, 20)});
        step.add_child(before);
        step.add_child(disc);
        step.add_child(after);
        content.add_child(step);
        const caption = wrapped(meta.label, 'buds-mode-label');
        caption.x_align = CENTER;
        caption.clutter_text.set_line_alignment(Pango.Alignment.CENTER);
        content.add_child(caption);
        const b = button(meta.label, content, 'buds-mode', () => {
            if (this._controls?.noiseAvailable && !this.state.busy)
                this.send('noise', meta.index);
        });
        b.x_expand = true;
        b.y_align = Clutter.ActorAlign.FILL;
        b.accessible_role = Atk.Role.RADIO_BUTTON;
        b.noiseIndex = meta.index;
        b.disc = disc;
        b.ends = [before, after];
        return b;
    }

    _rebuildModes(noiseOptions) {
        const sig = noiseOptions.map(o => `${o.index}:${o.label}`).join('|');
        if (sig === this._modeSig)
            return;
        this._modeSig = sig;
        this._rescueFocus(this.modesBox, this.root.visible ? this.back : null);
        this.modeMarker.moveTo(null);
        this.modesBox.destroy_all_children();
        this.modes = [];
        for (const opt of orderedNoise(noiseOptions)) {
            const b = this._makeModeButton(noiseModeMeta(opt));
            this.modesBox.add_child(b);
            this.modes.push(b);
        }
        if (this.modes.length) {
            this.modes[0].ends[0].opacity = 0;
            this.modes.at(-1).ends[1].opacity = 0;
        }
    }

    _ambientAt() {
        return this.ambientLevels.findIndex(b => b.ambientIndex === this._controls?.ambient);
    }

    _makeAmbientButton(opt) {
        const bar = new St.Widget({style_class: 'buds-level-bar', x_align: CENTER, y_align: CENTER});
        const b = button(`Ambient level, ${opt.label}`, bar, 'buds-level', () => {
            if (this._controls?.ambientAvailable && !this.state.busy)
                this.send('ambient', opt.index);
        });
        b.accessible_role = Atk.Role.RADIO_BUTTON;
        b.x_expand = true;
        b.ambientIndex = opt.index;
        return b;
    }

    _rebuildAmbient(ambientOptions) {
        const sig = ambientOptions.map(o => `${o.index}:${o.label}`).join('|');
        if (sig === this._ambientSig)
            return;
        this._ambientSig = sig;
        this._rescueFocus(this.ambientBtns, this.root.visible ? this.back : null);
        this.levelMarker.moveTo(null);
        this.ambientBtns.destroy_all_children();
        this.ambientLevels = [];
        for (const opt of ambientOptions) {
            const b = this._makeAmbientButton(opt);
            this.ambientBtns.add_child(b);
            this.ambientLevels.push(b);
        }
    }

    _makeEqButton(opt) {
        const b = button(opt.label, label(opt.label), 'buds-preset buds-eq-preset', () => {
            if (this._controls?.eqAvailable && !this.state.busy)
                this.send('eq', opt.index);
            this.showEq(false);
            if (this.root.visible)
                this.eq.grab_key_focus();
        });
        b.x_expand = true;
        b.accessible_role = Atk.Role.RADIO_BUTTON;
        b.eqIndex = opt.index;
        return b;
    }

    _rebuildEq(eqOptions) {
        const sig = eqOptions.map(o => `${o.index}:${o.label}`).join('|');
        if (sig === this._eqSig)
            return;
        this._eqSig = sig;
        this._rescueFocus(this.presets, this.root.visible ? this.eq : null);
        this.presets.destroy_all_children();
        this.eqButtons = [];
        const cols = eqOptions.length === 4 ? 2 : 3;
        let line;
        eqOptions.forEach((opt, i) => {
            if (i % cols === 0) {
                line = box('buds-preset-line');
                this.presets.add_child(line);
            }
            const b = this._makeEqButton(opt);
            line.add_child(b);
            this.eqButtons.push(b);
        });
    }

    // Starts what keeps moving while the Buds page is open, or stops it.
    move(on) {
        this._moving = on;
        this._motion = '';
        this._syncMotion();
    }

    _syncMotion() {
        const on = Boolean(this._moving);
        const bat = on && Boolean(this.battery?.visible);
        const chips = this.chips ? Object.values(this.chips) : [];
        const sig = [on, ...chips.map(c => bat && c.chip.visible && c.charge.visible)].join();
        if (sig === this._motion)
            return;
        this._motion = sig;
        hover(this.picture, on);
        for (const c of chips)
            pulse(c.charge, bat && c.chip.visible && c.charge.visible);
    }

    // Called when the Control Center leaves or enters a Buds page.
    collapse() {
        this.showEq(false);
        this._showChoices(null);
        this._showAlertPresets(false);
        this._syncQuiet();
        for (const actor of [this.ambient, this.gestureHelp, this.gestureReadOnly]) {
            if (!actor)
                continue;
            actor.remove_transition('opacity');
            actor.remove_transition('translation-y');
            actor.set({opacity: 255, translation_y: 0});
        }
        for (const arrow of [this.eqArrow, this.alertPresetArrow, ...this.pickers.map(p => p.arrow)]) {
            if (!arrow)
                continue;
            arrow.remove_transition('rotation-angle-z');
            arrow.rotation_angle_z = 0;
        }
    }

    _showAlertPresets(show) {
        if (!this.alertPresetChoices)
            return;
        reveal(this.alertPresetChoices, show);
        turn(this.alertPresetArrow, show);
    }

    _syncQuiet() {
        const quiet = !this._banners.get_boolean('show-banners');
        for (const hint of this.quietHints)
            hint.visible = quiet;
    }

    _showChoices(key) {
        this.openPicker = key;
        this._rescueFocus(this.choices, this.preferences.visible ? this.prefsBack : null);
        this.choices.destroy_all_children();
        reveal(this.choices, Boolean(key));
        for (const p of this.pickers)
            turn(p.arrow, key === p.key);
        if (!key)
            return;
        let line;
        const picker = this.pickers.find(p => p.key === key);
        const side = key === 'holdL' ? 'Left' : 'Right';
        (this._controls?.holdOptions || []).forEach(([id, text], i) => {
            if (i % 2 === 0) {
                line = box('buds-preset-line');
                this.choices.add_child(line);
            }
            const short = id === 'noise' ? 'Noise controls' : text;
            const b = button(side + ', ' + text, label(short), 'buds-preset buds-choice', () => {
                this._showChoices(null);
                if (this.preferences.visible && picker)
                    picker.row.grab_key_focus();
                if (this._controls?.[key] !== id && !this.state.busy)
                    this.send(key, id);
            });
            b.accessible_role = Atk.Role.RADIO_BUTTON;
            b.x_expand = true;
            selected(b, this._controls?.[key] === id);
            line.add_child(b);
        });
    }

    _renderPreferences(controls, state) {
        const ready = controls.target.ready;
        const model = controls.target.model;
        this.prefsCaption.text = model.full;
        this.prefsBack.accessible_name = `Back to ${model.full}`;
        this.feedback.text = state.error || '';
        reveal(this.feedback, Boolean(state.error));

        const options = Object.fromEntries(controls.holdOptions);
        const hasOptions = controls.holdOptions.length > 0;
        const hasHoldPickers = hasOptions && this.pickers.some(p => controls[p.key] !== null);
        const hasHoldSwitch = controls.holdGesture !== null;
        const hasSwipe = controls.swipeVolume !== null;
        const showHoldRO = !hasHoldSwitch && controls.holdGestureReadOnly !== null;
        const showSwipeRO = !hasSwipe && controls.swipeVolumeReadOnly !== null;
        const hasReadOnly = showHoldRO || showSwipeRO;
        const anyGesture = hasHoldPickers || hasHoldSwitch || hasSwipe || hasReadOnly;

        this.gesturesSection.text = hasSwipe && (hasHoldPickers || hasHoldSwitch) ? 'Pinch & swipe'
            : hasSwipe ? 'Earbud gestures' : 'Pinch and hold';
        this.holdSwitch.detail.text = hasHoldPickers ? 'Runs the actions below' : 'Pinch and hold on either earbud';

        const roParts = [];
        if (showSwipeRO)
            roParts.push(`Volume swipe ${controls.swipeVolumeReadOnly ? 'on' : 'off'}`);
        if (showHoldRO)
            roParts.push(`Pinch and hold ${controls.holdGestureReadOnly ? 'on' : 'off'}`);
        reveal(this.gestureReadOnly, ready && hasReadOnly);
        if (this.gestureReadOnly.visible) {
            this.gestureReadOnlySummary.text = roParts.join(' · ');
            this.gestureReadOnlyNote.text = showHoldRO && controls.holdGestureReadOnly === false
                ? 'Turn on pinch and hold on your phone in Settings → Galaxy Buds4 Pro → Earbud controls.'
                : 'Change these on your phone in Settings → Galaxy Buds4 Pro → Earbud controls.';
        }

        // Gestures stay editable when pinch & swipe master switch is off: the
        // Buds keep the choice and apply it once controls are turned on.
        this.gestureHelp.text = !ready ? `Connect your ${model.full} to change gestures.`
            : !anyGesture ? 'Pinch and swipe gesture controls are unavailable right now.'
                : controls.touch === 0 ? 'Pinch & swipe controls are off. These choices apply when you turn them on.'
                    : hasHoldPickers && controls.holdGesture === false
                        ? 'Pinch and hold is off. Turn it on to use these actions.' : '';
        reveal(this.gestureHelp, Boolean(this.gestureHelp.text));

        if (this.openPicker && (!ready || state.busy || !hasOptions || controls[this.openPicker] == null))
            this._showChoices(null);
        for (const p of this.pickers) {
            p.row.visible = ready && hasOptions && controls[p.key] !== null;
            p.value.text = options[controls[p.key]] ?? 'Other';
            p.row.accessible_name = `${p.side} pinch and hold, ${p.value.text}`;
            usable(p.row, ready && !state.busy);
        }
        for (const {row: r, toggle: knob, title, key} of this.switches) {
            const gesture = key === 'holdGesture' || key === 'swipeVolume';
            if (gesture) {
                const value = controls[key];
                r.visible = ready && typeof value === 'boolean';
                knob.state = Boolean(value);
                selected(r, knob.state);
                r.accessible_name = `${title}, ${knob.state ? 'on' : 'off'}`;
                usable(r, ready && !state.busy && typeof value === 'boolean');
            } else {
                const value = typeof state[key] === 'boolean' ? state[key] : null;
                r.visible = true;
                knob.state = Boolean(value);
                selected(r, knob.state);
                r.accessible_name = `${title}, ${knob.state ? 'on' : 'off'}`;
                usable(r, !state.busy && value !== null);
            }
        }
        const preset = ALERT_PRESET_CHOICES.find(([id]) => id === state.lowAlertPreset);
        const hasPreset = Boolean(preset);
        if (!hasPreset && this.alertPresetChoices.visible) {
            this._rescueFocus(this.alertPresetChoices, this.preferences.visible ? this.prefsBack : null);
            this._showAlertPresets(false);
        }
        this.alertPresetRow.visible = hasPreset;
        this.testPopupRow.visible = hasPreset;
        if (hasPreset) {
            this.alertPresetValue.text = preset[1];
            this.alertPresetRow.accessible_name = `Alert levels, ${preset[2]}`;
            usable(this.alertPresetRow, !state.busy);
            for (const b of this.alertPresetButtons)
                selected(b, b.presetId === preset[0]);
            usable(this.testPopupRow, true);
        }
    }

    _icon(name, size) {
        return icon(this.dir, name, size);
    }

    _row(parent, text, glyph, color, suffix, callback, detail = null) {
        return row(this.dir, parent, text, glyph, color, suffix, callback, detail);
    }

    showEq(show) {
        reveal(this.presets, show);
        turn(this.eqArrow, show);
    }

    render(state, cachedControls = null, cachedBattery = null) {
        this.state = state;
        const controls = cachedControls ?? budsControlsState(state);
        this._controls = controls;
        const target = controls.target;
        this._target = target;
        const model = target.model;
        const busy = target.busy;
        const connected = target.connected;
        const ready = target.ready;

        this.headingTitle.text = model.full;
        this.status.text = target.status;

        this.connect.visible = !target.needsBluetooth;
        reveal(this.bluetoothBtn, target.needsBluetooth);
        usable(this.bluetoothBtn, target.needsBluetooth && !busy);
        if (target.canConnect) {
            this.connectLabel.text = connected ? 'Disconnect' : 'Connect';
            this.connect.accessible_name = this.connectLabel.text;
            selected(this.connect, connected);
            usable(this.connect, !busy);
        } else {
            this.connectLabel.text = 'Connect';
            this.connect.accessible_name = 'Connect';
            selected(this.connect, false);
            usable(this.connect, false);
        }

        const b = cachedBattery ?? budsBatteryState(state);
        const ears = b.mode === 'ears';
        const single = b.mode === 'single';
        this.battery.visible = b.connected && b.mode !== 'none';
        const setChip = (key, visible, val, charging) => {
            const c = this.chips[key];
            c.chip.visible = visible;
            if (!visible)
                return;
            showPercent(c.value, val);
            c.charge.visible = charging;
            const low = val !== null && val <= 15 && !charging;
            c.value.style_class = low ? 'buds-percent buds-low' : 'buds-percent';
            c.gauge.low = low;
            c.gauge.show_level((val ?? 0) / 100);
        };
        // One figure for both earbuds when there is nothing to tell apart.
        const same = ears && b.left !== null && b.left === b.right && b.leftCharging === b.rightCharging;
        setChip('left', ears, b.left, b.leftCharging);
        setChip('right', ears && !same, b.right, b.rightCharging);
        this.chips.left.name.text = same ? 'Left • Right' : 'Left';
        setChip('single', single, b.single, false);
        setChip('case', b.connected && b.case !== null, b.case, b.caseCharging);
        this.battery.accessible_name = budsBatteryAccessible(b, {
            leftLabel: 'Left earbud',
            rightLabel: 'Right earbud',
            caseLabel: 'Case',
            budsLabel: 'Buds',
        });

        // The battery line and Disconnect already say it is connected.
        this.status.visible = !(this.battery.visible && connected && ready);

        reveal(this.hint, target.known && !ready && !state.error);
        this.hint.text = target.phase === 'off' ? `Turn on Bluetooth to use your ${model.full}.`
            : target.phase === 'unpaired'
                ? 'With both earbuds in the open case, hold the back button for over 3 seconds until the light flashes. Select Galaxy Buds4 Pro in Bluetooth settings.'
                : target.phase === 'ambiguous'
                    ? 'Multiple sets of Buds4 Pro are paired. Keep one paired in Bluetooth settings to use these controls.'
                    : target.phase === 'unavailable'
                        ? 'Bluetooth service is unavailable on this laptop.'
                        : connected ? 'Earbud controls unavailable.'
                            : 'Open the case and tap Connect.';

        reveal(this.notice, Boolean(state.error));
        this.notice.text = state.error || '';

        this._rebuildModes(controls.noiseAvailable ? controls.noiseOptions : []);
        reveal(this.noiseCard, controls.noiseAvailable);
        for (const btn of this.modes) {
            selected(btn, controls.noise === btn.noiseIndex);
            usable(btn, !busy && controls.noiseAvailable);
        }
        this.modeMarker.moveTo(this.modes.find(btn => btn.noiseIndex === controls.noise) ?? null);

        this._rebuildAmbient(controls.ambientAvailable ? controls.ambientOptions : []);
        reveal(this.ambient, controls.ambientAvailable);
        const level = this._ambientAt();
        const adjustable = !busy && controls.ambientAvailable;
        this.ambientLevels.forEach((btn, i) => {
            selected(btn, i === level);
            usable(btn, adjustable);
        });
        this.levelMarker.moveTo(this.ambientLevels[level] ?? null);
        usable(this.ambientLess, adjustable && level > 0);
        usable(this.ambientMore, adjustable && level >= 0 && level < this.ambientLevels.length - 1);

        this._rebuildEq(controls.eqAvailable ? controls.eqOptions : []);
        this.eq.visible = controls.eqAvailable;
        this.eqName.text = controls.eqLabel || '—';
        this.eq.accessible_name = `Equalizer, ${this.eqName.text}`;
        usable(this.eq, !busy && controls.eqAvailable);
        for (const btn of this.eqButtons) {
            selected(btn, btn.eqIndex === controls.eq);
            usable(btn, !busy && controls.eqAvailable);
        }
        if (!controls.eqAvailable)
            this.showEq(false);

        this.touch.visible = controls.touchAvailable;
        this.touchToggle.state = controls.touch === 1;
        selected(this.touch, controls.touch === 1);
        this.touch.accessible_name = `Pinch & swipe controls, ${controls.touch === 1 ? 'on' : 'off'}`;
        usable(this.touch, !busy && controls.touchAvailable);

        reveal(this.tools, controls.eqAvailable || controls.touchAvailable);

        reveal(this.profile, connected && !ready);
        usable(this.profile, !busy);

        const codec = connected && state.output === 'buds' ? sanitizeText(state.codec, '', 20) : '';
        this.audioLabel.text = state.output === 'buds'
            ? (codec ? `${model.full} · ${codec}` : model.full)
            : state.output === 'speaker' ? 'Laptop speakers' : 'Other output';
        this.output.visible = connected;
        this.output.budsIcon.icon_name = state.output === 'buds'
            ? 'audio-headphones-symbolic' : 'audio-speakers-symbolic';
        if (connected && this._lastOutput !== undefined && this._lastOutput !== state.output && this._moving)
            pop(this.output.budsIcon, 0.76, 260);
        this._lastOutput = connected ? state.output : undefined;
        const destination = state.output === 'buds' ? 'laptop speakers' : model.full;
        this.output.accessible_name = `Switch audio to ${destination}`;
        usable(this.output, !busy && (state.speaker || state.output !== 'buds'));

        this.auto.visible = controls.installed;
        this.autoToggle.state = controls.auto;
        selected(this.auto, controls.auto);
        this.phone.text = `Buds handoff · ${state.phone ?? 'Checking…'}`;
        this.auto.accessible_name = `Auto Switch, Buds handoff, ${controls.auto ? 'on' : 'off'}, ${state.phone ?? 'checking'}`;
        usable(this.auto, controls.installed && !busy);
        this.serviceCard.visible = this.output.visible || this.auto.visible;

        reveal(this.autoFoot, controls.installed);
        this.autoSetup.visible = controls.installed;
        this.retry.visible = controls.installed && Boolean(state.canRetry && state.phone !== 'Connected');
        usable(this.retry, controls.installed && !busy);

        this._renderPreferences(controls, state);
        this._syncMotion();
    }
}
