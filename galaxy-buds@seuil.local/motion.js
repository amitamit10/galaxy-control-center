// SPDX-License-Identifier: GPL-3.0-or-later
// Movement shared by the Control Center pages and the connection pop-up. It all goes through
// ease(), which GNOME makes instant when animations are off, and always ends at rest.
import Cairo from 'cairo';
import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import GObject from 'gi://GObject';
import St from 'gi://St';

const {CENTER, START} = Clutter.ActorAlign;
const OUT = Clutter.AnimationMode.EASE_OUT_QUART;
const PRESS = Clutter.AnimationMode.EASE_OUT_CUBIC;
const BACK = Clutter.AnimationMode.EASE_OUT_BACK;

export function animated() {
    return St.Settings.get().enable_animations;
}

// ---- pages

// A page arrives from `dx` pixels to the side while its parts glide up one after another.
export function enter(page, dx = 0) {
    settle(page);
    if (!animated())
        return;
    page.set({opacity: 0, translation_x: dx});
    page.ease({opacity: 255, translation_x: 0, duration: 230, mode: OUT});
    page.get_children().filter(part => part.visible).forEach((part, i) => {
        part.translation_y = 10;
        part.ease({translation_y: 0, delay: Math.min(i, 8) * 24, duration: 260, mode: OUT});
    });
    recount(page);
}

// Puts a page back at rest, also when it left halfway through its entrance.
export function settle(page) {
    for (const actor of [page, ...page.get_children()]) {
        for (const property of ['translation-x', 'translation-y', 'scale-x', 'scale-y', 'rotation-angle-z'])
            actor.remove_transition(property);
        actor.set({translation_x: 0, translation_y: 0, scale_x: 1, scale_y: 1, rotation_angle_z: 0});
    }
    page.remove_transition('opacity');
    page.opacity = 255;
}

// Shows a part that unfolds inside a card, or hides it at once.
export function reveal(actor, show) {
    const fresh = show && !actor.visible;
    actor.visible = Boolean(show);
    if (show && !fresh)
        return;
    actor.remove_transition('opacity');
    actor.remove_transition('translation-y');
    actor.set({opacity: 255, translation_y: 0});
    if (!fresh || !animated() || actor.get_parent()?.mapped === false)
        return;
    actor.set({opacity: 0, translation_y: -10});
    actor.ease({opacity: 255, duration: 190, mode: OUT});
    actor.ease({translation_y: 0, duration: 240, mode: OUT});
}

// Slides a list or sub-section gently into place (used when paging items).
export function slide(actor, dx = 12) {
    actor.remove_transition('opacity');
    actor.remove_transition('translation-x');
    actor.set({opacity: 255, translation_x: 0});
    if (!animated() || actor.mapped === false)
        return;
    actor.set({opacity: 0, translation_x: dx});
    actor.ease({opacity: 255, duration: 160, mode: OUT});
    actor.ease({translation_x: 0, duration: 200, mode: OUT});
}

// Smoothly fades `actor` to `opacity` only when its target actually changes.
export function fadeTo(actor, opacity, duration = 220) {
    if (actor._targetOpacity === opacity)
        return;
    actor._targetOpacity = opacity;
    actor.remove_transition('opacity');
    if (!animated() || actor.mapped === false) {
        actor.opacity = opacity;
        return;
    }
    actor.ease({opacity, duration, mode: OUT});
}

// Rotates a dropdown chevron continuously by 180 degrees while resting at 0.
export function turn(arrow, open) {
    const next = open ? 'pan-up-symbolic' : 'pan-down-symbolic';
    if (arrow.icon_name === next)
        return;
    arrow.icon_name = next;
    arrow.remove_transition('rotation-angle-z');
    arrow.rotation_angle_z = 0;
    if (!animated() || arrow.mapped === false)
        return;
    arrow.set_pivot_point(0.5, 0.5);
    arrow.rotation_angle_z = open ? -180 : 180;
    arrow.ease({rotation_angle_z: 0, duration: 220, mode: OUT});
}

// ---- controls

// Buttons give a little under the finger.
export function pressable(button) {
    button.set_pivot_point(0.5, 0.5);
    button.connect('notify::pressed', () => {
        button.remove_transition('scale-x');
        button.remove_transition('scale-y');
        if (!animated() || button.mapped === false) {
            button.set({scale_x: 1, scale_y: 1});
            return;
        }
        const scale = button.pressed ? 0.965 : 1;
        button.ease({scale_x: scale, scale_y: scale,
            duration: button.pressed ? 80 : 210,
            mode: button.pressed ? PRESS : BACK});
    });
}

// A switch whose knob slides. `state` works like the one of PopupMenu.Switch.
export function toggle(on = false) {
    const track = new St.Widget({style_class: 'galaxy-toggle', y_align: CENTER,
        layout_manager: new Clutter.BinLayout()});
    track.set_text_direction(Clutter.TextDirection.LTR);
    const knob = new St.Widget({style_class: 'galaxy-toggle-knob', x_expand: true, y_expand: true,
        x_align: START, y_align: CENTER});
    knob.set_pivot_point(0.5, 0.5);
    track.add_child(knob);
    let state = false;
    const theme = St.ThemeContext.get_for_stage(global.stage);
    const travel = () => state ? 20 * theme.scale_factor : 0;
    theme.connectObject('notify::scale-factor', () => {
        knob.remove_transition('translation-x');
        knob.remove_transition('scale-x');
        knob.set({translation_x: travel(), scale_x: 1});
    }, track);
    Object.defineProperty(track, 'state', {
        get: () => state,
        set: value => {
            if (state === Boolean(value))
                return;
            state = Boolean(value);
            if (state)
                track.add_style_pseudo_class('checked');
            else
                track.remove_style_pseudo_class('checked');
            knob.remove_transition('translation-x');
            knob.remove_transition('scale-x');
            if (!animated() || !track.mapped) {
                knob.set({translation_x: travel(), scale_x: 1});
                return;
            }
            knob.scale_x = 1.18;
            knob.ease({scale_x: 1, duration: 190, mode: OUT});
            knob.ease({translation_x: travel(), duration: 210, mode: OUT});
        },
    });
    track.state = on;
    return track;
}

// A shape that glides behind the chosen one of the buttons in `row`: add this in place of `row`.
export const Marked = GObject.registerClass(class GalaxyMarked extends St.Widget {
    // `mark` is the shape itself, aligned inside the chosen button's area.
    constructor(row, mark, onMove = null) {
        super({layout_manager: new Clutter.BinLayout(), x_expand: true});
        this.row = row;
        this.mark = new St.Bin({visible: false, child: mark});
        this._onMove = onMove;
        this.add_child(this.mark);
        this.add_child(row);
        row.bind_property('visible', this, 'visible', GObject.BindingFlags.SYNC_CREATE);
    }

    // The buttons first, then the mark on the one it belongs to.
    vfunc_allocate(box) {
        this.set_allocation(box);
        const area = this.get_theme_node().get_content_box(box);
        this.row.allocate(area);
        if (!this.target)
            return;
        const at = this.target.get_allocation_box();
        this.mark.allocate(new Clutter.ActorBox({x1: area.x1 + at.x1, y1: area.y1 + at.y1,
            x2: area.x1 + at.x2, y2: area.y1 + at.y2}));
    }

    // Call with null before the buttons are destroyed.
    moveTo(button) {
        const last = this.target;
        if (button === last)
            return;
        this.target = button;
        this.mark.visible = Boolean(button);
        const from = last && button && this.mark.mapped && animated()
            ? last.allocation.x1 + this.mark.translation_x - button.allocation.x1 : 0;
        this.mark.remove_transition('translation-x');
        this.mark.translation_x = from;
        this.queue_relayout();
        if (from) {
            this.mark.ease({translation_x: 0, duration: 280, mode: OUT});
            this._onMove?.(button);
        }
    }
});

// ---- battery levels

// Something that shows a level from 0 to 1 and glides to each new one.
const Level = GObject.registerClass({
    Properties: {level: GObject.ParamSpec.double('level', null, null, GObject.ParamFlags.READWRITE, 0, 1, 0)},
}, class GalaxyLevel extends St.Widget {
    get level() {
        return this._level ?? 0;
    }

    set level(level) {
        if (level === this.level)
            return;
        this._level = level;
        this.notify('level');
        this._redraw();
    }

    show_level(level) {
        if (level === (this._target ?? 0))
            return;
        this._target = level;
        this._glide();
    }

    // Fills up again from empty.
    refill() {
        this.remove_transition('level');
        this.level = 0;
        this._glide();
    }

    _glide() {
        this.remove_transition('level');
        if (this.mapped && animated())
            this.ease_property('level', this._target ?? 0, {duration: 680, mode: OUT});
        else
            this.level = this._target ?? 0;
    }
});

// A rounded bar.
export const Meter = GObject.registerClass(class GalaxyMeter extends Level {
    constructor() {
        super({style_class: 'galaxy-meter', x_expand: true});
        this.fill = new St.Widget({style_class: 'galaxy-meter-fill'});
        this.add_child(this.fill);
    }

    _redraw() {
        this.queue_relayout();
    }

    vfunc_allocate(box) {
        this.set_allocation(box);
        const {x1, y1, x2, y2} = this.get_theme_node().get_content_box(box);
        // Never narrower than its round ends, unless empty.
        const width = this.level > 0 ? Math.max(y2 - y1, Math.round((x2 - x1) * this.level)) : 0;
        const left = this.get_text_direction() === Clutter.TextDirection.RTL ? x2 - width : x1;
        this.fill.allocate(new Clutter.ActorBox({x1: left, y1, x2: left + width, y2}));
    }
});

// An arc, open at the bottom, around `glyph`. Its colours come from the stylesheet.
const ARC_START = 158 / 180 * Math.PI, ARC = 224 / 180 * Math.PI;
export const Gauge = GObject.registerClass(class GalaxyGauge extends Level {
    constructor(glyph) {
        super({layout_manager: new Clutter.BinLayout(), x_align: CENTER});
        this.arc = new St.DrawingArea({style_class: 'galaxy-gauge'});
        this.arc.connect('repaint', () => this._draw());
        this.add_child(this.arc);
        glyph.add_style_class_name('galaxy-gauge-glyph');
        glyph.set({x_expand: true, y_expand: true, x_align: CENTER, y_align: START});
        this.add_child(glyph);
    }

    _redraw() {
        this.arc.queue_repaint();
    }

    set low(low) {
        this.arc.style_class = `galaxy-gauge${low ? ' galaxy-gauge-low' : ''}`;
    }

    _draw() {
        const [width] = this.arc.get_surface_size();
        const node = this.arc.get_theme_node(), cr = this.arc.get_context();
        const line = width / 8, radius = (width - line) / 2;
        cr.setLineWidth(line);
        cr.setLineCap(Cairo.LineCap.ROUND);
        const stroke = (name, part) => {
            const [found, color] = node.lookup_color(name, false);
            if (!found)
                return;
            cr.setSourceRGBA(color.red / 255, color.green / 255, color.blue / 255, color.alpha / 255);
            cr.arc(width / 2, width / 2, radius, ARC_START, ARC_START + ARC * part);
            cr.stroke();
        };
        stroke('-galaxy-track', 1);
        if (this.level > 0)
            stroke('-galaxy-level', this.level);
        cr.$dispose();
    }
});

// Writes a level. A change that can be seen counts up or down to the new one.
export function showPercent(label, value, prefix = '', none = '—') {
    const last = label.level;
    const level = label.level = {value, prefix};
    if (value !== null && last?.value === value && last.count) {
        level.count = last.count;
        return;
    }
    last?.count?.remove_transition('value');
    if (value !== null && last && last.value !== null && last.value !== value && label.mapped && animated())
        count(label, last.value);
    else
        label.text = value === null ? none : `${prefix}${value}%`;
}

function count(label, from) {
    const {value} = label.level;
    const adjustment = new St.Adjustment({actor: label, lower: 0, upper: 100, value: from});
    label.level.count?.remove_transition('value');
    label.level.count = adjustment;
    adjustment.connect('notify::value', () => {
        if (label.level.count === adjustment)
            label.text = `${label.level.prefix}${Math.round(adjustment.value)}%`;
    });
    adjustment.ease(value, {duration: 550, mode: OUT, onStopped: () => {
        if (label.level.count === adjustment) {
            label.level.count = null;
            label.text = `${label.level.prefix}${value}%`;
        }
    }});
}

// Every level inside `actor` fills up again, from a number just as wide so nothing jumps.
export function recount(actor) {
    if (!animated())
        return;
    for (const child of actor.get_children()) {
        const value = child.level?.value ?? null;
        if (value !== null && child.mapped)
            count(child, Math.max(value - 30, value >= 10 ? 10 : 0));
        if (child.mapped)
            child.refill?.();
        recount(child);
    }
}

// ---- pictures

// A looping picture of 24 frames, six to a row. It moves only between play(true) and play(false).
export function filmstrip(sheet) {
    const strip = new St.Widget({style_class: 'galaxy-strip', clip_to_allocation: true});
    sheet.style_class = 'galaxy-strip-sheet';
    strip.add_child(sheet);
    let timer = 0, frame = 0;
    const stop = () => {
        if (timer)
            GLib.source_remove(timer);
        timer = 0;
    };
    const show = () => sheet.set({translation_x: -(frame % 6) * strip.width,
        translation_y: -Math.floor(frame / 6) * strip.height});
    strip.play = on => {
        stop();
        frame = 0;
        show();
        if (on && animated()) {
            timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 66, () => {
                frame = (frame + 1) % 24;
                show();
                return GLib.SOURCE_CONTINUE;
            });
        }
    };
    Object.defineProperty(strip, 'playing', {get: () => timer > 0});
    strip.connect('destroy', stop);
    return strip;
}

// Lands with a small bounce.
export function pop(actor, from = 0.72, duration = 320) {
    if (!actor || !animated())
        return;
    actor.set_pivot_point(0.5, 0.5);
    actor.remove_transition('scale-x');
    actor.remove_transition('scale-y');
    actor.set({scale_x: from, scale_y: from});
    actor.ease({scale_x: 1, scale_y: 1, duration, mode: BACK});
}

// Fades softly in and out until stopped with pulse(actor, false).
export function pulse(actor, on) {
    actor.remove_transition('opacity');
    actor.opacity = 255;
    if (on && animated()) {
        actor.ease({opacity: 110, duration: 900, autoReverse: true, repeatCount: -1,
            mode: Clutter.AnimationMode.EASE_IN_OUT_SINE});
    }
}

// Three small bars that dance(bars, true) to music.
export function bars() {
    const group = new St.BoxLayout({style_class: 'galaxy-bars', x_expand: true, y_expand: true,
        x_align: CENTER, y_align: CENTER});
    for (let i = 0; i < 3; i++) {
        const bar = new St.Widget({style_class: 'galaxy-bar'});
        bar.set_pivot_point(0.5, 1);
        group.add_child(bar);
    }
    return group;
}

export function dance(group, on) {
    group.get_children().forEach((bar, i) => {
        bar.remove_transition('scale-y');
        bar.scale_y = [0.6, 1, 0.75][i];
        if (on && animated()) {
            bar.ease({scale_y: [1, 0.35, 0.95][i], duration: [420, 560, 340][i], autoReverse: true,
                repeatCount: -1, mode: Clutter.AnimationMode.EASE_IN_OUT_SINE});
        }
    });
}

// A picture hovers gently. Only while its page is open: stop with hover(actor, false).
export function hover(actor, on) {
    actor.remove_transition('translation-y');
    actor.translation_y = 0;
    if (on && animated()) {
        actor.ease({translation_y: -5, duration: 1700, autoReverse: true, repeatCount: -1,
            mode: Clutter.AnimationMode.EASE_IN_OUT_SINE});
    }
}

// Prepares a round badge to ring: returns a function that shakes it and sends out waves.
export function ringer(badge) {
    const image = badge.child;
    badge.child = null;
    const stack = new St.Widget({layout_manager: new Clutter.BinLayout()});
    const waves = [0, 1, 2].map(() => {
        const wave = new St.Widget({style_class: 'galaxy-wave', opacity: 0, x_expand: true, y_expand: true,
            x_align: CENTER, y_align: CENTER});
        wave.set_pivot_point(0.5, 0.5);
        stack.add_child(wave);
        return wave;
    });
    image.set_pivot_point(0.5, 0.5);
    stack.add_child(image);
    badge.child = stack;
    const play = () => {
        if (!animated())
            return;
        waves.forEach((wave, i) => {
            wave.remove_all_transitions();
            wave.set({opacity: 255, scale_x: 0, scale_y: 0});  // unseen until its turn
            wave.ease({opacity: 0, scale_x: 3.2, scale_y: 3.2, delay: i * 350, duration: 1050,
                repeatCount: 2, mode: OUT, onStopped: () => wave.set({opacity: 0, scale_x: 1, scale_y: 1})});
        });
        image.remove_all_transitions();
        image.rotation_angle_z = 0;
        image.ease({rotation_angle_z: 14, duration: 75, autoReverse: true, repeatCount: 23,
            mode: Clutter.AnimationMode.EASE_IN_OUT_QUAD,
            onStopped: () => (image.rotation_angle_z = 0)});
    };
    play.stop = () => {
        for (const wave of waves) {
            wave.remove_all_transitions();
            wave.set({opacity: 0, scale_x: 1, scale_y: 1});
        }
        image.remove_all_transitions();
        image.rotation_angle_z = 0;
    };
    return play;
}
