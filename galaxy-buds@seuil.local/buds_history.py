#!/usr/bin/python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Battery history window for Galaxy Buds4 Pro.

Run with ``/usr/bin/python3 -B buds_history.py``. The window reads the readings
that ``buds_features.read_history()`` returns. Explicit Export and Clear actions
delegate file writes to ``buds_features`` and never run automatically.

Contract for ``read_history()``: a list of dicts, one per reading::

    {"time": <Unix seconds>, "left": 0..100 | None, "right": 0..100 | None,
     "case": 0..100 | None, "charging": <bitmask: 0x10 left, 0x04 right, 0x01 case>,
     "budsBattery": 0..100 (optional)}

``budsBattery`` is the single Bluetooth percentage the Buds report when no
per-earbud levels arrive. It is only valid on rows without a left or right
level. The window charts it as its own "combined" series: it is never shown as
a left or right level and never carries a charging state.

Anything else in a row is ignored. Rows that cannot be read are skipped and
counted, never invented or repaired.

The first half of this file is plain Python and cairo, so tests can run it
without a display. The GTK window starts at ``HistoryWindow``.
"""
from __future__ import annotations

import bisect
import csv
import io
import json
import math
import sys
import threading
import time
from collections import namedtuple
from datetime import datetime, timedelta
from pathlib import Path

import cairo

HERE = Path(__file__).resolve().parent
APP_ID = "local.seuil.BudsHistory"
TITLE = "Buds4 Pro battery history"
REFRESH_SECONDS = 15

COMPONENTS = ("left", "right", "case")
NAMES = {"left": "Left earbud", "right": "Right earbud", "case": "Case"}
SHORT = {"left": "Left", "right": "Right", "case": "Case"}
CHARGING_BITS = {"left": 0x10, "right": 0x04, "case": 0x01}
# The combined Bluetooth level. A chart series of its own, never a component: no card of
# per-ear values, no charging lane, no charging state.
COMBINED = "buds"
SERIES = COMPONENTS + (COMBINED,)
NAMES[COMBINED] = "Buds, combined"
SHORT[COMBINED] = "Buds"

RANGES = (("1 h", 3600, "last hour"), ("6 h", 6 * 3600, "last 6 hours"),
          ("24 h", 24 * 3600, "last 24 hours"), ("7 days", 7 * 86400, "last 7 days"))
DEFAULT_RANGE = 24 * 3600

# The backend logs a reading when something changes and at least hourly while the Buds are
# connected (buds_features.HISTORY_HEARTBEAT). More than 90 minutes of silence therefore
# means the Buds were not reporting.
GAP_SECONDS = 90 * 60
CLOCK_SKEW = 300           # readings further ahead than this are not believable

Reading = namedtuple("Reading", "time left right case charging buds", defaults=(None,))
Reading.value = lambda self, comp: getattr(self, comp)
Reading.is_charging = lambda self, comp: (
    comp in CHARGING_BITS and getattr(self, comp) is not None
    and bool(self.charging & CHARGING_BITS[comp]))
Reading.has_data = lambda self: any(getattr(self, c) is not None for c in SERIES)


def source(reading):
    """"earbuds" (per-ear levels), "combined" (one Bluetooth level) or None."""
    if reading.left is not None or reading.right is not None:
        return "earbuds"
    return "combined" if reading.buds is not None else None

Model = namedtuple("Model", "rows skipped threshold times", defaults=((),))


# --------------------------------------------------------------------------- data

def _percent(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and math.isfinite(value) and value.is_integer():
        number = int(value)
    else:
        return None
    return number if 0 <= number <= 100 else None


def _timestamp(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def build_model(rows, now):
    """Turn whatever ``read_history`` returned into sorted readings.

    A row whose time is missing, not a number, or in the future is dropped.
    A percentage outside 0-100 or not a whole number becomes "no reading".
    Both cases add to ``skipped`` so the window can say so.
    """
    skipped = 0
    readings = {}
    if rows is None:
        rows = []
    try:
        iterator = list(rows)
    except TypeError:
        iterator = []
        skipped += 1
    for row in iterator:
        if not isinstance(row, dict):
            skipped += 1
            continue
        stamp = _timestamp(row.get("time"))
        if stamp is None or stamp > now + CLOCK_SKEW:
            skipped += 1
            continue
        values = {}
        bad = False
        for comp in COMPONENTS:
            raw = row.get(comp)
            value = _percent(raw)
            if raw is not None and value is None:
                bad = True
            values[comp] = value
        raw = row.get("budsBattery")
        buds = _percent(raw)
        if raw is not None and (buds is None or values["left"] is not None
                                or values["right"] is not None):
            bad, buds = True, None         # never alongside per-ear levels: dropped, not merged
        charging = row.get("charging")
        charging = charging if isinstance(charging, int) and not isinstance(charging, bool) \
            and charging >= 0 else 0
        skipped += bad
        readings[stamp] = Reading(stamp, values["left"], values["right"], values["case"], charging,
                                  buds)
    ordered_times = sorted(readings)
    ordered = [readings[t] for t in ordered_times]
    return Model(ordered, skipped, GAP_SECONDS, tuple(ordered_times))


def latest_with_data(model, comp=None):
    """Newest reading carrying any value (or a value for ``comp``)."""
    for reading in reversed(model.rows):
        if (reading.value(comp) is not None) if comp else reading.has_data():
            return reading
    return None


def stale_state(model, now):
    """(newest reading with data, disconnect marker or None, is stale)."""
    newest = latest_with_data(model)
    ended = model.rows[-1] if model.rows and not model.rows[-1].has_data() else None
    stale = newest is None or ended is not None or now - newest.time > model.threshold
    return newest, ended, stale


def component_status(model, comp, now):
    """What to say about one earbud or the case right now.

    ``current`` is the level only when the newest reading is recent and has it;
    ``seen`` is always the newest reading that ever had a value.
    """
    seen = latest_with_data(model, comp)
    newest = model.rows[-1] if model.rows else None
    current = None
    if newest is not None and now - newest.time <= model.threshold:
        current = newest.value(comp)
    return {
        "current": current,
        "charging": current is not None and newest.is_charging(comp),
        "seen": seen,
        "seen_level": seen.value(comp) if seen else None,
        "seen_charging": bool(seen and seen.is_charging(comp)),
    }


def segments(model, comp):
    """Runs of consecutive values for one component, split at gaps and missing values."""
    runs, run, previous = [], [], None
    for reading in model.rows:
        value = reading.value(comp)
        if value is None:
            if run:
                runs.append(run)
            run, previous = [], reading.time
            continue
        if run and reading.time - previous > model.threshold:
            runs.append(run)
            run = []
        run.append((reading.time, value))
        previous = reading.time
    if run:
        runs.append(run)
    return runs


def charging_spans(model, comp):
    """(start, end) while a component reports charging. Ends at the reading that stopped it.

    Silence longer than the gap threshold is never drawn as charging, even when the
    readings on both sides of it were charging: that stretch is shown as "no readings".
    """
    spans, start, last = [], None, None
    rows = model.rows
    for reading in rows:
        if reading.is_charging(comp):
            if start is not None and reading.time - last > model.threshold:
                spans.append((start, last))
                start = None
            if start is None:
                start = reading.time
            last = reading.time
            continue
        if start is not None:
            ended = reading.time if reading.time - last <= model.threshold else last
            spans.append((start, ended))
            start = None
    if start is not None:
        spans.append((start, last))
    return spans


def offline_spans(model, start, end):
    """Stretches inside [start, end] where the Buds sent nothing, after recording began.

    Long silences count, and so does the time after a row without levels (the backend
    writes one when the Buds disconnect) until the next reading, however short.
    """
    spans, last, gone = [], None, None
    for reading in model.rows:
        if last is not None and reading.time - last > model.threshold and gone is None:
            spans.append((last, reading.time))
        if reading.has_data():
            if gone is not None:
                spans.append((gone, reading.time))
            last, gone = reading.time, None
        elif last is not None and gone is None:
            gone = reading.time
    if gone is not None:
        spans.append((gone, end))
    elif last is not None and end - last > model.threshold:
        spans.append((last, end))
    clipped = []
    for a, b in spans:
        a, b = max(a, start), min(b, end)
        if b > a:
            clipped.append((a, b))
    return clipped


def source_switches(model, start, end):
    """Times inside [start, end] where readings change between per-ear and combined levels
    with no break in between (a break is already drawn as "no readings")."""
    switches, previous, last = [], None, None
    for reading in model.rows:
        kind = source(reading)
        if not reading.has_data():
            previous = None
        elif kind is not None:
            if previous not in (None, kind) and reading.time - last <= model.threshold \
                    and start <= reading.time <= end:
                switches.append(reading.time)
            previous = kind
        if reading.has_data():
            last = reading.time
    return switches


def nearest_reading(model, when):
    if not model.rows:
        return None
    times = model.times if model.times else [r.time for r in model.rows]
    index = bisect.bisect_left(times, when)
    candidates = [i for i in (index - 1, index) if 0 <= i < len(times)]
    return model.rows[min(candidates, key=lambda i: abs(times[i] - when))]


def rows_in_window(model, start, end):
    return [r for r in model.rows if start <= r.time <= end]


def format_csv(model, tz=None):
    """Export normalized readings as RFC 4180 CSV text."""
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow((
        "time_unix", "time_iso", "left_pct", "right_pct", "case_pct",
        "buds_combined_pct", "left_charging", "right_charging", "case_charging",
    ))
    for r in model.rows:
        dt = datetime.fromtimestamp(r.time, tz) if tz is not None else datetime.fromtimestamp(r.time).astimezone()
        writer.writerow((
            int(r.time),
            dt.isoformat(timespec="seconds"),
            "" if r.left is None else r.left,
            "" if r.right is None else r.right,
            "" if r.case is None else r.case,
            "" if r.buds is None else r.buds,
            "" if r.left is None else ("1" if r.is_charging("left") else "0"),
            "" if r.right is None else ("1" if r.is_charging("right") else "0"),
            "" if r.case is None else ("1" if r.is_charging("case") else "0"),
        ))
    return buf.getvalue()


def format_json(model, tz=None):
    """Export normalized readings as pretty-printed JSON matching read_history()."""
    _ = tz
    rows = []
    for r in model.rows:
        item = {
            "time": int(r.time),
            "left": r.left,
            "right": r.right,
            "case": r.case,
            "charging": r.charging,
        }
        if r.buds is not None and r.left is None and r.right is None:
            item["budsBattery"] = r.buds
        rows.append(item)
    return json.dumps(rows, indent=2) + "\n"


# ----------------------------------------------------------------- time formatting

def format_age(seconds):
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "just now"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes} min ago"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours} h ago" if not minutes else f"{hours} h {minutes} min ago"
    days = hours // 24
    return f"{days} day{'s' if days != 1 else ''} ago"


def format_stamp(stamp, now, tz=None):
    """"Today 14:32", "Yesterday 09:10", "Mon 14:32" within a week, else "14 Dec 14:32"."""
    when = datetime.fromtimestamp(stamp, tz)
    today = datetime.fromtimestamp(now, tz).date()
    days = (today - when.date()).days
    clock = when.strftime("%H:%M")
    if days == 0:
        return f"Today {clock}"
    if days == 1:
        return f"Yesterday {clock}"
    if 1 < days < 7:
        return f"{when.strftime('%a')} {clock}"
    return f"{when.day} {when.strftime('%b')} {clock}"


def format_full(stamp, tz=None):
    when = datetime.fromtimestamp(stamp, tz)
    return f"{when.strftime('%a')} {when.day} {when.strftime('%b')}, {when.strftime('%H:%M')}"


def describe_reading(reading, now=None, tz=None):
    """One line for the hover readout and screen readers."""
    parts = []
    if source(reading) == "combined":
        parts.append(f"Buds {reading.buds}% combined (left and right not reported separately)")
    for comp in COMPONENTS:
        value = reading.value(comp)
        if source(reading) == "combined" and comp != "case":
            continue
        if value is None:
            parts.append(f"{SHORT[comp]} no reading")
        else:
            parts.append(f"{SHORT[comp]} {value}%" + (" charging" if reading.is_charging(comp) else ""))
    return f"{format_full(reading.time, tz)}: " + ", ".join(parts)


_TICK_STEPS = (300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800)


def time_ticks(start, end, width, tz=None, min_px=68):
    """Axis ticks as (timestamp, label, is_midnight), aligned to local wall-clock time."""
    span = end - start
    if span <= 0 or width <= 0:
        return []
    step = next((s for s in _TICK_STEPS if width * s / span >= min_px), _TICK_STEPS[-1])

    def to_stamp(naive):
        return naive.timestamp() if tz is None else naive.replace(tzinfo=tz).timestamp()

    first = datetime.fromtimestamp(start, tz).replace(tzinfo=None, hour=0, minute=0,
                                                       second=0, microsecond=0)
    ticks, count = [], 0
    while count < 10000:
        naive = first + timedelta(seconds=step * count)
        count += 1
        stamp = to_stamp(naive)
        if stamp > end:
            break
        if stamp < start:
            continue
        midnight = naive.hour == 0 and naive.minute == 0
        if step >= 86400 or midnight:
            label = f"{naive.strftime('%a')} {naive.day}"
        else:
            label = naive.strftime("%H:%M")
        ticks.append((stamp, label, midnight))
    return ticks


# ------------------------------------------------------------------------ colours

# Series colours keyed by theme. Both sets keep at least 3:1 contrast against the card
# background of the matching theme (tests check this).
PALETTE = {
    False: {"left": (0.102, 0.373, 0.706), "right": (0.776, 0.275, 0.0), "case": (0.0, 0.5, 0.376),
            "buds": (0.62, 0.11, 0.52)},
    True: {"left": (0.471, 0.682, 0.929), "right": (1.0, 0.639, 0.282), "case": (0.4, 0.82, 0.62),
           "buds": (0.96, 0.55, 0.86)},
}
CARD_BACKGROUND = {False: (1.0, 1.0, 1.0), True: (0.2, 0.2, 0.22)}
FOREGROUND = {False: (0.1, 0.1, 0.12), True: (1.0, 1.0, 1.0)}
DASHES = {"left": [], "right": [7.0, 4.0], "case": [1.0, 4.5], "buds": [11.0, 3.0, 2.0, 3.0]}
LINE_WIDTH = {"left": 3.4, "right": 2.3, "case": 2.3, "buds": 2.8}


def _luminance(color):
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (channel(c) for c in color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(a, b):
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# ---------------------------------------------------------------------- the chart

LEFT, RIGHT, TOP = 44, 14, 12
INSET = 6
LANE, LANE_GAP, LABELS = 7, 3, 24
BOTTOM = LABELS + 3 * LANE + 2 * LANE_GAP + 8


class ChartView:
    """Everything the drawing needs. ``cursor`` is a Reading or None."""

    def __init__(self, model, start, end, dark=False, cursor=None, tz=None):
        self.model, self.start, self.end = model, start, end
        self.dark, self.cursor, self.tz = dark, cursor, tz


def plot_rect(width, height):
    return LEFT, TOP, width - RIGHT, height - BOTTOM


def x_to_time(view, x, width):
    x0, _, x1, _ = plot_rect(width, 0)
    fraction = min(1.0, max(0.0, (x - x0) / max(1, x1 - x0)))
    return view.start + fraction * (view.end - view.start)


def _pango():
    import gi
    gi.require_version("Pango", "1.0")
    gi.require_version("PangoCairo", "1.0")
    from gi.repository import Pango, PangoCairo
    return Pango, PangoCairo


def _text(cr, text, x, y, size, color, alpha=1.0, anchor="start", bold=False, family="Sans"):
    Pango, PangoCairo = _pango()
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(Pango.FontDescription(f"{family} {'Bold ' if bold else ''}{size}px"))
    layout.set_text(text, -1)
    width, height = layout.get_pixel_size()
    if anchor == "end":
        x -= width
    elif anchor == "middle":
        x -= width / 2
    cr.set_source_rgba(*color, alpha)
    cr.move_to(x, y - height / 2)
    PangoCairo.show_layout(cr, layout)
    return width


def draw_marker(cr, comp, x, y, size=3.6):
    if comp == "left":
        cr.arc(x, y, size, 0, 2 * math.pi)
    elif comp == "right":
        cr.rectangle(x - size, y - size, 2 * size, 2 * size)
    elif comp == COMBINED:                           # diamond
        cr.move_to(x, y - size * 1.35)
        cr.line_to(x + size * 1.35, y)
        cr.line_to(x, y + size * 1.35)
        cr.line_to(x - size * 1.35, y)
        cr.close_path()
    else:
        cr.move_to(x, y - size * 1.2)
        cr.line_to(x + size * 1.2, y + size)
        cr.line_to(x - size * 1.2, y + size)
        cr.close_path()


def draw_chart(cr, width, height, view, family="Sans"):
    """Paint the history. Pure cairo, so it also runs onto an ImageSurface in tests."""
    x0, y0, x1, y1 = plot_rect(width, height)
    if x1 - x0 < 60 or y1 - y0 < 60 or view.end <= view.start:
        return
    options = cairo.FontOptions()
    options.set_antialias(cairo.ANTIALIAS_GRAY)
    cr.set_font_options(options)
    fg = FOREGROUND[view.dark]
    colors = PALETTE[view.dark]
    span = view.end - view.start
    model = view.model

    def xs(stamp):
        return x0 + (stamp - view.start) / span * (x1 - x0)

    def ys(level):          # inset so 0% and 100% strokes and markers are not clipped
        return y1 - INSET - level / 100.0 * (y1 - y0 - 2 * INSET)

    cr.set_line_width(1)
    for level in (0, 25, 50, 75, 100):
        y = round(ys(level)) + 0.5
        cr.set_source_rgba(*fg, 0.16 if level in (0, 100) else 0.09)
        cr.move_to(x0, y)
        cr.line_to(x1, y)
        cr.stroke()
        _text(cr, f"{level}%", x0 - 8, y, 11, fg, 0.72, "end", family=family)

    ticks = time_ticks(view.start, view.end, x1 - x0, view.tz)
    for stamp, label, midnight in ticks:
        x = round(xs(stamp)) + 0.5
        cr.set_source_rgba(*fg, 0.16 if midnight else 0.07)
        cr.move_to(x, y0)
        cr.line_to(x, y1)
        cr.stroke()

    cr.save()
    cr.rectangle(x0, y0, x1 - x0, y1 - y0)
    cr.clip()
    for a, b in offline_spans(model, view.start, view.end):
        ax, bx = xs(a), xs(b)
        cr.set_source_rgba(*fg, 0.06)
        cr.rectangle(ax, y0, bx - ax, y1 - y0)
        cr.fill()
        cr.save()
        cr.rectangle(ax, y0, bx - ax, y1 - y0)
        cr.clip()
        cr.set_source_rgba(*fg, 0.16)
        cr.set_line_width(1)
        offset = -(y1 - y0)
        while ax + offset < bx:
            cr.move_to(ax + offset, y1)
            cr.line_to(ax + offset + (y1 - y0), y0)
            offset += 9
        cr.stroke()
        cr.restore()

    # Per-ear and combined levels are different measurements: mark where one hands over to
    # the other so the change of line is not read as a jump in battery.
    cr.set_line_width(1)
    cr.set_dash([2.0, 3.0])
    cr.set_source_rgba(*fg, 0.45)
    for stamp in source_switches(model, view.start, view.end):
        x = round(xs(stamp)) + 0.5
        cr.move_to(x, y0)
        cr.line_to(x, y1)
        cr.stroke()
    cr.set_dash([])

    in_view = rows_in_window(model, view.start, view.end)
    markers = len(in_view) <= 60
    for comp in SERIES:                              # thin dashed right draws over wide left
        cr.set_source_rgb(*colors[comp])
        cr.set_line_cap(1)                           # round
        cr.set_line_join(1)
        cr.set_line_width(LINE_WIDTH[comp])
        for run in segments(model, comp):
            if run[-1][0] < view.start - model.threshold or run[0][0] > view.end:
                continue
            if len(run) > 1:
                cr.set_dash(DASHES[comp])
                cr.move_to(xs(run[0][0]), ys(run[0][1]))
                for stamp, level in run[1:]:
                    cr.line_to(xs(stamp), ys(level))
                cr.stroke()
        cr.set_dash([])
        newest = None
        for stamp, level in (p for run in segments(model, comp) for p in run):
            if view.start <= stamp <= view.end:
                newest = (stamp, level)
                if markers:
                    draw_marker(cr, comp, xs(stamp), ys(level))
                    cr.fill()
        if newest and not markers:
            draw_marker(cr, comp, xs(newest[0]), ys(newest[1]), 4.4)
            cr.fill()
    cr.restore()

    if not in_view:
        _text(cr, "No readings in this period", (x0 + x1) / 2, (y0 + y1) / 2, 14, fg, 0.78,
              "middle", True, family)

    lane_top = y1 + 8
    for index, comp in enumerate(COMPONENTS):
        top = lane_top + index * (LANE + LANE_GAP)
        cr.set_source_rgba(*fg, 0.07)
        cr.rectangle(x0, top, x1 - x0, LANE)
        cr.fill()
        _text(cr, SHORT[comp][0], x0 - 8, top + LANE / 2, 10, colors[comp], 1.0, "end", True, family)
        cr.set_source_rgb(*colors[comp])
        for a, b in charging_spans(model, comp):
            if b < view.start or a > view.end:
                continue
            ax = max(x0, xs(a))
            bx = min(x1, max(xs(b), xs(a) + 3))
            cr.rectangle(ax, top, max(3.0, bx - ax), LANE)
            cr.fill()

    label_y = lane_top + 3 * (LANE + LANE_GAP) - LANE_GAP + 8 + LABELS / 2 - 4
    last_right = -1e9
    for stamp, label, midnight in ticks:
        x = xs(stamp)
        size = 11
        text_width = len(label) * 6.4
        if x - text_width / 2 < max(x0 - 20, last_right + 8) or x + text_width / 2 > width - 2:
            continue
        shown = _text(cr, label, x, label_y, size, fg, 0.9 if midnight else 0.72, "middle",
                      midnight, family)
        last_right = x + shown / 2

    cursor = view.cursor
    if cursor is not None and view.start <= cursor.time <= view.end:
        cx = round(xs(cursor.time)) + 0.5
        cr.set_source_rgba(*fg, 0.55)
        cr.set_line_width(1)
        cr.move_to(cx, y0)
        cr.line_to(cx, y1)
        cr.stroke()
        for comp in SERIES:
            level = cursor.value(comp)
            if level is None:
                continue
            card = CARD_BACKGROUND[view.dark]
            draw_marker(cr, comp, cx, ys(level), 6)
            cr.set_source_rgb(*card)
            cr.fill()
            draw_marker(cr, comp, cx, ys(level), 4.2)
            cr.set_source_rgb(*colors[comp])
            cr.fill()


# --------------------------------------------------------------------- GTK window

def default_reader():
    """The real history, read only when the window runs for real."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    from buds_features import read_history
    return read_history()


def default_exporter(path, content):
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    from buds_features import export_text
    return export_text(path, content)


def default_clearer():
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    from buds_features import clear_history
    return clear_history()


CSS = """
.buds-card-percent { font-size: 28px; font-weight: 700; }
.buds-card-title { font-weight: 600; }
.buds-chip { border-radius: 99px; padding: 1px 10px; font-size: 12px; font-weight: 600;
             background-color: alpha(currentColor, 0.1); }
.buds-chip.charging { color: @success_color; background-color: alpha(@success_color, 0.16); }
.buds-chart:focus-visible { outline: 2px solid @accent_color; outline-offset: -3px; border-radius: 12px; }
.buds-stale { color: @warning_color; }
.buds-swatch { min-width: 30px; min-height: 14px; }
"""


def _load_gtk():
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    return Adw, Gdk, Gio, GLib, Gtk


def make_window_class():
    """Build the GTK classes on first use so importing this file never needs a display."""
    Adw, Gdk, Gio, GLib, Gtk = _load_gtk()

    class Chart(Gtk.DrawingArea):
        def __init__(self):
            super().__init__(accessible_role=Gtk.AccessibleRole.IMG, focusable=True,
                             hexpand=True, content_height=300, vexpand=False)
            self.add_css_class("buds-chart")
            self.view = None
            self.on_cursor = lambda reading: None
            self.set_draw_func(self._draw)
            motion = Gtk.EventControllerMotion()
            motion.connect("motion", self._motion)
            motion.connect("leave", lambda *_: self.set_cursor_reading(None))
            self.add_controller(motion)
            keys = Gtk.EventControllerKey()
            keys.connect("key-pressed", self._key)
            self.add_controller(keys)

        def _draw(self, area, cr, width, height):
            if self.view is None:
                return
            family = self.get_pango_context().get_font_description().get_family() or "Sans"
            self.view.dark = Adw.StyleManager.get_default().get_dark()
            draw_chart(cr, width, height, self.view, family.split(",")[0])

        def _motion(self, _controller, x, _y):
            if self.view is None or not self.view.model.rows:
                return
            when = x_to_time(self.view, x, self.get_width())
            self.set_cursor_reading(nearest_reading(self.view.model, when)
                                    if self.view.start <= when <= self.view.end else None)

        def _key(self, _controller, keyval, _code, _state):
            if self.view is None:
                return False
            rows = rows_in_window(self.view.model, self.view.start, self.view.end)
            if not rows:
                return False
            current = self.view.cursor
            index = rows.index(current) if current in rows else None
            if keyval in (Gdk.KEY_Left, Gdk.KEY_Right):
                step = -1 if keyval == Gdk.KEY_Left else 1
                index = len(rows) - 1 if index is None and step < 0 else \
                    0 if index is None else min(len(rows) - 1, max(0, index + step))
            elif keyval == Gdk.KEY_Home:
                index = 0
            elif keyval == Gdk.KEY_End:
                index = len(rows) - 1
            elif keyval == Gdk.KEY_Escape:
                self.set_cursor_reading(None)
                return True
            else:
                return False
            self.set_cursor_reading(rows[index])
            return True

        def set_cursor_reading(self, reading):
            if self.view is not None and self.view.cursor != reading:
                self.view.cursor = reading
                self.queue_draw()
                self.on_cursor(reading)

        def set_view(self, view):
            keep = self.view.cursor if self.view else None
            self.view = view
            view.cursor = keep if keep in view.model.rows else None
            self.queue_draw()

    class Swatch(Gtk.DrawingArea):
        """Legend sample drawn with the same dash, marker and colour as the chart."""
        def __init__(self, kind):
            super().__init__(content_width=34, content_height=14, valign=Gtk.Align.CENTER)
            self.kind = kind
            self.add_css_class("buds-swatch")
            self.set_draw_func(self._draw)

        def _draw(self, _area, cr, width, height):
            dark = Adw.StyleManager.get_default().get_dark()
            fg, colors = FOREGROUND[dark], PALETTE[dark]
            mid = height / 2
            if self.kind in SERIES:
                cr.set_source_rgb(*colors[self.kind])
                cr.set_line_width(LINE_WIDTH[self.kind])
                cr.set_line_cap(1)
                cr.set_dash(DASHES[self.kind])
                cr.move_to(2, mid)
                cr.line_to(width - 2, mid)
                cr.stroke()
                cr.set_dash([])
                draw_marker(cr, self.kind, width / 2, mid)
                cr.fill()
            elif self.kind == "charging":
                for index, comp in enumerate(COMPONENTS):
                    cr.set_source_rgb(*colors[comp])
                    cr.rectangle(2 + index * 10, mid - 3.5, 8, 7)
                    cr.fill()
            else:   # offline
                cr.set_source_rgba(*fg, 0.06)
                cr.rectangle(1, 1, width - 2, height - 2)
                cr.fill()
                cr.save()
                cr.rectangle(1, 1, width - 2, height - 2)
                cr.clip()
                cr.set_source_rgba(*fg, 0.4)
                cr.set_line_width(1)
                for x in range(-int(height), int(width), 6):
                    cr.move_to(x, height)
                    cr.line_to(x + height, 0)
                cr.stroke()
                cr.restore()

    class HistoryWindow(Adw.ApplicationWindow):
        def __init__(self, application=None, reader=default_reader, clock=time.time, tz=None,
                     exporter=default_exporter, clearer=default_clearer):
            super().__init__(application=application, title=TITLE,
                             default_width=780, default_height=780)
            self.set_size_request(360, 480)
            self.reader, self.clock, self.tz = reader, clock, tz
            self.exporter, self.clearer = exporter, clearer
            self.model = Model([], 0, GAP_SECONDS)
            self.range = DEFAULT_RANGE
            self.loaded = False
            self.busy = False
            self.closed = False
            self.refreshed_at = 0.0
            self.error = None
            self._last_rows = None
            self._last_error = None
            self._last_minute = None
            self._last_stale = None
            self._build()
            self.connect("close-request", self._close)
            self.connect("notify::is-active", self._activated)
            self.timer = GLib.timeout_add_seconds(REFRESH_SECONDS, self._tick)
            self._style = Adw.StyleManager.get_default()
            self._style_id = self._style.connect("notify::dark", lambda *_: self._restyle())
            self.refresh()

        # -- layout
        def _build(self):
            self.window_title = Adw.WindowTitle(title="Buds4 Pro battery", subtitle="Loading…")
            header = Adw.HeaderBar(title_widget=self.window_title)
            self.refresh_button = Gtk.Button(icon_name="view-refresh-symbolic",
                                             tooltip_text="Refresh now (Ctrl+R)")
            self.refresh_button.update_property([Gtk.AccessibleProperty.LABEL], ["Refresh history"])
            self.refresh_button.connect("clicked", lambda *_: self.refresh())
            header.pack_end(self.refresh_button)

            self.export_button = Gtk.Button(icon_name="document-save-symbolic",
                                            tooltip_text="Export battery history (CSV or JSON)")
            self.export_button.update_property([Gtk.AccessibleProperty.LABEL], ["Export history"])
            self.export_button.connect("clicked", lambda *_: self._prompt_export())
            self.export_button.set_sensitive(False)
            header.pack_start(self.export_button)

            self.clear_button = Gtk.Button(icon_name="user-trash-symbolic",
                                           tooltip_text="Clear battery history")
            self.clear_button.update_property([Gtk.AccessibleProperty.LABEL], ["Clear history"])
            self.clear_button.connect("clicked", lambda *_: self._confirm_clear())
            self.clear_button.set_sensitive(False)
            header.pack_start(self.clear_button)

            self.banner = Adw.Banner(title="", revealed=False)
            self.toast_overlay = Adw.ToastOverlay()
            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(header)
            toolbar.add_top_bar(self.banner)

            self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE,
                                   transition_duration=220)
            self.stack.add_named(self._loading_page(), "loading")
            self.stack.add_named(self._empty_page(), "empty")
            self.stack.add_named(self._content_page(), "content")
            toolbar.set_content(self.stack)
            self.toast_overlay.set_child(toolbar)
            self.set_content(self.toast_overlay)

            controller = Gtk.ShortcutController()
            for trigger in ("<Control>r", "F5"):
                controller.add_shortcut(Gtk.Shortcut.new(
                    Gtk.ShortcutTrigger.parse_string(trigger),
                    Gtk.CallbackAction.new(lambda *_: self.refresh() or True)))
            controller.add_shortcut(Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string("<Control>w"),
                Gtk.CallbackAction.new(lambda *_: self.close() or True)))
            self.add_controller(controller)

            provider = Gtk.CssProvider()
            if hasattr(provider, "load_from_string"):
                provider.load_from_string(CSS)
            else:
                provider.load_from_data(CSS.encode())
            Gtk.StyleContext.add_provider_for_display(
                self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        def _loading_page(self):
            page = Adw.StatusPage(title="Reading battery history…")
            page.set_child(Gtk.Spinner(spinning=True, width_request=32, height_request=32,
                                       halign=Gtk.Align.CENTER))
            return page

        def _art(self, width=234, height=117):
            if str(HERE) not in sys.path:
                sys.path.insert(0, str(HERE))
            import device_art
            own = device_art.picture("buds", GLib.get_user_data_dir())
            if own is None:
                return None
            try:
                picture = Gtk.Picture.new_for_paintable(Gdk.Texture.new_from_filename(str(own)))
            except GLib.Error:
                return None
            picture.set_content_fit(Gtk.ContentFit.CONTAIN)
            picture.set_size_request(width, height)
            picture.set_halign(Gtk.Align.CENTER)
            picture.set_can_shrink(True)
            picture.update_property([Gtk.AccessibleProperty.LABEL], ["Galaxy Buds4 Pro earbuds"])
            return picture

        def _empty_page(self):
            self.empty = Adw.StatusPage(title="No battery history yet",
                                        description="Connect your Galaxy Buds4 Pro. Readings appear "
                                                    "here after the Buds report their battery.")
            art = self._art()
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, halign=Gtk.Align.CENTER)
            if art:
                box.append(art)
            self.retry_button = Gtk.Button(label="Check again", halign=Gtk.Align.CENTER,
                                           css_classes=["pill"])
            self.retry_button.connect("clicked", lambda *_: self.refresh())
            box.append(self.retry_button)
            self.empty.set_child(box)
            return self.empty

        def _content_page(self):
            outer = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            clamp = Adw.Clamp(maximum_size=860, tightening_threshold=620)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14,
                          margin_top=14, margin_bottom=18, margin_start=14, margin_end=14)
            clamp.set_child(box)
            outer.set_child(clamp)

            head_row = Gtk.Box(spacing=12, valign=Gtk.Align.CENTER)
            self.header_art = self._art(96, 48)
            if self.header_art:
                head_row.append(self.header_art)
            self.status_label = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["heading"])
            head_row.append(self.status_label)
            box.append(head_row)

            self.cards = {}
            # Full width above the per-ear cards, and only while it is the newest source.
            box.append(self._card(COMBINED))
            self.card_flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                                         min_children_per_line=1, max_children_per_line=3,
                                         column_spacing=12, row_spacing=12)
            for comp in COMPONENTS:
                self.card_flow.append(self._card(comp))
            box.append(self.card_flow)

            panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["card"])
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10,
                            margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
            panel.append(inner)

            head = Gtk.Box(spacing=10)
            self.range_label = Gtk.Label(xalign=0, hexpand=True, wrap=True, css_classes=["dim-label"])
            head.append(self.range_label)
            toggles = Gtk.Box(css_classes=["linked"], valign=Gtk.Align.CENTER)
            first = None
            for label, seconds, words in RANGES:
                button = Gtk.ToggleButton(label=label, active=seconds == self.range)
                button.update_property([Gtk.AccessibleProperty.LABEL], [f"Show the {words}"])
                if first is None:
                    first = button
                else:
                    button.set_group(first)
                button.connect("toggled", self._range_toggled, seconds)
                toggles.append(button)
            head.append(toggles)
            inner.append(head)

            self.chart = Chart()
            self.chart.on_cursor = self._cursor
            inner.append(self.chart)

            self.readout = Gtk.Label(xalign=0, wrap=True, css_classes=["numeric"], selectable=False)
            inner.append(self.readout)

            self.swatches = []
            legend = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, min_children_per_line=1,
                                 max_children_per_line=6, column_spacing=14, row_spacing=4,
                                 homogeneous=False)
            self.legend_items = {}
            for kind, text in (("left", "Left earbud"), ("right", "Right earbud"), ("case", "Case"),
                               ("buds", "Buds, one combined level"),
                               ("charging", "Charging (bars below)"),
                               ("offline", "No readings from the Buds")):
                item = Gtk.Box(spacing=7)
                swatch = Swatch(kind)
                self.swatches.append(swatch)
                item.append(swatch)
                item.append(Gtk.Label(label=text, css_classes=["caption"]))
                legend.append(item)
                self.legend_items[kind] = item
            self.legend_items["buds"].set_tooltip_text(
                "Bluetooth reported a single level for the Buds. It is not a left or right "
                "level and has no charging state. Dotted lines mark where the source changes.")
            inner.append(legend)
            self.legend = legend
            box.append(panel)

            self.note = Gtk.Label(xalign=0, wrap=True, css_classes=["caption", "dim-label"])
            box.append(self.note)
            return outer

        def _card(self, comp):
            frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, css_classes=["card"])
            body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin_top=12,
                           margin_bottom=12, margin_start=14, margin_end=14)
            frame.append(body)
            title = Gtk.Label(label=NAMES[comp], xalign=0, css_classes=["buds-card-title"])
            percent = Gtk.Label(label="—", xalign=0, css_classes=["buds-card-percent", "numeric"])
            level = Gtk.LevelBar(min_value=0, max_value=100, value=0)
            chip = Gtk.Label(xalign=0, halign=Gtk.Align.START, css_classes=["buds-chip"])
            seen = Gtk.Label(xalign=0, wrap=True, max_width_chars=24, width_chars=18,
                             css_classes=["caption", "dim-label"])
            for widget in (title, percent, level, chip, seen):
                body.append(widget)
            self.cards[comp] = dict(frame=frame, percent=percent, level=level, chip=chip, seen=seen)
            if comp == COMBINED:
                frame.set_tooltip_text("One battery level reported over Bluetooth for the Buds. "
                                       "It isn’t split into left and right, and charging isn’t reported.")
            return frame

        def _toast(self, text):
            self.toast_overlay.add_toast(Adw.Toast.new(text))

        def _export_to_path(self, path):
            target = Path(path)
            if target.suffix.lower() == ".json":
                payload = format_json(self.model, self.tz)
            else:
                payload = format_csv(self.model, self.tz)
            if self.exporter(target, payload):
                self._toast(f"Exported to {target.name}")
                return True
            self._toast("Couldn’t export battery history.")
            return False

        def _make_export_dialog(self):
            dialog = Gtk.FileDialog(title="Export battery history",
                                    initial_name="buds4-pro-battery-history.csv")
            csv_filter = Gtk.FileFilter()
            csv_filter.set_name("CSV (*.csv)")
            csv_filter.add_pattern("*.csv")
            json_filter = Gtk.FileFilter()
            json_filter.set_name("JSON (*.json)")
            json_filter.add_pattern("*.json")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(csv_filter)
            filters.append(json_filter)
            dialog.set_filters(filters)
            dialog.set_default_filter(csv_filter)
            return dialog

        def _prompt_export(self):
            if not self.loaded or not self.model.rows:
                return
            dialog = self._make_export_dialog()

            def done(dlg, result):
                try:
                    file = dlg.save_finish(result)
                except GLib.Error:
                    return
                if file is not None and file.get_path():
                    self._export_to_path(file.get_path())

            dialog.save(self, None, done)

        def _clear_confirmed(self):
            if self.clearer():
                self._last_rows = []
                self.model = Model([], 0, GAP_SECONDS)
                self._render()
                self.refresh()
                self._toast("Battery history cleared.")
                return True
            self._toast("Couldn’t clear battery history.")
            return False

        def _confirm_clear(self):
            if not self.loaded or not self.model.rows:
                return
            dialog = Adw.AlertDialog.new(
                "Clear battery history?",
                "Removes all saved Buds4 Pro battery readings from this laptop. "
                "Export first if you want to keep a copy.",
            )
            dialog.add_response("cancel", "Cancel")
            dialog.add_response("export", "Export first")
            dialog.add_response("clear", "Clear")
            dialog.set_response_appearance("clear", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_default_response("cancel")
            dialog.set_close_response("cancel")

            def responded(_dlg, response):
                if response == "export":
                    self._prompt_export()
                elif response == "clear":
                    self._clear_confirmed()

            dialog.connect("response", responded)
            dialog.present(self)

        # -- behaviour
        def _range_toggled(self, button, seconds):
            if button.get_active():
                self.range = seconds
                self._render()

        def _activated(self, *_):
            if self.is_active() and self.clock() - self.refreshed_at > 3:
                self.refresh()

        def _tick(self):
            if self.closed:
                return False
            self.refresh()
            return True

        def _close(self, *_):
            self.closed = True
            if self.timer:
                GLib.source_remove(self.timer)
                self.timer = 0
            if self._style_id:
                self._style.disconnect(self._style_id)
                self._style_id = 0
            return False

        def refresh(self, sync=False):
            """Read the history. Off the main thread unless ``sync`` (tests)."""
            if self.busy or self.closed:
                return
            self.busy = True
            if sync:
                self._finish(*self._read())
                return
            threading.Thread(target=lambda: GLib.idle_add(self._finish, *self._read()),
                             daemon=True).start()

        def _read(self):
            try:
                return self.reader(), None
            except ImportError:
                return None, "the history reader is not available"
            except Exception as exc:                     # noqa: BLE001 - shown to the user
                return None, f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__

        def _finish(self, rows, error):
            self.busy = False
            if self.closed:
                return False
            now = self.clock()
            self.refreshed_at = now
            self.error = error
            minute = int(now // 60)
            if error is None:
                unchanged = (self.loaded and self._last_error is None
                             and rows is not self._last_rows and rows == self._last_rows)
                if unchanged:
                    _, _, stale = stale_state(self.model, now)
                    if minute == self._last_minute and stale == self._last_stale:
                        return False
                else:
                    self.model = build_model(rows, now)
                    self._last_rows = rows
                self.loaded = True
            _, _, self._last_stale = stale_state(self.model, now)
            self._last_error = error
            self._last_minute = minute
            self._render()
            return False

        def _render(self):
            now = self.clock()
            model = self.model
            if self.error:
                self.banner.set_title(
                    "Couldn’t read the battery history"
                    + (" — showing the last readings loaded." if self.loaded else ".")
                    + f" ({self.error})")
                self.banner.set_revealed(True)
            else:
                self.banner.set_revealed(False)

            if not self.loaded:
                self.export_button.set_sensitive(False)
                self.clear_button.set_sensitive(False)
                if self.error:
                    self.empty.set_title("Battery history unavailable")
                    self.empty.set_description("The Buds history couldn’t be read. "
                                               "This window will keep trying.")
                    self.window_title.set_subtitle("Unavailable")
                self.stack.set_visible_child_name("empty" if self.error else "loading")
                return
            if not model.rows:
                self.export_button.set_sensitive(False)
                self.clear_button.set_sensitive(False)
                self.empty.set_title("No battery history yet")
                self.empty.set_description("Connect your Galaxy Buds4 Pro. Readings appear here after "
                                           "the Buds report their battery.")
                self.window_title.set_subtitle("No readings yet")
                self.stack.set_visible_child_name("empty")
                return
            self.export_button.set_sensitive(True)
            self.clear_button.set_sensitive(True)
            self.stack.set_visible_child_name("content")

            newest, ended, stale = stale_state(model, now)
            if newest is None:
                text = "The Buds have not reported any battery level."
            elif ended is not None:
                text = (f"Disconnected {format_age(now - ended.time)}. "
                        f"Last reading {format_stamp(newest.time, now, self.tz)}.")
            elif stale:
                text = (f"No reading for {format_age(now - newest.time).replace(' ago', '')}. "
                        f"Last reading {format_stamp(newest.time, now, self.tz)}.")
            else:
                text = (f"Latest reading {format_stamp(newest.time, now, self.tz)} "
                        f"({format_age(now - newest.time)})")
            combined = newest is not None and source(newest) == "combined"
            if combined:
                text = text.rstrip(".") + ". Only a combined Buds level was reported, not left and right."
            self.status_label.set_label(text)
            self.status_label.set_css_classes(["heading", "buds-stale"] if stale else ["heading"])
            self.window_title.set_subtitle(
                "No current reading" if stale else f"Updated {format_age(now - newest.time)}")

            for comp in SERIES:
                self._fill_card(comp, component_status(model, comp, now), now)
            self.cards[COMBINED]["frame"].set_visible(combined)

            end = now
            start = end - self.range
            self.chart.set_view(ChartView(model, start, end, tz=self.tz))
            words = next(w for _, s, w in RANGES if s == self.range)
            self.range_label.set_label(f"{format_full(start, self.tz)} – {format_full(end, self.tz)}")
            in_view = rows_in_window(model, start, end)
            any_combined = any(r.buds is not None for r in in_view)
            self.legend_items["buds"].get_parent().set_visible(any_combined)
            shown = ((COMBINED,) if combined or any_combined else ()) + COMPONENTS
            summary = (f"Battery history for the {words}: {len(in_view)} readings. "
                       + "; ".join(self._card_summary(c, component_status(model, c, now), now)
                                   for c in shown))
            self.chart.update_property([Gtk.AccessibleProperty.LABEL,
                                        Gtk.AccessibleProperty.DESCRIPTION],
                                       [f"Battery history chart, {words}", summary])
            self._cursor(self.chart.view.cursor)
            skipped = model.skipped
            self.note.set_label(
                f"{skipped} history entr{'y' if skipped == 1 else 'ies'} couldn’t be read and "
                f"{'was' if skipped == 1 else 'were'} left out." if skipped else "")
            self.note.set_visible(bool(skipped))
            self._restyle()

        def _card_summary(self, comp, st, now):
            if st["current"] is not None:
                return (f"{SHORT[comp]} {st['current']}%" + (", charging" if st["charging"] else ""))
            if st["seen"] is not None:
                return (f"{SHORT[comp]} no current reading, last {st['seen_level']}% "
                        f"{format_age(now - st['seen'].time)}")
            return f"{SHORT[comp]} no reading recorded"

        def _fill_card(self, comp, st, now):
            card = self.cards[comp]
            current, seen = st["current"], st["seen"]
            card["percent"].set_label(f"{current}%" if current is not None else "—")
            card["level"].set_value(current if current is not None else 0)
            card["level"].set_opacity(1.0 if current is not None else 0.35)
            chip = card["chip"]
            if current is not None and comp == COMBINED:
                chip.set_label("Charging not reported")
                chip.set_css_classes(["buds-chip"])
            elif current is not None:
                chip.set_label("Charging" if st["charging"] else "Not charging")
                chip.set_css_classes(["buds-chip", "charging"] if st["charging"] else ["buds-chip"])
            else:
                chip.set_label("No current reading")
                chip.set_css_classes(["buds-chip"])
            if seen is None:
                card["seen"].set_label("No reading recorded yet")
            elif current is not None:
                card["seen"].set_label(f"{format_stamp(seen.time, now, self.tz)} · "
                                       f"{format_age(now - seen.time)}")
            else:
                card["seen"].set_label(
                    f"Last reading {st['seen_level']}%{' while charging' if st['seen_charging'] else ''}"
                    f", {format_stamp(seen.time, now, self.tz)} ({format_age(now - seen.time)})")
            label = f"{NAMES[comp]}: " + self._card_summary(comp, st, now).split(" ", 1)[1]
            card["frame"].update_property([Gtk.AccessibleProperty.LABEL], [label])

        def _cursor(self, reading):
            if reading is None:
                newest = latest_with_data(self.model)
                self.readout.set_label(
                    "Hover or use the arrow keys on the chart to read a point."
                    if newest else "")
                self.readout.set_opacity(0.7)
            else:
                self.readout.set_label(describe_reading(reading, tz=self.tz))
                self.readout.set_opacity(1.0)

        def _restyle(self):
            self.chart.queue_draw()
            for swatch in self.swatches:
                swatch.queue_draw()

    return HistoryWindow


def main(argv=None):
    Adw, _Gdk, _Gio, GLib, Gtk = _load_gtk()
    window_class = make_window_class()
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(TITLE)
    app = Adw.Application(application_id=APP_ID)

    def activate(application):
        window = application.get_active_window() or window_class(application)
        window.present()

    app.connect("activate", activate)
    return app.run(sys.argv if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
