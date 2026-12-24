// SPDX-License-Identifier: GPL-3.0-or-later
// Samsung Find page of the Galaxy Control Center: explicit ring confirmation
// for S26 Ultra when ready + ring-capable, official Samsung Find online launch
// (even offline), and phone directions for finding the earbuds.
import {reveal, ringer} from './motion.js';
import {DEFAULT_BUDS_MODEL, STATUS_TEXT, budsModel} from './state.js';
import {box, button, detail, icon, label, pageHeading, picture, row, usable, wrapped} from './widgets.js';

export class FindView {
    constructor(dir, send, external, go) {
        this.dir = dir;
        this.send = send;
        this.external = external;
        this.go = go;
        this.galaxy = null;

        this.root = box('buds-root galaxy-page', true);
        const heading = pageHeading(dir, 'Samsung Find', 'Back to overview', () => go('overview'));
        this.back = heading.back;
        this.caption = heading.caption;
        this.root.add_child(heading.head);

        this.notice = wrapped('', 'buds-error');
        this.root.add_child(this.notice);

        const ringCard = box('buds-card', true);
        this.ringDetail = detail('');
        this.ringButton = row(dir, ringCard, 'Ring S26 Ultra', 'ring', 'amber',
            icon(dir, 'go-next-symbolic', 16), () => this._toggleConfirm(), this.ringDetail);
        const thumb = picture('phone-thumb', 'galaxy-thumb');
        if (thumb.ownPicture)
            this.ringButton.badge.set({style_class: '', child: thumb});
        this.playRing = ringer(this.ringButton.badge);

        this.ringConfirmBox = box('galaxy-confirm', true);
        this.ringConfirmBox.add_child(wrapped(
            'Rings your Galaxy S26 Ultra at full volume until you stop it on the phone.',
            'galaxy-confirm-text'));
        const actions = box('galaxy-confirm-actions');
        this.ringCancel = button('Cancel ringing S26 Ultra', label('Cancel'),
            'buds-footer galaxy-confirm-button', () => {
                this._confirm(false);
                this.ringButton.grab_key_focus();
            });
        this.ringCancel.x_expand = true;
        actions.add_child(this.ringCancel);
        this.ringConfirm = button('Confirm ring S26 Ultra', label('Ring phone'),
            'buds-secondary galaxy-confirm-button', () => this._confirmRing());
        this.ringConfirm.x_expand = true;
        actions.add_child(this.ringConfirm);
        this.ringConfirmBox.add_child(actions);
        this.ringConfirmBox.visible = false;
        ringCard.add_child(this.ringConfirmBox);
        this.root.add_child(ringCard);

        const webCard = box('buds-card', true);
        this.webDetail = detail('Works even when the phone is offline');
        this.webButton = row(dir, webCard, 'Open Samsung Find online', 'find', 'green',
            icon(dir, 'go-next-symbolic', 16), () => this.external('findWeb'), this.webDetail);
        this.root.add_child(webCard);

        const budsInfo = box('buds-card galaxy-info-card', true);
        this.budsInfoTitle = label(DEFAULT_BUDS_MODEL, 'buds-row-name');
        budsInfo.add_child(this.budsInfoTitle);
        budsInfo.add_child(wrapped(
            'On your phone, open Samsung Find → Devices and select Galaxy Buds4 Pro. ' +
            'You can also use Galaxy Wearable → Find My Earbuds if available.',
            'galaxy-info-text'));
        this.root.add_child(budsInfo);
    }

    _toggleConfirm() {
        if (!(this.galaxy?.live && this.galaxy?.ring)) {
            this._confirm(false);
            return;
        }
        this._confirm(!this.ringConfirmBox.visible);
    }

    // The phone page's Ring button lands here: the question is already open.
    askToRing() {
        this._confirm(Boolean(this.galaxy?.live && this.galaxy?.ring));
    }

    _confirm(show) {
        const wasOpen = this.ringConfirmBox.visible;
        const hadFocus = this.ringCancel.has_key_focus() || this.ringConfirm.has_key_focus();
        reveal(this.ringConfirmBox, show);
        if (show)
            this.ringCancel.grab_key_focus();
        else if (wasOpen && hadFocus && this.root.visible)
            this.back.grab_key_focus();
    }

    _confirmRing() {
        if (!this.root.visible || !(this.galaxy?.live && this.galaxy?.ring)) {
            this._confirm(false);
            return;
        }
        this._confirm(false);
        this.ringButton.grab_key_focus();
        this.send('phoneRing', null);
        this.playRing();
    }

    collapse() {
        this._confirm(false);
        this.playRing?.stop?.();
    }

    render(g, state) {
        this.galaxy = g;
        this.budsInfoTitle.text = budsModel(state).full;
        const [statusText, hint] = STATUS_TEXT[g.status];
        this.caption.text = `S26 Ultra · ${statusText}`;
        reveal(this.notice, Boolean(state.error));
        this.notice.text = state.error || '';

        const canRing = Boolean(g.live && g.ring);
        if (!canRing)
            this._confirm(false);

        usable(this.ringButton, canRing);
        this.ringDetail.text = canRing
            ? 'Rings loudly, even on silent'
            : !g.live
                ? (hint || 'Connect your S26 Ultra on Wi-Fi to ring it')
                : 'Ring is unavailable on this phone right now';
        this.ringButton.accessible_name = `Ring S26 Ultra, ${canRing ? 'available' : 'unavailable'}`;
        usable(this.webButton, true);
    }
}
