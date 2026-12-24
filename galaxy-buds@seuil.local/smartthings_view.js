// SPDX-License-Identifier: GPL-3.0-or-later
// SmartThings page of the Galaxy Control Center, following the smartthings.py
// state/action contract: explicit Connect/Refresh only, paged devices & scenes,
// safe on/off/run selection with separate nonce confirmation (default Cancel).
import Clutter from 'gi://Clutter';
import Pango from 'gi://Pango';
import St from 'gi://St';

import {pop, reveal, slide} from './motion.js';
import {paginate, smartActionVerb, smartStatusText} from './state.js';
import {CENTER, box, button, icon, label, pageHeading, selected, usable, wrapped} from './widgets.js';

const PAGE_SIZE = 5;

function wrappedCell(text, style) {
    const l = wrapped(text, style);
    l.clutter_text.line_wrap_mode = Pango.WrapMode.WORD_CHAR;
    l.x_expand = true;
    l.x_align = Clutter.ActorAlign.FILL;
    return l;
}

export class SmartThingsView {
    constructor(dir, send, external, go, isOpen) {
        this.dir = dir;
        this.send = send;
        this.external = external;
        this.go = go;
        this.isOpen = isOpen;
        this.smartHome = {status: 'checking', devices: [], scenes: [], pending: null, message: '', pinned: []};
        this._devicePage = 0;
        this._scenePage = 0;
        this._query = '';
        this._listSig = '';
        this._lastPendingNonce = null;
        this._spentNonce = null;
        this._staleNonce = null;
        this._expectingPrepare = false;
        this._signOutOpen = false;
        this._lastPins = null;
        this._rowActions = [];

        this.root = box('buds-root galaxy-page', true);
        const heading = pageHeading(dir, 'SmartThings', 'Back to overview', () => go('overview'));
        this.back = heading.back;
        this.caption = heading.caption;
        this.actionLabel = label('Refresh');
        this.actionBtn = button('Refresh SmartThings', this.actionLabel, 'buds-connect',
            () => this._onPrimaryAction());
        heading.head.add_child(this.actionBtn);
        this.root.add_child(heading.head);

        this.notice = wrapped('', 'buds-error');
        this.root.add_child(this.notice);

        // Separate confirmation card for pending nonce actions (default focus: Cancel).
        this.confirmBox = box('buds-card galaxy-smart-confirm', true);
        this.confirmTitle = wrapped('', 'buds-row-name');
        this.confirmBox.add_child(this.confirmTitle);
        this.confirmText = wrapped('', 'galaxy-confirm-text');
        this.confirmBox.add_child(this.confirmText);
        const actions = box('galaxy-confirm-actions');
        this.confirmCancel = button('Cancel SmartThings action', label('Cancel'),
            'buds-footer galaxy-confirm-button', () => this._onCancelPending());
        this.confirmCancel.x_expand = true;
        actions.add_child(this.confirmCancel);
        this.confirmActionLabel = label('Confirm');
        this.confirmAction = button('Confirm SmartThings action', this.confirmActionLabel,
            'buds-secondary galaxy-confirm-button', () => this._onConfirmPending());
        this.confirmAction.x_expand = true;
        actions.add_child(this.confirmAction);
        this.confirmBox.add_child(actions);
        this.confirmBox.visible = false;
        this.root.add_child(this.confirmBox);

        // Status / guidance card for missing, signedOut, idle, loading and error states.
        this.statusCard = box('buds-card galaxy-info-card', true);
        this.statusTitle = label('', 'buds-row-name');
        this.statusCard.add_child(this.statusTitle);
        this.statusBody = wrapped('', 'galaxy-info-text');
        this.statusCard.add_child(this.statusBody);
        this.statusCancel = button('Cancel SmartThings listing', label('Cancel'),
            'buds-footer galaxy-confirm-button', () => this.send('smartCancel', null));
        this.statusCard.add_child(this.statusCancel);
        this.root.add_child(this.statusCard);

        // Filter bar (shown only when ready with items or an active query)
        this.filterBar = box('galaxy-smart-filter');
        this.searchEntry = new St.Entry({
            style_class: 'galaxy-smart-search',
            hint_text: 'Filter devices and scenes…',
            can_focus: true,
            x_expand: true,
        });
        this.searchEntry.accessible_name = 'Filter SmartThings devices and scenes';
        this.searchEntry.clutter_text.connect('text-changed', () => this._onSearchChanged());
        this.searchEntry.clutter_text.connect('key-press-event', (_actor, event) => {
            if (event.get_key_symbol() === Clutter.KEY_Escape && this._query) {
                this._clearSearch();
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });
        this.filterBar.add_child(this.searchEntry);
        this.searchClear = button('Clear SmartThings filter', label('Clear'), 'buds-preset galaxy-page-btn',
            () => this._clearSearch());
        this.searchClear.visible = false;
        this.filterBar.add_child(this.searchClear);
        this.filterBar.visible = false;
        this.root.add_child(this.filterBar);

        // Devices section
        this.devicesSection = box('galaxy-smart-section', true);
        const dHead = box('galaxy-smart-header');
        const dTitle = label('Devices', 'buds-section galaxy-smart-title');
        dTitle.x_expand = true;
        dHead.add_child(dTitle);
        this.devicesPageLabel = label('', 'buds-caption');
        dHead.add_child(this.devicesPageLabel);
        this.devicesPrev = button('Previous devices page', label('Prev'), 'buds-preset galaxy-page-btn',
            () => this._stepDevicePage(-1));
        this.devicesNext = button('Next devices page', label('Next'), 'buds-preset galaxy-page-btn',
            () => this._stepDevicePage(1));
        dHead.add_child(this.devicesPrev);
        dHead.add_child(this.devicesNext);
        this.devicesSection.add_child(dHead);
        this.devicesCard = box('buds-card galaxy-smart-list', true);
        this.devicesSection.add_child(this.devicesCard);
        this.root.add_child(this.devicesSection);

        // Scenes section
        this.scenesSection = box('galaxy-smart-section', true);
        const sHead = box('galaxy-smart-header');
        const sTitle = label('Scenes', 'buds-section galaxy-smart-title');
        sTitle.x_expand = true;
        sHead.add_child(sTitle);
        this.scenesPageLabel = label('', 'buds-caption');
        sHead.add_child(this.scenesPageLabel);
        this.scenesPrev = button('Previous scenes page', label('Prev'), 'buds-preset galaxy-page-btn',
            () => this._stepScenePage(-1));
        this.scenesNext = button('Next scenes page', label('Next'), 'buds-preset galaxy-page-btn',
            () => this._stepScenePage(1));
        sHead.add_child(this.scenesPrev);
        sHead.add_child(this.scenesNext);
        this.scenesSection.add_child(sHead);
        this.scenesCard = box('galaxy-scenes', true);
        this.scenesSection.add_child(this.scenesCard);
        this.root.add_child(this.scenesSection);

        // Sign-out control with Cancel-default confirmation
        this.signOutSection = box('galaxy-signout-section', true);
        const soContent = box('galaxy-segment-inner');
        soContent.x_align = CENTER;
        soContent.add_child(icon(this.dir, 'sign-out', 14));
        soContent.add_child(label('Sign out'));
        this.signOutBtn = button('Sign out of SmartThings', soContent,
            'buds-footer galaxy-confirm-button', () => this._showSignOutConfirm(true));
        this.signOutBtn.x_expand = true;
        this.signOutSection.add_child(this.signOutBtn);
        this.signOutConfirm = box('buds-card galaxy-smart-confirm', true);
        this.signOutConfirm.add_child(wrapped('Sign out of SmartThings?', 'buds-row-name'));
        this.signOutConfirm.add_child(wrapped(
            'Removes the saved CLI credentials from this laptop. Pinned names stay saved. ' +
            'You can sign in again anytime.',
            'galaxy-confirm-text'));
        const soActions = box('galaxy-confirm-actions');
        this.signOutCancel = button('Cancel SmartThings sign-out', label('Cancel'),
            'buds-footer galaxy-confirm-button', () => {
                this._showSignOutConfirm(false);
                if (this.root.visible && this.isOpen())
                    this.signOutBtn.grab_key_focus();
            });
        this.signOutCancel.x_expand = true;
        soActions.add_child(this.signOutCancel);
        this.signOutConfirmBtn = button('Confirm SmartThings sign-out', label('Sign out'),
            'buds-secondary galaxy-confirm-button', () => {
                this._showSignOutConfirm(false);
                if (this.root.visible && this.isOpen())
                    this.back.grab_key_focus();
                this.send('smartSignOut', null);
            });
        this.signOutConfirmBtn.x_expand = true;
        soActions.add_child(this.signOutConfirmBtn);
        this.signOutConfirm.add_child(soActions);
        this.signOutConfirm.visible = false;
        this.signOutSection.add_child(this.signOutConfirm);
        this.signOutSection.visible = false;
        this.root.add_child(this.signOutSection);
    }

    hasPending() {
        return Boolean(this.smartHome?.status === 'ready' && this.smartHome?.pending &&
            this.smartHome.pending.nonce !== this._spentNonce &&
            this.smartHome.pending.nonce !== this._staleNonce);
    }

    isAwaitingPrepare() {
        return this._expectingPrepare;
    }

    collapse() {
        for (const actor of [this.devicesCard, this.scenesCard, this.searchClear, this.signOutConfirm]) {
            if (!actor)
                continue;
            actor.remove_transition?.('opacity');
            actor.remove_transition?.('translation-x');
            actor.remove_transition?.('translation-y');
            actor.set?.({opacity: 255, translation_x: 0, translation_y: 0});
        }
    }

    markDismissed() {
        this._expectingPrepare = false;
        if (this.smartHome?.pending?.nonce)
            this._staleNonce = this.smartHome.pending.nonce;
        reveal(this.confirmBox, false);
        this._showSignOutConfirm(false);
    }

    _showSignOutConfirm(show) {
        this._signOutOpen = Boolean(show);
        if (this.signOutConfirm)
            reveal(this.signOutConfirm, this._signOutOpen);
        if (this.signOutBtn)
            this.signOutBtn.visible = !this._signOutOpen;
        if (this._signOutOpen && this.root.visible && this.isOpen())
            this.signOutCancel.grab_key_focus();
    }

    _onSearchChanged() {
        const next = (this.searchEntry.get_text() || '').trim().toLowerCase();
        if (next === this._query)
            return;
        this._query = next;
        this._devicePage = 0;
        this._scenePage = 0;
        reveal(this.searchClear, Boolean(next));
        this._rebuildLists(this.smartHome, true);
        this._updateRowSensitivity(this.smartHome);
    }

    _clearSearch() {
        this.searchEntry.set_text('');
        if (this._query) {
            this._query = '';
            this._devicePage = 0;
            this._scenePage = 0;
            reveal(this.searchClear, false);
            this._rebuildLists(this.smartHome, true);
            this._updateRowSensitivity(this.smartHome);
        }
        if (this.root.visible && this.isOpen())
            this.searchEntry.grab_key_focus();
    }

    _filterAndSort(items, pinnedSet) {
        const query = this._query;
        const filtered = query
            ? items.filter(item => item.label.toLowerCase().includes(query))
            : items;
        if (!pinnedSet.size)
            return filtered;
        const pinned = [];
        const rest = [];
        for (const item of filtered) {
            if (pinnedSet.has(item.label))
                pinned.push(item);
            else
                rest.push(item);
        }
        return pinned.concat(rest);
    }

    _makePinButton(itemLabel, isPinned, flipped = false) {
        const pinBtn = button(`${isPinned ? 'Unpin' : 'Pin'} ${itemLabel}`,
            icon(this.dir, isPinned ? 'pinned' : 'pin', 13),
            'buds-preset galaxy-smart-pin',
            () => this.send('smartPin', {label: itemLabel, pinned: !isPinned}));
        pinBtn.x_expand = false;
        pinBtn.y_align = CENTER;
        selected(pinBtn, isPinned);
        if (flipped && this.root.visible && this.isOpen())
            pop(pinBtn);
        return pinBtn;
    }

    hasStalePending() {
        return Boolean(this.smartHome?.pending?.nonce &&
            this.smartHome.pending.nonce === this._staleNonce);
    }

    _isCommandLoading(sh) {
        return sh.status === 'loading' && /^(Turning |Running )/.test(sh.message);
    }

    _needsConnect(sh) {
        return sh.status === 'signedOut' || (sh.status === 'error' && /Click Connect/i.test(sh.message));
    }

    _onPrimaryAction() {
        const sh = this.smartHome;
        if (this._needsConnect(sh)) {
            // Close the menu before browser OAuth opens so Shell never holds an input grab.
            this.external('smartRefresh');
            return;
        }
        if (sh.status === 'loading') {
            if (!this._isCommandLoading(sh))
                this.send('smartCancel', null);
            return;
        }
        if (sh.status === 'idle' || sh.status === 'ready' || sh.status === 'error')
            this.send('smartRefresh', null);
    }

    _onCancelPending() {
        if (this.root.visible && this.isOpen())
            this.back.grab_key_focus();
        this.send('smartCancel', null);
    }

    _onConfirmPending() {
        const sh = this.smartHome;
        if (!this.hasPending())
            return;
        const nonce = sh.pending.nonce;
        this._spentNonce = nonce;
        reveal(this.confirmBox, false);
        if (this.root.visible && this.isOpen())
            this.back.grab_key_focus();
        this.send('smartConfirm', nonce);
    }

    _stepDevicePage(delta) {
        this._devicePage = Math.max(0, this._devicePage + delta);
        this._rebuildLists(this.smartHome, true);
        this._updateRowSensitivity(this.smartHome);
        slide(this.devicesCard, delta > 0 ? 14 : -14);
        if (delta > 0 && !this.devicesNext.can_focus && this.devicesPrev.can_focus)
            this.devicesPrev.grab_key_focus();
        else if (delta < 0 && !this.devicesPrev.can_focus && this.devicesNext.can_focus)
            this.devicesNext.grab_key_focus();
    }

    _stepScenePage(delta) {
        this._scenePage = Math.max(0, this._scenePage + delta);
        this._rebuildLists(this.smartHome, true);
        this._updateRowSensitivity(this.smartHome);
        slide(this.scenesCard, delta > 0 ? 14 : -14);
        if (delta > 0 && !this.scenesNext.can_focus && this.scenesPrev.can_focus)
            this.scenesPrev.grab_key_focus();
        else if (delta < 0 && !this.scenesPrev.can_focus && this.scenesNext.can_focus)
            this.scenesNext.grab_key_focus();
    }

    _rescueFocus(container) {
        if (!this.root.visible || !this.isOpen())
            return;
        let actor = typeof global !== 'undefined' ? (global.stage?.get_key_focus?.() ?? null) : null;
        while (actor) {
            if (actor === container) {
                this.back.grab_key_focus();
                return;
            }
            actor = actor.get_parent();
        }
    }

    _prepare(key, action) {
        this._expectingPrepare = true;
        this.send('smartPrepare', {key, action});
    }

    _addDeviceRow(dev, pinnedSet, changedPins) {
        const r = box('galaxy-smart-row');
        r.add_child(this._makePinButton(dev.label, pinnedSet.has(dev.label), changedPins.has(dev.label)));
        r.add_child(wrappedCell(dev.label, 'galaxy-smart-label'));
        if (dev.switchable) {
            const btns = box('galaxy-smart-actions');
            btns.x_expand = false;
            btns.y_align = CENTER;
            const onBtn = button(`Turn on ${dev.label}`, label('On'), 'buds-preset galaxy-smart-btn',
                () => this._prepare(dev.key, 'on'));
            const offBtn = button(`Turn off ${dev.label}`, label('Off'), 'buds-preset galaxy-smart-btn',
                () => this._prepare(dev.key, 'off'));
            btns.add_child(onBtn);
            btns.add_child(offBtn);
            this._rowActions.push(onBtn, offBtn);
            r.add_child(btns);
        } else {
            const tag = label('View only', 'galaxy-smart-readonly');
            tag.x_expand = false;
            r.add_child(tag);
        }
        this.devicesCard.add_child(r);
    }

    // Two tiles to a line. Returns the line so the second tile can join it.
    _addScene(scene, line, pinnedSet, changedPins) {
        if (!line) {
            line = box('galaxy-scene-line');
            this.scenesCard.add_child(line);
        }
        const wrap = box('galaxy-scene-wrap');
        wrap.x_expand = true;
        const tile = box('galaxy-scene-inner');
        tile.add_child(wrappedCell(scene.label, 'galaxy-smart-label'));
        const play = box('galaxy-scene-disc');
        play.x_expand = false;
        play.y_align = CENTER;
        play.add_child(icon(this.dir, 'media-playback-start-symbolic', 14));
        tile.add_child(play);
        const runBtn = button(`Run ${scene.label}`, tile, 'galaxy-scene', () => this._prepare(scene.key, 'run'));
        runBtn.x_expand = true;
        this._rowActions.push(runBtn);
        wrap.add_child(this._makePinButton(scene.label, pinnedSet.has(scene.label), changedPins.has(scene.label)));
        wrap.add_child(runBtn);
        line.add_child(wrap);
        return line;
    }

    _rebuildLists(sh, force = false) {
        const pins = Array.isArray(sh.pinned) ? sh.pinned : [];
        const pinnedSet = new Set(pins);
        const devices = this._filterAndSort(sh.devices, pinnedSet);
        const scenes = this._filterAndSort(sh.scenes, pinnedSet);
        const dPage = paginate(devices, this._devicePage, PAGE_SIZE);
        const sPage = paginate(scenes, this._scenePage, PAGE_SIZE);
        this._devicePage = dPage.page;
        this._scenePage = sPage.page;

        const sig = sh.status !== 'ready' ? `status:${sh.status}` : JSON.stringify({
            q: this._query,
            p: pins,
            dp: dPage.page,
            dt: dPage.total,
            sp: sPage.page,
            st: sPage.total,
            d: dPage.items,
            s: sPage.items,
        });
        if (!force && sig === this._listSig)
            return;
        const changedPins = new Set();
        if (sh.status === 'ready' && this._lastPins !== null) {
            for (const label of pinnedSet) {
                if (!this._lastPins.has(label))
                    changedPins.add(label);
            }
            for (const label of this._lastPins) {
                if (!pinnedSet.has(label))
                    changedPins.add(label);
            }
        }
        this._lastPins = sh.status === 'ready' ? pinnedSet : null;
        this._listSig = sig;
        this._rowActions = [];

        this._rescueFocus(this.devicesCard);
        this._rescueFocus(this.scenesCard);
        this.devicesCard.destroy_all_children();
        this.scenesCard.destroy_all_children();

        if (sh.status !== 'ready')
            return;

        this.devicesPrev.visible = dPage.totalPages > 1;
        this.devicesNext.visible = dPage.totalPages > 1;
        usable(this.devicesPrev, dPage.page > 0);
        usable(this.devicesNext, dPage.page + 1 < dPage.totalPages);
        this.devicesPageLabel.text = dPage.totalPages > 1
            ? `${dPage.page + 1}/${dPage.totalPages}`
            : `${dPage.total}`;

        if (!dPage.items.length)
            this.devicesCard.add_child(label(this._query ? 'No matching devices.' : 'No devices found.',
                'galaxy-info-text galaxy-smart-empty'));
        else
            for (const dev of dPage.items)
                this._addDeviceRow(dev, pinnedSet, changedPins);

        this.scenesPrev.visible = sPage.totalPages > 1;
        this.scenesNext.visible = sPage.totalPages > 1;
        usable(this.scenesPrev, sPage.page > 0);
        usable(this.scenesNext, sPage.page + 1 < sPage.totalPages);
        this.scenesPageLabel.text = sPage.totalPages > 1
            ? `${sPage.page + 1}/${sPage.totalPages}`
            : `${sPage.total}`;

        if (!sPage.items.length)
            this.scenesCard.add_child(label(this._query ? 'No matching scenes.' : 'No scenes found.',
                'galaxy-info-text galaxy-smart-empty'));
        else
            sPage.items.reduce((line, scene, i) => this._addScene(scene, i % 2 ? line : null, pinnedSet, changedPins), null);
    }

    _updateRowSensitivity(sh) {
        const interactive = sh.status === 'ready' && !this.hasPending();
        for (const btn of this._rowActions)
            usable(btn, interactive);
    }

    trackPending(sh) {
        this.smartHome = sh;
        if (!sh.pending) {
            this._spentNonce = null;
            this._staleNonce = null;
        } else {
            this._expectingPrepare = false;
            if (!(this.root.visible && this.isOpen()) && sh.pending.nonce !== this._spentNonce)
                this._staleNonce = sh.pending.nonce;
        }
    }

    render(sh, state) {
        this.trackPending(sh);
        this.caption.text = smartStatusText(sh);

        const banner = sh.message || state.error || '';
        reveal(this.notice, Boolean(banner));
        this.notice.text = banner;
        const isInfo = sh.status === 'loading' || (sh.status === 'ready' && (
            sh.message === 'Done.' || sh.message === 'Request sent.' ||
            sh.message === 'Canceled.' || sh.message.startsWith('Showing the first')));
        this.notice.style_class = isInfo ? 'galaxy-info-banner' : 'buds-error';

        // Header button: Connect (signedOut / re-auth), Refresh (idle/ready/error); hidden while loading
        // so the loading card holds the single Cancel button.
        const cmdLoading = this._isCommandLoading(sh);
        this.actionBtn.visible = sh.status !== 'missing' && sh.status !== 'checking' && sh.status !== 'loading';
        if (this._needsConnect(sh)) {
            this.actionLabel.text = 'Connect';
            this.actionBtn.accessible_name = 'Connect SmartThings account';
            this.actionBtn.style_class = 'buds-connect';
            usable(this.actionBtn, true);
        } else if (sh.status !== 'loading') {
            this.actionLabel.text = 'Refresh';
            this.actionBtn.accessible_name = 'Refresh SmartThings devices and scenes';
            this.actionBtn.style_class = 'buds-connect';
            usable(this.actionBtn, sh.status === 'idle' || sh.status === 'ready' || sh.status === 'error');
        }

        // Pending confirmation state. Any pending nonce that arrives while the
        // SmartThings page is not open/visible is marked stale and cannot be confirmed.
        const activePending = sh.status === 'ready' && sh.pending &&
            sh.pending.nonce !== this._spentNonce &&
            sh.pending.nonce !== this._staleNonce ? sh.pending : null;
        const prevNonce = this._lastPendingNonce;
        const nextNonce = activePending ? activePending.nonce : null;
        this._lastPendingNonce = nextNonce;
        if (prevNonce && !nextNonce)
            this._rescueFocus(this.confirmBox);

        reveal(this.confirmBox, Boolean(activePending));
        if (activePending) {
            const verb = smartActionVerb(activePending.action);
            this.confirmTitle.text = `${verb} “${activePending.label}”?`;
            this.confirmText.text = `Action: ${activePending.action}. Confirm to run this in SmartThings.`;
            this.confirmActionLabel.text = verb;
            this.confirmAction.accessible_name = `Confirm ${verb} ${activePending.label}`;
            if (nextNonce !== prevNonce && this.root.visible && this.isOpen())
                this.confirmCancel.grab_key_focus();
        }

        // Non-ready guidance card
        const showGuide = sh.status !== 'ready';
        reveal(this.statusCard, showGuide);
        this.statusCancel.visible = sh.status === 'loading' && !cmdLoading;
        if (sh.status === 'checking') {
            this.statusTitle.text = 'Checking SmartThings…';
            this.statusBody.text = 'Waiting for local controller status.';
        } else if (sh.status === 'missing') {
            this.statusTitle.text = 'SmartThings CLI not installed';
            this.statusBody.text = 'Install the official SmartThings CLI with install_smartthings.py (see SMARTTHINGS.md).';
        } else if (sh.status === 'signedOut') {
            this.statusTitle.text = 'Connect SmartThings';
            this.statusBody.text = 'Browser sign-in grants permission to read and control devices and scenes. ' +
                'Connect only lists them here; every switch or scene still asks before running.';
        } else if (sh.status === 'idle') {
            this.statusTitle.text = 'Ready to refresh';
            this.statusBody.text = 'Click Refresh to load your devices and scenes. Nothing is fetched on startup or menu open.';
        } else if (sh.status === 'loading') {
            this.statusTitle.text = /browser/i.test(sh.message) ? 'Finish sign-in in your browser' : 'Contacting SmartThings…';
            this.statusBody.text = cmdLoading
                ? 'Sending your confirmed command to SmartThings.'
                : 'Loading your devices and scenes through the SmartThings CLI.';
        } else if (sh.status === 'error') {
            this.statusTitle.text = 'Could not load SmartThings';
            this.statusBody.text = 'Check your network connection or sign-in, then click Refresh to try again.';
        }

        const ready = sh.status === 'ready';
        if ((sh.status === 'signedOut' || sh.status === 'missing') && this._query) {
            this._query = '';
            this._devicePage = 0;
            this._scenePage = 0;
            this.searchEntry.set_text('');
        }
        const showFilter = ready && (sh.devices.length + sh.scenes.length > 0 || Boolean(this._query));
        if (!showFilter && this.filterBar.visible)
            this._rescueFocus(this.filterBar);
        reveal(this.filterBar, showFilter);
        reveal(this.searchClear, showFilter && Boolean(this._query));
        reveal(this.devicesSection, ready);
        reveal(this.scenesSection, ready);
        const canSignOut = ready || sh.status === 'idle' || (sh.status === 'error' && !this._needsConnect(sh));
        if (!canSignOut && this._signOutOpen) {
            this._rescueFocus(this.signOutConfirm);
            this._showSignOutConfirm(false);
        }
        reveal(this.signOutSection, canSignOut);
        this._rebuildLists(sh);
        this._updateRowSensitivity(sh);
    }
}
