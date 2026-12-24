// SPDX-License-Identifier: GPL-3.0-or-later
// Samsung's own product pictures, fetched from Samsung's website to this computer when the
// user asks for them in the settings window. None come with the extension. Never imported by
// GNOME Shell: only the settings window uses this.
import GdkPixbuf from 'gi://GdkPixbuf';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Soup from 'gi://Soup?version=3.0';

export const SOURCE = 'https://images.samsung.com/is/image/samsung/p6pim/ca/s2602/gallery/';
const MAX_BYTES = 8 * 1024 * 1024, MAX_SIDE = 4096;
const buds = (code, open, pair) => ({
    'buds': [`${code}-${open}`, 300, 150], 'buds-pair': [`${code}-${pair}`, 300, 150]});
// The pen stands left of the phone, in the first 28% of the picture.
const phone = code => ({'phone': [code, 300, 150, .28], 'phone-thumb': [code, 52, 68, .28]});
export const COLOURS = {
    buds: [
        ['Black', buds('ca-galaxy-buds4-r640-sm-r640nzkaxac', 550999752, 550999768)],
        ['White', buds('ca-galaxy-buds4-r640-sm-r640nzwaxac', 550999773, 550999789)],
        ['Pink Gold', buds('ca-galaxy-buds4-r640-579628-sm-r640nzdaxac', 551000459, 551000470)],
    ],
    phone: [
        ['Sky Blue', phone('ca-galaxy-s26-ultra-s948-sm-s948wlbexac-550817041')],
        ['Black', phone('ca-galaxy-s26-ultra-s948-sm-s948wzkexac-550817152')],
    ],
};

const path = (...parts) => GLib.build_filenamev(parts);
const exists = file => GLib.file_test(file, GLib.FileTest.EXISTS);

// Downloads live in a folder of their own, samsung-<time>, inside the folder for the user's own
// pictures, which are never touched. A new name each time also makes GNOME Shell read them again.
export class Pictures {
    constructor(folder = path(GLib.get_user_data_dir(), 'galaxy-buds-seuil', 'art'), source = SOURCE) {
        this.folder = folder;
        this.source = source;
    }

    folders() {
        try {
            const names = [], entries = GLib.Dir.open(this.folder, 0);
            for (let name = entries.read_name(); name; name = entries.read_name()) {
                if (/^samsung-\d+$/.test(name))
                    names.push(name);
            }
            return names.sort();
        } catch {
            return [];
        }
    }

    // choice: {buds: index, phone: index} into COLOURS, either may be left out. Everything is
    // downloaded and checked first, so a failure changes nothing.
    async fetch(choice, cancellable = null) {
        const wanted = {}, originals = new Map(), ready = new Map();
        for (const [device, index] of Object.entries(choice))
            Object.assign(wanted, COLOURS[device][index][1]);
        for (const [name, [code, width, height, from = 0]] of Object.entries(wanted)) {
            if (!originals.has(code))
                originals.set(code, await this._download(code, cancellable));
            ready.set(`${name}.png`, fit(originals.get(code), width, height, from));
        }
        if (!ready.size)
            return;
        const before = this.folders();
        // What was fetched for the other device stays.
        for (const device of Object.keys(COLOURS).filter(d => !(d in choice))) {
            for (const name of Object.keys(COLOURS[device][0][1]).map(n => `${n}.png`)) {
                const old = before.length ? path(this.folder, before.at(-1), name) : '';
                if (old && exists(old))
                    ready.set(name, GLib.file_get_contents(old)[1]);
            }
        }
        const fresh = path(this.folder, '.samsung-new');
        this._delete(fresh);
        GLib.mkdir_with_parents(fresh, 0o755);
        for (const [name, bytes] of ready)
            GLib.file_set_contents(path(fresh, name), bytes);
        Gio.File.new_for_path(fresh).move(Gio.File.new_for_path(
            path(this.folder, `samsung-${GLib.get_real_time()}`)), Gio.FileCopyFlags.NONE, null, null);
        this._remove(before);
    }

    remove() {
        this._remove(this.folders());
    }

    _remove(folders) {
        for (const name of folders)
            this._delete(path(this.folder, name));
    }

    // Only the files fetch() makes; a folder with anything else in it stays.
    _delete(folder) {
        for (const device of Object.values(COLOURS)) {
            for (const name of Object.keys(device[0][1]))
                GLib.unlink(path(folder, `${name}.png`));
        }
        GLib.rmdir(folder);
    }

    _download(code, cancellable) {
        this._session ??= new Soup.Session({timeout: 30, user_agent: 'galaxy-control-center'});
        const message = Soup.Message.new('GET', this.source + code);
        return new Promise((resolve, reject) => {
            this._session.send_and_read_async(message, GLib.PRIORITY_DEFAULT, cancellable, (session, result) => {
                try {
                    const bytes = session.send_and_read_finish(result);
                    if (message.status_code !== 200 || bytes.get_size() > MAX_BYTES)
                        throw new Error(`Unexpected answer ${message.status_code}`);
                    const image = GdkPixbuf.Pixbuf.new_from_stream(Gio.MemoryInputStream.new_from_bytes(bytes), null);
                    if (!image.has_alpha || Math.max(image.width, image.height) > MAX_SIDE)
                        throw new Error('Not a product picture');
                    resolve(image);
                } catch (error) {
                    reject(error);
                }
            });
        });
    }
}

// The device itself, without the empty space around it, centred in a transparent PNG.
// `from` leaves out that part of the picture's left side.
export function fit(image, width, height, from = 0) {
    // Read once: every use of an image property inside the loop would cost a call.
    const pixels = image.get_pixels(), stride = image.rowstride, columns = image.width, rows = image.height;
    const start = Math.round(columns * from);
    let left = columns, right = -1, top = rows, bottom = -1;
    for (let y = 0; y < rows; y++) {
        for (let x = start, i = y * stride + start * 4 + 3; x < columns; x++, i += 4) {
            if (pixels[i] < 24)
                continue;
            if (x < left)
                left = x;
            if (x > right)
                right = x;
            if (y < top)
                top = y;
            bottom = y;
        }
    }
    if (right < 0)
        throw new Error('Empty picture');
    const device = image.new_subpixbuf(left, top, right - left + 1, bottom - top + 1);
    const scale = Math.min((width - 4) / device.width, (height - 4) / device.height);
    const w = Math.max(1, Math.round(device.width * scale)), h = Math.max(1, Math.round(device.height * scale));
    const canvas = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, true, 8, width, height);
    canvas.fill(0);
    device.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR)
        .copy_area(0, 0, w, h, canvas, Math.floor((width - w) / 2), Math.floor((height - h) / 2));
    return canvas.save_to_bufferv('png', [], [])[1];
}
