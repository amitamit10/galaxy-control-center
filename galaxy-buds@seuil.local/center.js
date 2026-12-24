// SPDX-License-Identifier: GPL-3.0-or-later
// Galaxy Control Center: the top bar status (Galaxy S26 Ultra and Buds4 Pro), the
// overview, and navigation between it and the Phone, Buds, Find and SmartThings pages.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import St from 'gi://St';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PopupMenu from 'resource:///org/gnome/shell/ui/popupMenu.js';
import {ensureActorVisibleInScrollView} from 'resource:///org/gnome/shell/misc/animationUtils.js';

import {DEFAULT_BUDS_MODEL, STATUS_TEXT, budsBatteryAccessible, budsBatteryState, budsControlsState,
    clipboardSummary, noiseModeMeta, orderedNoise, phoneState, shareState, smartState,
    smartStatusText} from './state.js';
import {Marked, enter, fadeTo, pulse, reveal, settle, showPercent} from './motion.js';
import {BudsView} from './view.js';
import {FindView} from './find_view.js';
import {PhoneView} from './phone_view.js';
import {ShareView} from './share_view.js';
import {SmartThingsView} from './smartthings_view.js';
import {CENTER, bolt, box, button, detail, fileIcon, followTheme, icon, label, onFocus, rescueFocus, row, selected,
    setSwitch, switchRow, usable, wrapped} from './widgets.js';

// A launch can fail after the menu closed; errors this soon after it are notified.
const ERROR_WINDOW_US = 20 * GLib.USEC_PER_SEC;

export class GalaxyCenter {
    constructor(host, dir, send, launch) {
        this.host = host;
        this.dir = dir;
        this.send = send;
        this.launch = launch;
        this.state = {};
        this.page = 'overview';
        this._buildPanel();
        const item = new PopupMenu.PopupBaseMenuItem({reactive: false, activate: false, can_focus: false});
        item.style_class = 'buds-shell-item';
        // Pages scroll inside the menu when the screen is too short for them.
        this.scroll = new St.ScrollView({style_class: 'galaxy-scroll', x_expand: true, y_expand: true,
            hscrollbar_policy: St.PolicyType.NEVER, vscrollbar_policy: St.PolicyType.AUTOMATIC,
            overlay_scrollbars: true});
        this.stack = new St.BoxLayout({vertical: true, x_expand: true});
        this.scroll.set_child(this.stack);
        followTheme(this.stack);
        item.add_child(this.scroll);
        host.menu.addMenuItem(item);
        onFocus(actor => {
            if (this.scroll.get_stage())
                ensureActorVisibleInScrollView(this.scroll, actor);
        });
        this.buds = new BudsView(dir, send, launch, page => this.go(page));
        this.find = new FindView(dir, send, action => this._external(action), page => this.go(page));
        this.phone = new PhoneView(dir, send, action => this._external(action), launch, page => this.go(page),
            () => this._ringPhone());
        this.share = new ShareView(dir, send, (action, value) => this._external(action, value),
            page => this.go(page));
        this.smartThings = new SmartThingsView(dir, send, action => this._external(action),
            page => this.go(page), () => Boolean(this.host?.menu?.isOpen));
        this.pages = {
            overview: this._buildOverview(),
            phone: this.phone.root,
            phoneSettings: this.phone.settings,
            find: this.find.root,
            share: this.share.root,
            smartThings: this.smartThings.root,
            buds: this.buds.root,
            budsSettings: this.buds.preferences,
        };
        for (const page of Object.values(this.pages))
            this.stack.add_child(page);
        this._dirty = new Set();
        this.go('overview', false);
        this.render({});
        this._flushAll();
    }

    // ---- top bar -------------------------------------------------------

    _buildPanel() {
        const panel = new St.BoxLayout({style_class: 'galaxy-panel', y_align: CENTER});
        this.budsIcon = icon(this.dir, 'buds', 16);
        this.budsIcon.add_style_class_name('system-status-icon');
        panel.add_child(this.budsIcon);
        this.panelPhone = new St.BoxLayout({style_class: 'galaxy-panel-phone', y_align: CENTER});
        this.panelPhone.add_child(icon(this.dir, 'galaxy-phone', 14));
        this.panelBattery = label('', 'galaxy-panel-text');
        this.panelPhone.add_child(this.panelBattery);
        this.panelBolt = icon(this.dir, 'charging', 12);
        this.panelBolt.add_style_class_name('galaxy-bolt');
        this.panelPhone.add_child(this.panelBolt);
        this.panelNetwork = label('', 'galaxy-panel-text galaxy-panel-network');
        this.panelPhone.add_child(this.panelNetwork);
        this.panelSignal = new St.Icon({icon_size: 14, y_align: CENTER, style_class: 'galaxy-panel-signal'});
        this.panelPhone.add_child(this.panelSignal);
        panel.add_child(this.panelPhone);
        followTheme(panel);
        this.host.add_child(panel);
    }

    _renderPanel(g, target, state) {
        const connected = Boolean(state.connected);
        fadeTo(this.budsIcon, connected ? 255 : 184, 240);
        this.panelPhone.visible = g.live;
        this.panelBattery.visible = g.battery !== null;
        this.panelBattery.text = g.battery !== null ? `${g.battery}%` : '';
        const low = g.battery !== null && g.battery <= 15 && !g.charging;
        this.panelBattery.style_class = `galaxy-panel-text${low ? ' buds-low' : ''}`;
        this.panelBolt.visible = g.charging && g.battery !== null;
        this.panelNetwork.visible = Boolean(g.network);
        this.panelNetwork.text = g.network;
        this.panelSignal.visible = g.signal !== null;
        if (g.signal !== null)
            this.panelSignal.gicon = fileIcon(this.dir, `signal-${g.signal}`);
        const phone = !g.live ? `phone ${STATUS_TEXT[g.status][0].toLowerCase()}`
            : [`phone battery ${g.battery === null ? 'unknown' : `${g.battery} percent`}`,
                g.charging ? 'charging' : '', g.network,
                g.signal === null ? '' : `signal ${g.signal} of 4 bars`].filter(Boolean).join(', ');
        this.host.accessible_name = `Galaxy Control Center. S26 Ultra ${phone}. ${target.model.full} ${target.overviewStatus}`;
    }

    // ---- navigation ----------------------------------------------------

    go(page, focus = true) {
        const from = this.page;
        if (from === 'smartThings' && page !== 'smartThings') {
            if (this.smartThings?.hasPending() || this.smartThings?.isAwaitingPrepare())
                this.send('smartCancel', null);
            this.smartThings?.markDismissed();
        }
        this.page = page;
        if (page === 'phoneSettings')
            this.phone.settingsFrom = from === 'overview' ? from : 'phone';
        if (page === 'share')
            this.share.from = from === 'phone' ? from : 'overview';
        this.rest(from);
        this.buds?.collapse();
        this.find?.collapse();
        this.phone?.collapse();
        this.share?.collapse();
        this.smartThings?.collapse();
        this._confirm(false);
        for (const [name, actor] of Object.entries(this.pages))
            actor.visible = name === page;
        this._flushPage(page);
        if (page === 'smartThings' && this.smartThings?.hasStalePending())
            this.send('smartCancel', null);
        this.scroll.vadjustment.value = 0;
        if (!focus || !this.host.menu.isOpen)
            return;
        this.arrive(page === 'overview' || from.endsWith('Settings') ? -28 : 28);
        const target = page === 'overview'
            ? from === 'phoneSettings' ? this.phoneSettingsButton
                : from.startsWith('buds') ? this.budsCard
                    : from === 'find' ? this.findRow
                    : from === 'share' ? this.quickShare
                        : from === 'smartThings' ? this.smartRow
                            : this.phoneCard
            : page === 'phone' ? from === 'phoneSettings' ? this.phone.settingsRow
                : from === 'share' ? this.phone.share : this.phone.back
                : page === 'share' ? this.share.back
                : page === 'phoneSettings' ? this.phone.settingsBack
                : page === 'find' ? this.find.back
                    : page === 'smartThings' ? (this.smartThings.hasPending()
                        ? this.smartThings.confirmCancel : this.smartThings.back)
                        : page === 'buds' ? from === 'budsSettings' ? this.buds.preferencesButton : this.buds.back
                            : this.buds.prefsBack;
        target.grab_key_focus();
    }

    // The current page plays its entrance, from the side when coming from another page.
    arrive(dx = 0) {
        this._flushPage(this.page);
        enter(this.pages[this.page], dx);
        this._overviewMoving = this.page === 'overview';
        this._overviewMotion = '';
        this._syncOverviewMotion();
        this.buds.move(this.page === 'buds');
        this.phone.move(this.page === 'phone');
        this.share.move(this.page === 'share');
        if (this.page === 'share')
            this.share.look();
    }

    // Nothing keeps moving on a page that is not shown.
    rest(page = this.page) {
        settle(this.pages[page]);
        this._overviewMoving = false;
        this._overviewMotion = '';
        this._syncOverviewMotion();
        this.buds.move(false);
        this.phone.move(false);
        this.share.move(false);
        this.smartThings?.collapse();
    }

    _syncOverviewMotion() {
        if (!this.cardBolt || !this.cardBuds)
            return;
        const on = Boolean(this._overviewMoving && this.host?.menu?.isOpen);
        const g = this._parsed?.g;
        const b = this._parsed?.b;
        const phoneCharge = on && Boolean(g?.charging && g.battery !== null);
        const leftCharge = on && Boolean(b?.mode === 'ears' && b.leftCharging);
        const rightCharge = on && Boolean(b?.mode === 'ears' && b.rightCharging);
        const caseCharge = on && Boolean(b?.connected && b.case !== null && b.caseCharging);
        const sig = `${phoneCharge},${leftCharge},${rightCharge},${caseCharge}`;
        if (sig === this._overviewMotion)
            return;
        this._overviewMotion = sig;
        pulse(this.cardBolt, phoneCharge);
        pulse(this.cardBuds[0].charge, leftCharge);
        pulse(this.cardBuds[1].charge, rightCharge);
        pulse(this.cardCaseBolt, caseCharge);
    }

    reset() {
        this.go('overview', false);
    }

    destroy() {
        onFocus(null);
        this.buds = this.find = this.phone = this.share = this.smartThings = this.pages = this.stack = this.scroll = null;
    }

    _external(action, value = null) {
        this.host.menu.close();
        this._launchedAt = GLib.get_monotonic_time();
        this._launched = action;
        this.send(action, value);
    }

    // Ring opens on the Samsung Find page, which asks first.
    _ringPhone() {
        this.go('find');
        this.find.askToRing();
    }

    // A launch can fail after the menu has closed. Show that failure once as a
    // notification; it also stays on the overview and Phone page until cleared.
    _reportLaunchError(error) {
        const fresh = error && error !== this._lastError;
        this._lastError = error;
        if (!fresh || this.host.menu.isOpen || !this._launchedAt ||
            GLib.get_monotonic_time() - this._launchedAt > ERROR_WINDOW_US)
            return;
        this._launchedAt = 0;
        Main.notify('Galaxy Control Center', error);
    }

    // ---- overview ------------------------------------------------------

    _buildOverview() {
        const page = box('buds-root galaxy-page galaxy-overview', true);
        const head = box('buds-heading');
        const titles = box('buds-title-block', true);
        titles.add_child(label('Galaxy', 'buds-title'));
        this.overviewCaption = label('S26 Ultra and Buds4 Pro', 'buds-caption');
        this.overviewCaption.opacity = 200;
        titles.add_child(this.overviewCaption);
        head.add_child(titles);
        page.add_child(head);
        this.overviewNotice = wrapped('', 'buds-error');
        page.add_child(this.overviewNotice);

        const cards = box('galaxy-cards');
        // Phone card
        const pc = box('galaxy-card-inner', true);
        pc.add_child(this._cardTitle('galaxy-phone', 'S26 Ultra').box);
        const pcMain = box('galaxy-card-main');
        this.cardBattery = label('', 'galaxy-big');
        pcMain.add_child(this.cardBattery);
        this.cardBolt = icon(this.dir, 'charging', 14);
        this.cardBolt.add_style_class_name('galaxy-bolt');
        pcMain.add_child(this.cardBolt);
        pc.add_child(pcMain);
        const pcFoot = box('galaxy-card-foot');
        this.cardNetwork = label('', 'galaxy-card-value');
        pcFoot.add_child(this.cardNetwork);
        this.cardSignal = new St.Icon({icon_size: 14, y_align: CENTER});
        pcFoot.add_child(this.cardSignal);
        this.cardPhoneStatus = label('', 'galaxy-card-status');
        pcFoot.add_child(this.cardPhoneStatus);
        pc.add_child(pcFoot);
        this.phoneCard = button('Galaxy S26 Ultra', pc, 'galaxy-card', () => this.go('phone'));
        this.phoneCard.x_expand = true;
        this.phoneCard.y_align = Clutter.ActorAlign.FILL;
        cards.add_child(this.phoneCard);
        // Buds card
        const bc = box('galaxy-card-inner', true);
        const budsTitle = this._cardTitle('buds', 'Buds4 Pro');
        this.budsCardName = budsTitle.name;
        bc.add_child(budsTitle.box);
        const bcMain = box('galaxy-card-main');
        this.cardBuds = [];
        for (const side of ['L', 'R']) {
            const sideLabel = label(side, side === 'R' ? 'galaxy-side galaxy-side-next' : 'galaxy-side');
            const value = label('', 'galaxy-mid');
            const charge = bolt(this.dir, 11);
            this.cardBuds.push({sideLabel, value, charge});
            bcMain.add_child(sideLabel);
            bcMain.add_child(value);
            bcMain.add_child(charge);
        }
        this.cardBudsSingleLabel = label('Buds', 'galaxy-side galaxy-single-key');
        this.cardBudsSingleValue = label('', 'galaxy-big');
        bcMain.add_child(this.cardBudsSingleLabel);
        bcMain.add_child(this.cardBudsSingleValue);
        this.cardBudsMain = bcMain;
        bc.add_child(bcMain);
        const bcFoot = box('galaxy-card-foot');
        this.cardCase = label('', 'galaxy-card-value');
        bcFoot.add_child(this.cardCase);
        this.cardCaseBolt = bolt(this.dir, 12);
        bcFoot.add_child(this.cardCaseBolt);
        this.cardBudsStatus = wrapped('', 'galaxy-card-status');
        bcFoot.add_child(this.cardBudsStatus);
        bc.add_child(bcFoot);
        this.budsCard = button(DEFAULT_BUDS_MODEL, bc, 'galaxy-card', () => this.go('buds'));
        this.budsCard.x_expand = true;
        this.budsCard.y_align = Clutter.ActorAlign.FILL;
        cards.add_child(this.budsCard);
        page.add_child(cards);

        // Adaptive noise control shortcut for the Buds (full controls are on the Buds page).
        this.overviewNoise = box('galaxy-segments');
        this.noiseButtons = [];
        this._noiseSig = '';
        this.noiseMarker = new Marked(this.overviewNoise, new St.Widget({style_class: 'galaxy-segment-mark',
            x_expand: true, y_expand: true}));
        page.add_child(this.noiseMarker);

        // Quick Share and clipboard
        const share = box('buds-card', true);
        this.shareDetail = detail('');
        this.quickShare = row(this.dir, share, 'Quick Share', 'quick-share', 'blue',
            icon(this.dir, 'go-next-symbolic', 16), () => this.go('share'), this.shareDetail);
        this.clipDetail = detail('');
        this.clip = switchRow(this.dir, share, 'Clipboard sync', 'clipboard', 'violet',
            () => this._toggleClipboard(), this.clipDetail);
        this.confirmBox = box('galaxy-confirm', true);
        this.confirmBox.add_child(wrapped('Turns on both directions. Text you copy on this laptop, ' +
            'including passwords and other sensitive text, is sent to your S26 Ultra automatically, ' +
            'and text sent from the phone replaces this laptop\'s clipboard.', 'galaxy-confirm-text'));
        const actions = box('galaxy-confirm-actions');
        this.confirmCancel = button('Cancel', label('Cancel'), 'buds-footer galaxy-confirm-button',
            () => {
                this._confirm(false);
                this.clip.grab_key_focus();
            });
        this.confirmCancel.x_expand = true;
        actions.add_child(this.confirmCancel);
        this.confirmOn = button('Turn on clipboard sync both ways', label('Turn on'),
            'buds-secondary galaxy-confirm-button', () => {
                this._confirm(false);
                this.send('phoneClipboard', true);
                this.clip.grab_key_focus();
            });
        this.confirmOn.x_expand = true;
        actions.add_child(this.confirmOn);
        this.confirmBox.add_child(actions);
        share.add_child(this.confirmBox);
        page.add_child(share);

        // Samsung Find and SmartThings entry points
        const ecosystem = box('buds-card', true);
        this.findDetail = detail('');
        this.findRow = row(this.dir, ecosystem, 'Samsung Find', 'find', 'green',
            icon(this.dir, 'go-next-symbolic', 16), () => this.go('find'), this.findDetail);
        this.smartDetail = detail('');
        this.smartRow = row(this.dir, ecosystem, 'SmartThings', 'smartthings', 'teal',
            icon(this.dir, 'go-next-symbolic', 16), () => this.go('smartThings'), this.smartDetail);
        page.add_child(ecosystem);

        const foot = box('buds-foot');
        this.phoneSettingsButton = button('Phone settings', label('Phone settings'), 'buds-footer',
            () => this.go('phoneSettings'));
        this.phoneSettingsButton.x_expand = true;
        foot.add_child(this.phoneSettingsButton);
        const sound = button('Sound settings', label('Sound settings'), 'buds-footer',
            () => this.launch('sound'));
        sound.x_expand = true;
        foot.add_child(sound);
        page.add_child(foot);
        return page;
    }

    _cardTitle(glyph, text) {
        const t = box('galaxy-card-title');
        t.add_child(icon(this.dir, glyph, 14));
        const name = label(text, 'galaxy-card-name');
        name.x_expand = true;
        t.add_child(name);
        t.add_child(icon(this.dir, 'go-next-symbolic', 12));
        return {box: t, name};
    }

    _makeNoiseSegment(meta) {
        const inner = box('galaxy-segment-inner');
        inner.x_align = CENTER;
        inner.add_child(icon(this.dir, meta.glyph, 14));
        inner.add_child(label(meta.shortLabel));
        const b = button(`Buds noise control, ${meta.label}`, inner, 'galaxy-segment', () => {
            if (this._budsControls?.noiseAvailable && !this.state.busy)
                this.send('noise', meta.index);
        });
        b.x_expand = true;
        b.accessible_role = Atk.Role.RADIO_BUTTON;
        b.noiseIndex = meta.index;
        return b;
    }

    _rescueFocus(container) {
        if (!this.host?.menu?.isOpen)
            return;
        let actor = typeof global !== 'undefined' ? (global.stage?.get_key_focus?.() ?? null) : null;
        while (actor) {
            if (actor === container) {
                this.budsCard?.grab_key_focus();
                return;
            }
            actor = actor.get_parent();
        }
    }

    _rebuildOverviewNoise(noiseOptions) {
        const sig = noiseOptions.map(o => `${o.index}:${o.label}`).join('|');
        if (sig === this._noiseSig)
            return;
        this._noiseSig = sig;
        this._rescueFocus(this.overviewNoise);
        this.noiseMarker.moveTo(null);
        this.overviewNoise.destroy_all_children();
        this.noiseButtons = [];
        for (const opt of orderedNoise(noiseOptions)) {
            const b = this._makeNoiseSegment(noiseModeMeta(opt));
            this.overviewNoise.add_child(b);
            this.noiseButtons.push(b);
        }
    }

    _toggleClipboard() {
        const g = this.galaxy;
        if (g.clipboardSend || g.clipboardReceive) {
            // Turning sync off never needs a second step.
            this._confirm(false);
            this.send('phoneClipboard', false);
        } else {
            this._confirm(!this.confirmBox.visible);
        }
    }

    _confirm(show) {
        reveal(this.confirmBox, show);
        if (show)
            this.confirmCancel.grab_key_focus();
    }

    // ---- rendering -----------------------------------------------------

    _flushPage(page) {
        if (!this._dirty?.has(page) || !this._parsed)
            return;
        const {g, sh, share, controls, b, state} = this._parsed;
        if (page === 'overview') {
            this._dirty.delete('overview');
            this._renderOverview(g, sh, share, controls, b, state);
        } else if (page === 'phone') {
            this._dirty.delete('phone');
            this.phone.renderPhone(g, state);
        } else if (page === 'phoneSettings') {
            this._dirty.delete('phoneSettings');
            this.phone.renderSettings(g, state);
        } else if (page === 'find') {
            this._dirty.delete('find');
            this.find.render(g, state);
        } else if (page === 'share') {
            this._dirty.delete('share');
            this.share.render(share, state);
        } else if (page === 'smartThings') {
            this._dirty.delete('smartThings');
            this.smartThings.render(sh, state);
        } else if (page === 'buds' || page === 'budsSettings') {
            this._dirty.delete('buds');
            this._dirty.delete('budsSettings');
            this.buds.render(state, controls, b);
        }
    }

    _flushAll() {
        for (const page of ['overview', 'phone', 'phoneSettings', 'find', 'share', 'smartThings', 'buds'])
            this._flushPage(page);
    }

    render(state) {
        this.state = state;
        const g = phoneState(state);
        const sh = smartState(state);
        const controls = budsControlsState(state);
        const b = budsBatteryState(state);
        this.galaxy = g;
        this.smartHome = sh;
        this._budsControls = controls;
        this._parsed = {g, sh, share: shareState(state), controls, b, state};
        // Close the menu once on transition into browser OAuth so Shell never holds
        // an input grab, without re-closing if the user reopens to cancel.
        const wasBrowserAuth = Boolean(this._browserAuthPending);
        const isBrowserAuth = sh.status === 'loading' && /browser/i.test(sh.message);
        this._browserAuthPending = isBrowserAuth;
        if (!wasBrowserAuth && isBrowserAuth && this.host.menu.isOpen)
            this.host.menu.close();
        // A SmartThings message is about the launch only when SmartThings was launched.
        const launchErr = state.error || (this._launchedAt && this._launched === 'smartRefresh' &&
            (sh.status === 'error' || (sh.status === 'signedOut' && sh.message)) ? sh.message : '');
        this._reportLaunchError(launchErr);
        // Keep stale-nonce tracking live even when SmartThings is closed or off-page.
        this.smartThings.trackPending(sh);
        this._renderPanel(g, controls.target, state);
        for (const page of Object.keys(this.pages))
            this._dirty.add(page);
        if (this.host.menu.isOpen)
            this._flushPage(this.page);
    }

    _renderOverview(g, sh, share, controls, b, state) {
        reveal(this.overviewNotice, Boolean(state.error));
        this.overviewNotice.text = state.error || '';
        const [statusText] = STATUS_TEXT[g.status];
        // Phone card
        showPercent(this.cardBattery, g.battery, '', g.live ? '—' : '');
        this.cardBattery.visible = g.live;
        const low = g.battery !== null && g.battery <= 15 && !g.charging;
        this.cardBattery.style_class = `galaxy-big${low ? ' buds-low' : ''}`;
        this.cardBolt.visible = g.charging && g.battery !== null;
        this.cardNetwork.visible = Boolean(g.network);
        this.cardNetwork.text = g.network;
        this.cardSignal.visible = g.signal !== null;
        if (g.signal !== null)
            this.cardSignal.gicon = fileIcon(this.dir, `signal-${g.signal}`);
        this.cardPhoneStatus.visible = !g.live || !g.network && g.signal === null;
        this.cardPhoneStatus.text = statusText;
        this.phoneCard.accessible_name = `Galaxy S26 Ultra, ${!g.live ? statusText
            : `battery ${g.battery ?? 'unknown'}${g.battery === null ? '' : ' percent'}${g.charging ? ', charging' : ''}` +
              `${g.network ? `, ${g.network}` : ''}${g.signal === null ? '' : `, signal ${g.signal} of 4`}`}. Open phone page`;
        // Buds card
        const model = controls.target.model;
        this.budsCardName.text = model.short;
        const connected = b.connected;
        const ears = b.mode === 'ears';
        const single = b.mode === 'single';
        this.cardBudsMain.visible = ears || single;
        for (const [i, [val, charging]] of [[b.left, b.leftCharging], [b.right, b.rightCharging]].entries()) {
            const cell = this.cardBuds[i];
            cell.sideLabel.visible = ears;
            cell.value.visible = ears;
            showPercent(cell.value, val);
            cell.charge.visible = ears && charging;
            cell.value.style_class = `galaxy-mid${val !== null && val <= 15 && !charging ? ' buds-low' : ''}`;
        }
        this.cardBudsSingleLabel.visible = single;
        this.cardBudsSingleValue.visible = single;
        if (single) {
            showPercent(this.cardBudsSingleValue, b.single);
            this.cardBudsSingleValue.style_class = `galaxy-big${b.single <= 15 ? ' buds-low' : ''}`;
        }
        this.cardCase.visible = connected && b.case !== null;
        this.cardCaseBolt.visible = this.cardCase.visible && b.caseCharging;
        if (this.cardCase.visible) {
            showPercent(this.cardCase, b.case, 'Case ');
            this.cardCase.style_class = `galaxy-card-value${b.case <= 15 && !b.caseCharging ? ' buds-low' : ''}`;
        }
        this.cardBudsStatus.visible = !connected || b.case === null || (!ears && !single);
        this.cardBudsStatus.text = controls.target.cardStatus;
        const budsAcc = budsBatteryAccessible(b);
        this.budsCard.accessible_name = `${model.full}, ${budsAcc || controls.target.overviewStatus}. Open Buds page`;
        this.overviewCaption.text = `S26 Ultra ${statusText.toLowerCase()} · ${model.short} ${controls.target.overviewStatus}`;
        // Noise shortcut
        this._rebuildOverviewNoise(controls.noiseAvailable ? controls.noiseOptions : []);
        this.overviewNoise.visible = controls.noiseAvailable;
        for (const b of this.noiseButtons) {
            selected(b, controls.noise === b.noiseIndex);
            usable(b, controls.noiseAvailable && !state.busy);
        }
        this.noiseMarker.moveTo(this.noiseButtons.find(b => b.noiseIndex === controls.noise) ?? null);
        // Quick Share
        this.shareDetail.text = share.ready ? 'Ready to receive files' : 'Send and receive files';
        this.quickShare.accessible_name = `Quick Share, ${this.shareDetail.text}. Open Quick Share page`;
        // Clipboard
        const on = Boolean(g.clipboardSend || g.clipboardReceive);
        const configurable = g.clipboardSend !== null || g.clipboardReceive !== null;
        this.clipDetail.text = clipboardSummary(g);
        setSwitch(this.clip, 'Clipboard sync', on);
        this.clip.accessible_name = `Clipboard sync, ${this.clipDetail.text}`;
        // Off is always one click away; turning on needs a configurable link.
        usable(this.clip, on || configurable && g.status !== 'unavailable');
        if (this.confirmBox.visible && (on || !configurable || g.status === 'unavailable')) {
            rescueFocus(this.confirmBox, this.phoneCard);
            reveal(this.confirmBox, false);
        }
        this._syncOverviewMotion();
        // Samsung Find & SmartThings overview rows
        this.findDetail.text = g.live && g.ring
            ? 'Ring your phone or find it online'
            : 'Open Samsung Find online';
        this.findRow.accessible_name = `Samsung Find, ${this.findDetail.text}. Open Find page`;
        this.smartDetail.text = smartStatusText(sh);
        this.smartRow.accessible_name = `SmartThings, ${this.smartDetail.text}. Open SmartThings page`;
    }
}
