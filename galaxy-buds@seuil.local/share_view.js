// SPDX-License-Identifier: GPL-3.0-or-later
// The Quick Share page: sends files straight to the paired phone, or to any nearby device
// through Packet, and switches receiving on and off. Nothing is sent without a click, and a
// file that was not picked by hand shows its name first.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {Marked, pop, pulse, reveal} from './motion.js';
import {askToSend, copiedKind, fileList, fileName} from './state.js';
import {CENTER, box, button, detail, icon, label, pageHeading, rescueFocus, row, selected, setSwitch, switchRow, usable,
    wrapped} from './widgets.js';

const SENT_MS = 2500, MAX_COPIED = 12;  // as many as the question can name
const CLIPBOARD = St.ClipboardType.CLIPBOARD;

export class ShareView {
    constructor(dir, send, external, go) {
        Object.assign(this, {dir, send, external, go});
        this.share = null;
        this.target = '';
        this._copied = '';
        this._sent = '';
        this._waiting = '';
        this._timer = 0;
        this.root = box('buds-root galaxy-page', true);
        const heading = pageHeading(dir, 'Quick Share', 'Back', () => this.go(this.from));
        this.from = 'overview';
        this.back = heading.back;
        this.caption = heading.caption;
        this.root.add_child(heading.head);
        this.notice = wrapped('', 'buds-error');
        this.root.add_child(this.notice);
        this._buildInstall();
        this._buildSend();
        this._buildReceive();
        this.root.connect('destroy', () => this._clearTimer());
    }

    _buildInstall() {
        this.install = box('buds-card galaxy-info-card', true);
        this.install.add_child(wrapped('Quick Share on this laptop needs Packet, a free app. ' +
            'With it you can also receive files, and send to other phones and tablets.', 'galaxy-info-text'));
        const get = button('Get Packet', label('Get Packet'), 'buds-secondary galaxy-confirm-button',
            () => this.external('shareInstall'));
        get.x_align = Clutter.ActorAlign.START;
        this.install.add_child(get);
        this.root.add_child(this.install);
    }

    _buildSend() {
        this.sendTitle = label('Send to', 'buds-section');
        this.root.add_child(this.sendTitle);
        const targets = box('galaxy-segments');
        this.targets = [['phone', 'S26 Ultra', 'galaxy-phone'], ['nearby', 'Nearby device', 'quick-share']]
            .map(([id, name, glyph]) => {
                const inner = box('galaxy-segment-inner');
                inner.x_align = CENTER;
                inner.add_child(icon(this.dir, glyph, 14));
                inner.add_child(label(name));
                const b = button(`Send to ${name}`, inner, 'galaxy-segment', () => this._choose(id));
                b.x_expand = true;
                b.accessible_role = Atk.Role.RADIO_BUTTON;
                b.target = id;
                targets.add_child(b);
                return b;
            });
        this.marker = new Marked(targets, new St.Widget({style_class: 'galaxy-segment-mark',
            x_expand: true, y_expand: true}));
        this.root.add_child(this.marker);

        this.card = box('buds-card', true);
        this.rows = {};
        const add = (id, name, glyph, color, text, action) => {
            const note = detail(text);
            const r = row(this.dir, this.card, name, glyph, color, icon(this.dir, 'go-next-symbolic', 16),
                action, note);
            this.rows[id] = Object.assign(r, {note, name, text});
        };
        add('choose', 'Choose files', 'files', 'blue', '', () => this._act('choose', 'shareChoose', {}));
        add('screenshot', 'Latest screenshot', 'gallery', 'violet', '', () => this._latest('screenshot'));
        add('download', 'Latest download', 'folder-download-symbolic', 'mint', '', () => this._latest('download'));
        add('copied', 'What you copied', 'clipboard', 'amber', '', () => this._sendCopied());
        this._buildConfirm();
        this.root.add_child(this.card);
    }

    // Any program or web page can put file addresses on the clipboard, so copied files are named
    // first and only the list that was shown is sent.
    _buildConfirm() {
        this.confirmBox = box('galaxy-confirm', true);
        this.confirmText = wrapped('', 'galaxy-confirm-text');
        this.confirmBox.add_child(this.confirmText);
        const actions = box('galaxy-confirm-actions');
        this.confirmCancel = button('Cancel', label('Cancel'), 'buds-footer galaxy-confirm-button', () => {
            this._ask(null);
            this.rows.copied.grab_key_focus();
        });
        this.confirmSend = button('Send the copied files', label('Send'),
            'buds-secondary galaxy-confirm-button', () => {
                const uris = this._asked;
                this._ask(null);
                this.rows.copied.grab_key_focus();
                this._act('copied', 'sharePaths', {uris});
            });
        for (const b of [this.confirmCancel, this.confirmSend]) {
            b.x_expand = true;
            actions.add_child(b);
        }
        this.confirmBox.add_child(actions);
        this.confirmBox.visible = false;
        this.card.add_child(this.confirmBox);
    }

    // `uris` as they came from the clipboard. Each becomes a path once, and both the question and
    // the request are made from that path, so what is shown and what is sent cannot differ.
    _askAbout(uris) {
        const paths = uris.map(uri => Gio.File.new_for_uri(uri).get_path());
        if (paths.length > MAX_COPIED || paths.some(path => !path)) {
            this.rows.copied.note.text = paths.length > MAX_COPIED
                ? `Up to ${MAX_COPIED} at a time. Use Choose files` : 'Only files on this laptop';
            return;
        }
        this._ask(paths);
    }

    _ask(paths) {
        this._asked = paths?.map(path => Gio.File.new_for_path(path).get_uri()) ?? null;
        if (paths)
            this.confirmText.text = askToSend(paths, GLib.get_home_dir());
        reveal(this.confirmBox, Boolean(paths));
        if (paths)
            this.confirmCancel.grab_key_focus();
    }

    _buildReceive() {
        this.receiveTitle = label('Receive', 'buds-section');
        this.root.add_child(this.receiveTitle);
        this.receiveCard = box('buds-card', true);
        this.receiveNote = detail('');
        this.receive = switchRow(this.dir, this.receiveCard, 'Receive files', 'quick-share', 'green',
            () => this.send('shareReceive', !this.share.receive), this.receiveNote);
        row(this.dir, this.receiveCard, 'Received files', 'files', 'teal', icon(this.dir, 'go-next-symbolic', 16),
            () => this.external('shareFolder'), detail('In your Downloads folder'));
        this.root.add_child(this.receiveCard);
        this.app = button('Open Packet', label('Open Packet'), 'buds-footer', () => this.external('quickShare'));
        this.app.x_expand = true;
        const foot = box('buds-foot');
        foot.add_child(this.app);
        this.foot = foot;
        this.root.add_child(foot);
    }

    // ---- sending

    _choose(target) {
        this._ask(null);
        this.target = target;
        this._renderSend();
    }

    // Packet and the file chooser open a window, so the menu closes for them. Straight to the
    // phone it stays open and the row says what happened.
    _act(id, action, value) {
        const request = {...value, to: this.target};
        if (this.target === 'nearby' || id === 'choose') {
            this.external(action, request);
            return;
        }
        this._waiting = id;
        this._sent = this.share.sent;
        this.send(action, request);
    }

    _latest(what) {
        this._act(what, 'shareLatest', {what, name: this.share[what]});
    }

    // Looks only at what kind of thing was copied. It is read after the click.
    look() {
        this.send('shareLook', null);
        const kind = copiedKind(St.Clipboard.get_default().get_mimetypes(CLIPBOARD));
        this._copied = kind;
        this._renderSend();
    }

    _sendCopied() {
        const clipboard = St.Clipboard.get_default();
        const kind = copiedKind(clipboard.get_mimetypes(CLIPBOARD));
        if (!kind) {
            this.look();
            return;
        }
        clipboard.get_content(CLIPBOARD, kind === 'files' ? 'text/uri-list' : 'image/png', (_clipboard, bytes) => {
            if (!this.root.mapped || !bytes?.get_size())
                return;
            if (kind === 'image') {
                this._savePicture(bytes);
                return;
            }
            const uris = fileList(new TextDecoder().decode(bytes.get_data()));
            if (uris.length)
                this._askAbout(uris);
        });
    }

    // A copied picture is not a file yet. One is kept at a time, in the cache folder.
    _savePicture(bytes) {
        const folder = Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_cache_dir(), 'galaxy-buds-seuil']));
        const file = folder.get_child('Copied picture.png');
        try {
            if (!folder.query_exists(null))
                folder.make_directory_with_parents(null);
        } catch {
            // Writing below reports it.
        }
        file.replace_contents_bytes_async(bytes, null, false, Gio.FileCreateFlags.PRIVATE, null, (_file, result) => {
            try {
                file.replace_contents_finish(result);
                if (this.root.mapped)
                    this._act('copied', 'sharePaths', {uris: [file.get_uri()]});
            } catch {
                this.rows.copied.note.text = 'Couldn’t save the copied picture';
            }
        });
    }

    _clearTimer() {
        if (this._timer)
            GLib.source_remove(this._timer);
        this._timer = 0;
    }

    _showSent(sent) {
        if (!this._waiting || sent === this._sent || !sent.startsWith(`${this._waiting}:`))
            return;
        const r = this.rows[this._waiting];
        this._waiting = '';
        this._sent = sent;
        r.note.text = 'On its way to your phone';
        pop(r.badge);
        this._clearTimer();
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, SENT_MS, () => {
            this._timer = 0;
            r.note.text = r.text;
            return GLib.SOURCE_REMOVE;
        });
    }

    // ---- the page

    collapse() {
        this._waiting = '';
        this._ask(null);
        this._clearTimer();
        this.move(false);
    }

    move(on) {
        this._moving = on;
        this._motion = null;
        this._syncMotion();
    }

    _syncMotion() {
        const ready = Boolean(this._moving && this.share?.receive && this.share.ready);
        if (ready !== this._motion) {
            this._motion = ready;
            pulse(this.receive.budsIcon, ready);
        }
    }

    render(s, state) {
        this.share = s;
        reveal(this.notice, Boolean(state.error));
        this.notice.text = state.error || '';
        if (s.packet)
            rescueFocus(this.install, this.back);
        else
            rescueFocus(this.receiveCard, this.back);
        reveal(this.install, !s.packet);
        this.receiveTitle.visible = this.receiveCard.visible = this.foot.visible = s.packet;
        this.caption.text = s.ready ? 'Ready to receive' : s.receive ? 'Getting ready…' : 'Send and receive files';
        setSwitch(this.receive, 'Receive files', s.receive);
        this.receiveNote.text = s.ready && s.name ? `Visible as “${s.name}”`
            : s.receive ? 'Starting…' : 'Let your phone find this laptop';
        this._renderSend();
        this._showSent(s.sent);
        this._syncMotion();
    }

    _renderSend() {
        const s = this.share;
        if (!s)
            return;
        const can = {phone: s.phone, nearby: s.packet};
        // The phone first, because nothing has to be picked or accepted. A choice stays while it works.
        if (!can[this.target])
            this.target = s.phone ? 'phone' : s.packet ? 'nearby' : '';
        for (const b of this.targets) {
            selected(b, b.target === this.target);
            usable(b, can[b.target]);
        }
        this.marker.moveTo(this.targets.find(b => b.target === this.target) ?? null);
        this.sendTitle.visible = this.marker.row.visible = this.card.visible = s.phone || s.packet;
        const {choose, screenshot, download, copied} = this.rows;
        choose.text = this.target === 'phone' ? 'They go straight to the phone' : 'Then pick who gets them in Packet';
        screenshot.text = fileName(s.screenshot) || 'No screenshots yet';
        download.text = fileName(s.download) || 'Downloads is empty';
        copied.text = {files: 'Copied files', image: 'Copied picture'}[this._copied] ?? 'No files or picture copied';
        for (const [id, r] of Object.entries(this.rows)) {
            const ready = id === 'choose' || Boolean(id === 'copied' ? this._copied : s[id]);
            usable(r, ready && Boolean(this.target));
            if (!this._timer)
                r.note.text = r.text;
            r.accessible_name = `${r.name}, ${r.text}`;
        }
    }
}
