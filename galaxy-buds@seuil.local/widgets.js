// SPDX-License-Identifier: GPL-3.0-or-later
// Small St helpers shared by the Galaxy Control Center pages.
import Atk from 'gi://Atk';
import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {accentTheme, isDarkTheme} from './state.js';
import {pressable, toggle} from './motion.js';

export const CENTER = Clutter.ActorAlign.CENTER;

// Called with every control that receives keyboard focus, so a scrolled menu
// can keep it in view on small screens.
let focusHook = null;
export function onFocus(hook) {
    focusHook = hook;
}

export function box(style, vertical = false) {
    return new St.BoxLayout({style_class: style, vertical, x_expand: true});
}

export function label(text, style = '') {
    return new St.Label({text, style_class: style, y_align: CENTER});
}

export function wrapped(text, style = '') {
    const l = label(text, style);
    l.clutter_text.line_wrap = true;
    l.clutter_text.ellipsize = 0;
    return l;
}

export function button(name, child, style, action) {
    const b = new St.Button({accessible_name: name, child, style_class: style,
        can_focus: true, track_hover: true, reactive: true, y_align: CENTER});
    b.connect('clicked', action);
    b.connect('key-focus-in', () => focusHook?.(b));
    pressable(b);
    return b;
}

export function usable(widget, active) {
    widget.reactive = widget.can_focus = Boolean(active);
    widget.opacity = active ? 255 : 120;
}

export function selected(widget, active) {
    if (active) {
        widget.add_style_pseudo_class('checked');
        widget.add_accessible_state(Atk.StateType.CHECKED);
    } else {
        widget.remove_style_pseudo_class('checked');
        widget.remove_accessible_state(Atk.StateType.CHECKED);
    }
}

// Icons come from the theme (names ending in -symbolic) or from this
// extension's own icons folder. Never from data sent by a device.
export function icon(dir, name, size) {
    const args = {icon_size: size, y_align: CENTER};
    if (name.endsWith('-symbolic'))
        args.icon_name = name;
    else
        args.gicon = fileIcon(dir, name);
    return new St.Icon(args);
}

// The green charging bolt shown after a battery level. Hidden until something charges.
export function bolt(dir, size) {
    const b = icon(dir, 'charging', size);
    b.add_style_class_name('galaxy-bolt');
    b.visible = false;
    return b;
}

// The picture with this name, or null. Those the user had fetched (pictures.js) go before their
// own in ~/.local/share/galaxy-buds-seuil/art; the two are never mixed for one device.
export function artFile(name) {
    const art = Gio.File.new_for_path(GLib.build_filenamev([GLib.get_user_data_dir(), 'galaxy-buds-seuil', 'art']));
    const regular = file => file.query_file_type(Gio.FileQueryInfoFlags.NONE, null) === Gio.FileType.REGULAR;
    let folder = art;
    try {
        const fetched = [...art.enumerate_children('standard::name', Gio.FileQueryInfoFlags.NONE, null)]
            .map(info => info.get_name()).filter(n => /^samsung-\d+$/.test(n)).sort().at(-1);
        if (fetched && regular(art.get_child(fetched).get_child(`${name.split('-')[0]}.png`)))
            folder = art.get_child(fetched);
    } catch {
        // No such folder yet.
    }
    const file = folder.get_child(`${name}.png`);
    return regular(file) ? file : null;
}

export function showArt(widget, file) {
    widget.style = `background-image: ${file ? `url("${file.get_uri()}")` : 'none'};`;
}

// A 2:1 product picture: the first of `names` the user has, or nothing at all.
export function picture(names, style = '') {
    const widget = new St.Widget({style_class: `galaxy-picture ${style}`, x_align: CENTER});
    const file = [names].flat().map(artFile).find(f => f);
    widget.ownPicture = Boolean(file);
    if (file)
        showArt(widget, file);
    return widget;
}

const THEME_CLASSES = ['blue', 'brown', 'green', 'grey', 'orange', 'purple', 'red', 'yellow']
    .map(name => `galaxy-theme-${name}`);

function safeSettings(schemaId, key) {
    try {
        const source = Gio.SettingsSchemaSource.get_default();
        const schema = source?.lookup(schemaId, true);
        if (!schema || !schema.has_key(key))
            return null;
        return new Gio.Settings({schema_id: schemaId});
    } catch {
        return null;
    }
}

function setThemeClass(widget, name, on) {
    if (on && !widget.has_style_class_name(name))
        widget.add_style_class_name(name);
    else if (!on && widget.has_style_class_name(name))
        widget.remove_style_class_name(name);
}

// Match light/dark mode and the active Zorin or GNOME accent color on `widget`.
// Menu pages derive dark/light from inherited foreground luminance; the floating
// connection card passes `{fromScheme: true}` because it paints its own colors.
export function followTheme(widget, {fromScheme = false} = {}) {
    const userTheme = safeSettings('org.gnome.shell.extensions.user-theme', 'name');
    const ifaceAccent = safeSettings('org.gnome.desktop.interface', 'accent-color');
    const ifaceScheme = fromScheme ? safeSettings('org.gnome.desktop.interface', 'color-scheme') : null;
    const signals = [];
    const readStr = (settings, key) => {
        try {
            const value = settings?.get_string(key);
            return typeof value === 'string' ? value : '';
        } catch {
            return '';
        }
    };
    const syncPalette = () => {
        const themeName = readStr(userTheme, 'name');
        const accent = accentTheme(themeName, readStr(ifaceAccent, 'accent-color'));
        const wanted = accent ? `galaxy-theme-${accent}` : '';
        for (const cls of THEME_CLASSES)
            setThemeClass(widget, cls, cls === wanted);
        if (fromScheme)
            setThemeClass(widget, 'galaxy-dark', isDarkTheme(themeName, readStr(ifaceScheme, 'color-scheme')));
    };
    const syncLuminance = () => {
        const {red, green, blue} = widget.get_theme_node().get_foreground_color();
        setThemeClass(widget, 'galaxy-dark', red + green + blue > 382);
    };
    if (fromScheme) {
        syncPalette();
    } else {
        widget.connect('style-changed', () => {
            syncLuminance();
            syncPalette();
        });
        syncPalette();
    }
    for (const [settings, key] of [[userTheme, 'name'], [ifaceAccent, 'accent-color'], [ifaceScheme, 'color-scheme']]) {
        if (!settings)
            continue;
        signals.push([settings, settings.connect(`changed::${key}`, syncPalette)]);
    }
    if (signals.length) {
        widget.connect('destroy', () => {
            for (const [settings, id] of signals)
                settings.disconnect(id);
            signals.length = 0;
        });
    }
}

// Before hiding or rebuilding `container`: keyboard focus inside it moves to `fallback`.
export function rescueFocus(container, fallback) {
    let actor = global.stage.get_key_focus();
    while (actor && actor !== container)
        actor = actor.get_parent();
    if (actor)
        fallback?.grab_key_focus();
}

const cache = new Map();
export function fileIcon(dir, name) {
    const key = `${dir.get_path()}/${name}`;
    if (!cache.has(key))
        cache.set(key, new Gio.FileIcon({file: dir.resolve_relative_path(`icons/${name}-symbolic.svg`)}));
    return cache.get(key);
}

// A full-width settings row: coloured badge, title with optional detail, and
// a trailing value, switch or arrow.
export function row(dir, parent, text, glyph, color, suffix, callback, detail = null) {
    const children = box('buds-row-inner');
    const image = icon(dir, glyph, 16);
    const badge = new St.Bin({style_class: `buds-badge buds-${color}`, child: image, y_align: CENTER});
    children.add_child(badge);
    const left = box('buds-description', true);
    left.y_align = CENTER;
    left.add_child(label(text, 'buds-row-name'));
    if (detail)
        left.add_child(detail);
    children.add_child(left);
    suffix.y_align = CENTER;
    children.add_child(suffix);
    const b = button(text, children, 'buds-row', callback);
    b.budsIcon = image;
    b.badge = badge;
    b.x_align = Clutter.ActorAlign.FILL;
    b.x_expand = true;
    const divider = new St.Widget({style_class: 'buds-divider', x_expand: true});
    parent.add_child(divider);
    parent.add_child(b);
    // A thin line between neighbours, never above the first row that shows.
    const rows = parent.budsRows ??= [];
    rows.push({b, divider});
    const sync = () => {
        let above = false;
        for (const r of rows) {
            r.divider.visible = above && r.b.visible;
            above ||= r.b.visible;
        }
    };
    b.connect('notify::visible', sync);
    b.connect('destroy', () => rows.splice(0));
    sync();
    return b;
}

// The current value of a setting, under its name.
export function valueDetail(text = '') {
    return label(text, 'buds-detail galaxy-accent');
}

export function switchRow(dir, parent, text, glyph, color, callback, detail = null) {
    const knob = toggle();
    const r = row(dir, parent, text, glyph, color, knob, callback, detail);
    r.accessible_role = Atk.Role.CHECK_BOX;
    r.toggle = knob;
    return r;
}

export function setSwitch(r, title, on) {
    r.toggle.state = Boolean(on);
    selected(r, Boolean(on));
    r.accessible_name = `${title}, ${on ? 'on' : 'off'}`;
}

export function detail(text) {
    const d = wrapped(text, 'buds-detail');
    d.opacity = 200;
    return d;
}

// The arrow-and-title row at the top of every page after the overview.
export function pageHeading(dir, title, backName, onBack) {
    const head = box('buds-heading');
    const back = button(backName, icon(dir, 'go-previous-symbolic', 18), 'buds-back', onBack);
    head.add_child(back);
    const block = box('buds-title-block', true);
    block.y_align = CENTER;
    const titleLabel = label(title, 'buds-title galaxy-page-title');
    block.add_child(titleLabel);
    const caption = label('', 'buds-caption');
    caption.opacity = 200;
    block.add_child(caption);
    head.add_child(block);
    return {head, bar: head, back, caption, block, title: titleLabel};
}

// The top of a device's page: its picture with the name and status centred below. The back
// arrow, and any button added to `bar`, share the picture's row. Without a picture it is a
// plain page heading.
export function deviceHeading(dir, title, backName, onBack, art) {
    const heading = pageHeading(dir, title, backName, onBack);
    if (!art.ownPicture)
        return heading;
    const top = new St.Widget({layout_manager: new Clutter.BinLayout(), x_expand: true});
    art.add_style_class_name('galaxy-hero');
    top.add_child(art);
    heading.bar.set({y_expand: true, y_align: Clutter.ActorAlign.START});
    top.add_child(heading.bar);
    const head = box('galaxy-device', true);
    head.add_child(top);
    for (const text of [heading.title, heading.caption]) {
        heading.block.remove_child(text);
        text.x_align = CENTER;
        head.add_child(text);
    }
    heading.title.style_class = 'buds-title';
    return {...heading, head};
}
