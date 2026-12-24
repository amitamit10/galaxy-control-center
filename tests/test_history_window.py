# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for the battery history window.

Everything here uses generated readings. The data, drawing and formatting tests need no
display. The window tests open real GTK windows, so they run only when
BUDS_HISTORY_GUI_TESTS=1 and a display exists. Use a throwaway one, for example
``xvfb-run -a dbus-run-session -- env BUDS_HISTORY_GUI_TESTS=1 \
/usr/bin/python3 -B -m unittest discover -s tests -v``.
"""
import base64
import os
import subprocess
import sys
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import cairo

ROOT = Path(__file__).resolve().parents[1] / "galaxy-buds@seuil.local"
sys.path.insert(0, str(ROOT))
import buds_history as bh

UTC = timezone.utc
NOW = datetime(2026, 12, 15, 14, 32, tzinfo=UTC).timestamp()
LEFT, RIGHT, CASE = 0x10, 0x04, 0x01


def row(time, left=None, right=None, case=None, charging=0, buds=None):
    data = {"time": time, "left": left, "right": right, "case": case, "charging": charging}
    if buds is not None:
        data["budsBattery"] = buds
    return data


def series(start, end, step=60, **values):
    """Evenly spaced readings; each keyword is a constant or a function of the time."""
    rows, t = [], start
    while t <= end:
        rows.append(row(t, **{k: (v(t) if callable(v) else v) for k, v in values.items()}))
        t += step
    return rows


class Normalising(unittest.TestCase):
    def test_empty_and_unusable_input_is_empty_not_an_error(self):
        for given in (None, [], (), iter(()), 42, object()):
            model = bh.build_model(given, NOW)
            self.assertEqual(model.rows, [], given)

    def test_rows_are_sorted_and_duplicate_times_keep_the_later_row(self):
        model = bh.build_model([row(300, 50), row(100, 10), row(200, 20), row(200, 25)], NOW)
        self.assertEqual([(r.time, r.left) for r in model.rows], [(100, 10), (200, 25), (300, 50)])

    def test_bad_rows_are_skipped_and_counted_never_repaired(self):
        bad = ["text", None, 5, {"left": 50}, {"time": None}, {"time": "100"}, {"time": True},
               {"time": float("nan")}, {"time": float("inf")}, {"time": -5}, {"time": 0},
               row(NOW + 2 * 3600, 50)]                                   # two hours in the future
        model = bh.build_model(bad + [row(NOW - 60, 80)], NOW)
        self.assertEqual([r.left for r in model.rows], [80])
        self.assertEqual(model.skipped, len(bad))

    def test_clock_skew_within_five_minutes_is_tolerated(self):
        self.assertEqual(len(bh.build_model([row(NOW + 200, 50)], NOW).rows), 1)

    def test_invalid_percentages_become_no_reading_and_are_counted(self):
        model = bh.build_model([row(100, left=101, right=-1, case=55.5),
                                row(200, left=True, right="80", case=[]),
                                row(300, left=100, right=0, case=40.0)], NOW)
        self.assertEqual([(r.left, r.right, r.case) for r in model.rows],
                         [(None, None, None), (None, None, None), (100, 0, 40)])
        self.assertEqual(model.skipped, 2)

    def test_zero_percent_is_a_real_reading(self):
        reading = bh.build_model([row(100, left=0)], NOW).rows[0]
        self.assertEqual(reading.left, 0)
        self.assertTrue(reading.has_data())

    def test_row_with_no_levels_is_kept_but_has_no_data(self):
        model = bh.build_model([row(100, charging=LEFT)], NOW)
        self.assertEqual(len(model.rows), 1)
        self.assertFalse(model.rows[0].has_data())
        self.assertFalse(model.rows[0].is_charging("left"))   # no level, so no charging claim

    def test_charging_bitmask_decoding(self):
        reading = bh.build_model([row(100, 50, 60, 70, LEFT | CASE | 0x40)], NOW).rows[0]
        self.assertEqual([c for c in bh.COMPONENTS if reading.is_charging(c)], ["left", "case"])
        only_right = bh.build_model([row(100, 50, 60, 70, RIGHT)], NOW).rows[0]
        self.assertEqual([c for c in bh.COMPONENTS if only_right.is_charging(c)], ["right"])

    def test_invalid_charging_values_mean_not_charging(self):
        for value in (None, "16", True, -1, 1.5):
            reading = bh.build_model([row(100, 50, 50, 50, value)], NOW).rows[0]
            self.assertFalse(any(reading.is_charging(c) for c in bh.COMPONENTS), value)

    def test_extra_keys_are_ignored(self):
        data = row(100, 50)
        data.update(address="AA:BB", note="x")
        self.assertEqual(bh.build_model([data], NOW).rows[0].left, 50)

    def test_input_is_not_modified(self):
        rows = [row(300, 1), row(100, 2)]
        copy = [dict(r) for r in rows]
        bh.build_model(rows, NOW)
        self.assertEqual(rows, copy)


class GapsAndStatus(unittest.TestCase):
    def test_silence_longer_than_the_backend_heartbeat_counts_as_offline(self):
        self.assertGreater(bh.GAP_SECONDS, 3600)            # the backend logs at least hourly
        self.assertEqual(bh.build_model([row(100, 5)], NOW).threshold, bh.GAP_SECONDS)
        self.assertEqual(bh.build_model([], NOW).threshold, bh.GAP_SECONDS)

    def test_hourly_heartbeats_are_not_gaps(self):
        rows = series(NOW - 86400, NOW - 600, 3600, left=50)       # a steady battery, hourly rows
        model = self.model(rows)
        self.assertEqual(len(bh.segments(model, "left")), 1)
        self.assertEqual(bh.offline_spans(model, NOW - 86400, NOW), [])

    def model(self, rows):
        return bh.build_model(rows, NOW)

    def test_series_break_at_missing_values_and_at_silence(self):
        hour = 3600
        rows = (series(NOW - 6 * hour, NOW - 5 * hour, 300, left=50, right=40)
                + series(NOW - 5 * hour + 300, NOW - 4 * hour, 300, left=49, right=None)  # right missing
                + series(NOW - 600, NOW, 300, left=48, right=38))             # long silence before
        model = self.model(rows)
        left = bh.segments(model, "left")
        self.assertEqual(len(left), 2)                       # only the silence splits left
        self.assertEqual(left[0][0][0], NOW - 6 * hour)
        self.assertEqual(left[1][0][0], NOW - 600)
        right = bh.segments(model, "right")
        self.assertEqual(len(right), 2)
        self.assertEqual(right[0][-1][0], NOW - 5 * hour)
        self.assertEqual(bh.segments(model, "case"), [])

    def test_charging_spans_end_at_the_reading_that_stopped_charging(self):
        rows = [row(1000, 50, 50, 50, 0), row(1060, 51, 50, 50, LEFT), row(1120, 52, 50, 50, LEFT),
                row(1180, 53, 50, 50, 0), row(1240, 54, 50, 50, LEFT)]
        model = self.model(rows)
        self.assertEqual(bh.charging_spans(model, "left"), [(1060, 1180), (1240, 1240)])
        self.assertEqual(bh.charging_spans(model, "right"), [])

    def test_charging_span_does_not_bridge_a_silence(self):
        rows = series(1000, 1600, 60, left=50, charging=LEFT) + [row(1600 + 3 * 3600, 90)]
        self.assertEqual(bh.charging_spans(self.model(rows), "left"), [(1000, 1600)])

    def test_offline_spans(self):
        h = 3600
        rows = (series(NOW - 10 * h, NOW - 9 * h, 300, left=50)
                + series(NOW - 5 * h, NOW - 4 * h, 300, left=50)
                + [row(NOW - 3 * h)])                         # a row with no levels is not "online"
        model = self.model(rows)
        spans = bh.offline_spans(model, NOW - 12 * h, NOW)
        # The empty row is the disconnect: offline from then on, not from the last reading.
        self.assertEqual(spans, [(NOW - 9 * h, NOW - 5 * h), (NOW - 3 * h, NOW)])
        clipped = bh.offline_spans(model, NOW - 6 * h, NOW - 4.5 * h)
        self.assertEqual(clipped, [(NOW - 6 * h, NOW - 5 * h)])

    def test_short_disconnect_marker_is_offline_until_the_next_reading(self):
        # Ten minutes in the closed case: shorter than the gap threshold, still offline.
        rows = [row(1000, 50), row(1300, 49), row(1310), row(1910, 60, 60, 80)]
        self.assertEqual(bh.offline_spans(self.model(rows), 0, 2000), [(1310, 1910)])
        # Repeated empty rows keep the first disconnect time.
        rows = [row(1000, 50), row(1310), row(1400), row(1910, 60)]
        self.assertEqual(bh.offline_spans(self.model(rows), 0, 2000), [(1310, 1910)])

    def test_charging_on_both_sides_of_a_long_silence_is_two_bars(self):
        # Charging when the Buds went quiet overnight, charging again the next morning:
        # the night itself is "no readings", never a charging bar.
        night = 10 * 3600
        rows = (series(1000, 1600, 60, left=50, charging=LEFT)
                + series(1600 + night, 2200 + night, 60, left=90, charging=LEFT))
        model = self.model(rows)
        self.assertEqual(bh.charging_spans(model, "left"), [(1000, 1600), (1600 + night, 2200 + night)])
        self.assertEqual(bh.offline_spans(model, 0, 2200 + night), [(1600, 1600 + night)])
        # A gap inside the threshold still reads as one charge.
        rows = [row(1000, 50, charging=LEFT), row(1000 + 3600, 70, charging=LEFT)]
        self.assertEqual(bh.charging_spans(self.model(rows), "left"), [(1000, 4600)])

    def test_no_offline_band_before_recording_started_or_while_up_to_date(self):
        model = self.model(series(NOW - 3600, NOW - 30, 300, left=50))
        self.assertEqual(bh.offline_spans(model, NOW - 86400, NOW), [])
        self.assertEqual(bh.offline_spans(self.model([]), NOW - 86400, NOW), [])

    def test_component_status_fresh(self):
        model = self.model([row(NOW - 3600, 80, 80, 90), row(NOW - 60, 70, None, 91, LEFT | CASE)])
        left = bh.component_status(model, "left", NOW)
        self.assertEqual((left["current"], left["charging"]), (70, True))
        right = bh.component_status(model, "right", NOW)
        self.assertIsNone(right["current"])
        self.assertEqual(right["seen"].time, NOW - 3600)
        self.assertEqual(right["seen_level"], 80)
        self.assertFalse(right["charging"])
        case = bh.component_status(model, "case", NOW)
        self.assertEqual((case["current"], case["charging"]), (91, True))

    def test_component_status_stale_never_reports_old_levels_as_current(self):
        model = self.model([row(NOW - 5 * 3600, 70, 70, 70, RIGHT)])
        for comp in bh.COMPONENTS:
            status = bh.component_status(model, comp, NOW)
            self.assertIsNone(status["current"])
            self.assertFalse(status["charging"])
            self.assertEqual(status["seen_level"], 70)
        self.assertTrue(bh.component_status(model, "right", NOW)["seen_charging"])

    def test_component_status_nothing_recorded(self):
        status = bh.component_status(self.model([]), "left", NOW)
        self.assertEqual((status["current"], status["seen"]), (None, None))

    def test_nearest_reading(self):
        model = self.model([row(100, 1), row(200, 2), row(400, 3)])
        self.assertEqual(bh.nearest_reading(model, 0).left, 1)
        self.assertEqual(bh.nearest_reading(model, 149).left, 1)
        self.assertEqual(bh.nearest_reading(model, 151).left, 2)
        self.assertEqual(bh.nearest_reading(model, 1e9).left, 3)
        self.assertIsNone(bh.nearest_reading(self.model([]), 5))


class CombinedLevel(unittest.TestCase):
    """budsBattery: one Bluetooth level for both earbuds, logged when no per-ear levels arrive."""

    def model(self, rows):
        return bh.build_model(rows, NOW)

    def test_combined_level_is_read_as_its_own_value(self):
        reading = self.model([row(100, buds=64)]).rows[0]
        self.assertEqual((reading.left, reading.right, reading.case, reading.buds), (None, None, None, 64))
        self.assertTrue(reading.has_data())
        self.assertEqual(bh.source(reading), "combined")
        with_case = self.model([row(100, case=80, buds=0)]).rows[0]
        self.assertEqual((with_case.case, with_case.buds), (80, 0))
        self.assertEqual(self.model([]).skipped, 0)

    def test_rows_without_budsbattery_are_unchanged(self):
        reading = self.model([row(100, 50, 60, 70, LEFT)]).rows[0]
        self.assertIsNone(reading.buds)
        self.assertEqual(bh.source(reading), "earbuds")
        self.assertIsNone(bh.source(self.model([row(100, case=40)]).rows[0]))
        self.assertEqual(self.model([dict(row(100, 50), budsBattery=None)]).skipped, 0)

    def test_combined_level_never_sits_beside_per_ear_levels(self):
        model = self.model([row(100, left=50, buds=70), row(200, right=40, buds=70)])
        self.assertEqual([(r.left, r.right, r.buds) for r in model.rows],
                         [(50, None, None), (None, 40, None)])
        self.assertEqual(model.skipped, 2)

    def test_invalid_combined_levels_are_dropped_and_counted(self):
        for bad in (101, -1, 55.5, "70", True, [], float("nan")):
            model = self.model([dict(row(100), budsBattery=bad)])
            self.assertIsNone(model.rows[0].buds, bad)
            self.assertEqual(model.skipped, 1, bad)
        self.assertEqual(self.model([row(100, buds=70.0)]).rows[0].buds, 70)

    def test_combined_level_never_has_a_charging_state(self):
        reading = self.model([row(100, case=50, charging=0xFF, buds=70)]).rows[0]
        self.assertFalse(reading.is_charging("buds"))
        self.assertFalse(reading.is_charging("left") or reading.is_charging("right"))
        self.assertTrue(reading.is_charging("case"))           # the case level is real
        model = self.model(series(NOW - 3600, NOW - 60, 60, charging=LEFT | RIGHT, buds=70))
        for comp in ("left", "right", "case"):
            self.assertEqual(bh.charging_spans(model, comp), [])
        status = bh.component_status(model, "buds", NOW)
        self.assertEqual((status["current"], status["charging"], status["seen_charging"]), (70, False, False))

    def test_status_never_presents_an_old_combined_level_as_current(self):
        fresh = self.model([row(NOW - 60, buds=55)])
        self.assertEqual(bh.component_status(fresh, "buds", NOW)["current"], 55)
        for comp in ("left", "right"):
            self.assertIsNone(bh.component_status(fresh, comp, NOW)["current"])
        stale = self.model([row(NOW - 5 * 3600, buds=55)])
        self.assertIsNone(bh.component_status(stale, "buds", NOW)["current"])
        self.assertEqual(bh.component_status(stale, "buds", NOW)["seen_level"], 55)
        # Per-ear levels arriving again end the combined level's "current" at once.
        switched = self.model([row(NOW - 600, buds=55), row(NOW - 60, 60, 61)])
        self.assertIsNone(bh.component_status(switched, "buds", NOW)["current"])
        self.assertEqual(bh.component_status(switched, "left", NOW)["current"], 60)
        # And the other way round: the earbuds' old levels are history, not now.
        back = self.model([row(NOW - 600, 60, 61), row(NOW - 60, buds=58)])
        self.assertIsNone(bh.component_status(back, "left", NOW)["current"])
        self.assertEqual(bh.component_status(back, "left", NOW)["seen_level"], 60)

    def test_switches_split_the_lines_without_counting_as_offline(self):
        rows = (series(1000, 1600, 60, left=80, right=81)
                + series(1660, 2200, 60, buds=79)
                + series(2260, 2800, 60, left=77, right=78))
        model = self.model(rows)
        self.assertEqual([len(run) for run in bh.segments(model, "left")], [11, 10])
        self.assertEqual([(run[0][0], run[-1][0]) for run in bh.segments(model, "buds")], [(1660, 2200)])
        self.assertEqual(bh.offline_spans(model, 0, 2800), [])
        self.assertEqual(bh.source_switches(model, 0, 2800), [1660, 2260])
        self.assertEqual(bh.source_switches(model, 2000, 2800), [2260])        # clipped to the view

    def test_a_gap_or_disconnect_is_not_also_a_switch(self):
        gap = [row(1000, 50, 50), row(1000 + 3 * 3600, buds=60)]
        model = self.model(gap)
        self.assertEqual(bh.source_switches(model, 0, 1e9), [])
        self.assertEqual(bh.offline_spans(model, 0, 1000 + 3 * 3600), [(1000, 1000 + 3 * 3600)])
        off = [row(1000, 50, 50), row(1100), row(1200, buds=60)]
        self.assertEqual(bh.source_switches(self.model(off), 0, 1e9), [])
        self.assertEqual(bh.offline_spans(self.model(off), 0, 1200), [(1100, 1200)])
        case_only = [row(1000, 50, 50), row(1060, case=40), row(1120, 50, 50)]
        self.assertEqual(bh.source_switches(self.model(case_only), 0, 1e9), [])

    def test_combined_only_history_is_online_and_continuous(self):
        model = self.model(series(NOW - 86400, NOW - 60, 3600, buds=70))
        self.assertEqual(len(bh.segments(model, "buds")), 1)
        self.assertEqual(bh.segments(model, "left"), [])
        self.assertEqual(bh.offline_spans(model, NOW - 86400, NOW), [])

    def test_describe_combined_reading(self):
        reading = self.model([row(NOW, case=40, charging=LEFT | CASE, buds=66)]).rows[0]
        text = bh.describe_reading(reading, tz=UTC)
        self.assertEqual(text, "Tue 15 Dec, 14:32: Buds 66% combined (left and right not reported "
                               "separately), Case 40% charging")
        self.assertNotIn("Left", text)
        self.assertNotIn("Buds 66% charging", text)


class Formatting(unittest.TestCase):
    def test_age(self):
        self.assertEqual(bh.format_age(-5), "just now")
        self.assertEqual(bh.format_age(59), "just now")
        self.assertEqual(bh.format_age(60), "1 min ago")
        self.assertEqual(bh.format_age(3600), "1 h ago")
        self.assertEqual(bh.format_age(3600 + 125), "1 h 2 min ago")
        self.assertEqual(bh.format_age(86400), "1 day ago")
        self.assertEqual(bh.format_age(3 * 86400 + 5), "3 days ago")

    def test_stamp_names_the_day_when_it_is_not_today(self):
        def at(days_back, hour=9, minute=5):
            when = datetime(2026, 12, 15 - days_back, hour, minute, tzinfo=UTC).timestamp()
            return bh.format_stamp(when, NOW, UTC)
        self.assertEqual(at(0), "Today 09:05")
        self.assertEqual(at(1), "Yesterday 09:05")
        self.assertEqual(at(3), "Sat 09:05")
        self.assertEqual(at(8), "7 Dec 09:05")

    def test_describe_reading_says_charging_and_missing(self):
        reading = bh.build_model([row(NOW, 80, None, 55, LEFT | CASE)], NOW).rows[0]
        self.assertEqual(bh.describe_reading(reading, tz=UTC),
                         "Tue 15 Dec, 14:32: Left 80% charging, Right no reading, Case 55% charging")

    def test_ticks_align_to_local_clock_and_fit_the_width(self):
        ticks = bh.time_ticks(NOW - 24 * 3600, NOW, 600, UTC)
        stamps = [t for t, _, _ in ticks]
        self.assertTrue(all(datetime.fromtimestamp(t, UTC).minute == 0 for t in stamps))
        gaps = {b - a for a, b in zip(stamps, stamps[1:])}
        self.assertEqual(len(gaps), 1)
        self.assertGreaterEqual(600 * gaps.pop() / 86400, 68)          # labels never crowd
        midnight = [label for _, label, major in ticks if major]
        self.assertEqual(midnight, ["Tue 15"])
        self.assertIn("12:00", [label for _, label, _ in ticks])
        self.assertTrue(all(NOW - 86400 <= t <= NOW for t in stamps))

    def test_ticks_for_a_week_are_days(self):
        ticks = bh.time_ticks(NOW - 7 * 86400, NOW, 640, UTC)
        self.assertEqual([label for _, label, _ in ticks],
                         ["Wed 9", "Thu 10", "Fri 11", "Sat 12", "Sun 13", "Mon 14", "Tue 15"])

    def test_ticks_for_an_hour_are_minutes(self):
        labels = [label for _, label, _ in bh.time_ticks(NOW - 3600, NOW, 600, UTC)]
        self.assertTrue(all(len(label) == 5 and label[2] == ":" for label in labels))
        self.assertGreaterEqual(len(labels), 4)

    def test_degenerate_ticks(self):
        self.assertEqual(bh.time_ticks(10, 10, 500, UTC), [])
        self.assertEqual(bh.time_ticks(10, 5, 500, UTC), [])
        self.assertEqual(bh.time_ticks(0, 10, 0, UTC), [])


class Colours(unittest.TestCase):
    def test_series_stay_visible_against_the_card_in_both_themes(self):
        for dark in (False, True):
            for comp in bh.COMPONENTS:
                ratio = bh.contrast_ratio(bh.PALETTE[dark][comp], bh.CARD_BACKGROUND[dark])
                self.assertGreaterEqual(ratio, 3.0, (dark, comp, ratio))

    def test_text_is_readable_in_both_themes(self):
        for dark in (False, True):
            self.assertGreaterEqual(bh.contrast_ratio(bh.FOREGROUND[dark], bh.CARD_BACKGROUND[dark]), 7)

    def test_series_are_told_apart_without_colour(self):
        self.assertEqual(set(bh.DASHES), set(bh.SERIES))
        self.assertEqual(len({tuple(d) for d in bh.DASHES.values()}), len(bh.SERIES))
        for dark in (False, True):
            self.assertEqual(len(set(bh.PALETTE[dark].values())), len(bh.SERIES))

    def test_combined_level_is_visible_and_distinct_in_both_themes(self):
        for dark in (False, True):
            colors = bh.PALETTE[dark]
            self.assertGreaterEqual(bh.contrast_ratio(colors["buds"], bh.CARD_BACKGROUND[dark]), 3.0)
            for comp in bh.COMPONENTS:       # never mistaken for an earbud or the case
                distance = sum(abs(a - b) for a, b in zip(colors["buds"], colors[comp]))
                self.assertGreater(distance, 0.45, (dark, comp))


def render(model, view_kwargs=None, width=700, height=340, dark=False, span=86400, cursor=None):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height)
    cr = cairo.Context(surface)
    cr.set_source_rgb(*bh.CARD_BACKGROUND[dark])
    cr.paint()
    view = bh.ChartView(model, NOW - span, NOW, dark, cursor, UTC)
    bh.draw_chart(cr, width, height, view)
    surface.flush()
    return surface


def pixel(surface, x, y):
    data = surface.get_data()
    offset = int(y) * surface.get_stride() + int(x) * 4
    b, g, r = data[offset], data[offset + 1], data[offset + 2]
    return r / 255, g / 255, b / 255


def close(a, b, tolerance=0.06):
    return all(abs(x - y) <= tolerance for x, y in zip(a, b))


def blank(surface, dark):
    background = bh.CARD_BACKGROUND[dark]
    return all(close(pixel(surface, x, y), background, 0.004)
               for x in range(0, surface.get_width(), 3) for y in range(0, surface.get_height(), 3))


class Drawing(unittest.TestCase):
    def test_every_data_shape_draws_without_error_in_both_themes(self):
        shapes = {
            "empty": [],
            "one reading": [row(NOW - 60, 50, 50, 50)],
            "all missing": [row(NOW - 60), row(NOW - 30)],
            "full day": series(NOW - 86400, NOW, 300, left=lambda t: 100 - (NOW - t) / 4000,
                               right=70, case=lambda t: 90, charging=LEFT),
            "long history": series(NOW - 30 * 86400, NOW, 600, left=50, right=40, case=30),
            "only old": series(NOW - 40 * 86400, NOW - 39 * 86400, 600, left=50),
            "zero and full": [row(NOW - 120, 0, 100, 0), row(NOW - 60, 100, 0, 100)],
        }
        for dark in (False, True):
            for name, rows in shapes.items():
                for span in (3600, 86400, 7 * 86400):
                    with self.subTest(shape=name, dark=dark, span=span):
                        render(bh.build_model(rows, NOW), dark=dark, span=span)

    def test_tiny_sizes_and_empty_windows_do_nothing(self):
        model = bh.build_model([row(NOW - 60, 50)], NOW)
        for size in ((10, 10), (100, 60), (0, 0)):
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, size[0]), max(1, size[1]))
            bh.draw_chart(cairo.Context(surface), size[0], size[1], bh.ChartView(model, NOW - 5, NOW))
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 700, 340)
        bh.draw_chart(cairo.Context(surface), 700, 340, bh.ChartView(model, NOW, NOW))

    def test_chart_always_has_axes_and_says_when_a_period_has_no_readings(self):
        for dark in (False, True):
            self.assertFalse(blank(render(bh.build_model([], NOW), dark=dark), dark))

    def test_constant_series_is_drawn_at_the_right_height(self):
        rows = series(NOW - 86400, NOW, 300, left=50)
        for dark in (False, True):
            surface = render(bh.build_model(rows, NOW), dark=dark)
            x0, y0, x1, y1 = bh.plot_rect(700, 340)
            y = y1 - bh.INSET - 0.5 * (y1 - y0 - 2 * bh.INSET)
            self.assertTrue(close(pixel(surface, (x0 + x1) / 2, y), bh.PALETTE[dark]["left"], 0.1),
                            pixel(surface, (x0 + x1) / 2, y))
            above = y - 40                         # nothing drawn well away from the line
            self.assertFalse(close(pixel(surface, (x0 + x1) / 2 + 3, above), bh.PALETTE[dark]["left"]))

    def test_higher_level_is_drawn_higher(self):
        x0, y0, x1, y1 = bh.plot_rect(700, 340)
        high = render(bh.build_model(series(NOW - 86400, NOW, 300, left=90), NOW))
        low = render(bh.build_model(series(NOW - 86400, NOW, 300, left=10), NOW))
        column = int((x0 + x1) / 2)

        def line_y(surface):
            return next(y for y in range(int(y0), int(y1))
                        if close(pixel(surface, column, y), bh.PALETTE[False]["left"], 0.1))
        self.assertLess(line_y(high), line_y(low))

    def test_gap_leaves_no_line_and_shows_an_offline_band(self):
        rows = series(NOW - 86400, NOW - 50000, 300, left=50) + series(NOW - 20000, NOW, 300, left=50)
        surface = render(bh.build_model(rows, NOW))
        x0, y0, x1, y1 = bh.plot_rect(700, 340)
        y = y1 - bh.INSET - 0.5 * (y1 - y0 - 2 * bh.INSET)
        middle = x0 + (x1 - x0) * ((NOW - 35000) - (NOW - 86400)) / 86400
        self.assertFalse(close(pixel(surface, middle, y), bh.PALETTE[False]["left"]))
        self.assertTrue(close(pixel(surface, x0 + (x1 - x0) * 0.1, y), bh.PALETTE[False]["left"], 0.1))

    def test_charging_shows_in_its_lane_in_the_component_colour(self):
        rows = (series(NOW - 86400, NOW - 43200, 300, left=50, right=50)
                + series(NOW - 43200 + 300, NOW, 300, left=60, right=50, charging=LEFT))
        surface = render(bh.build_model(rows, NOW))
        x0, y0, x1, y1 = bh.plot_rect(700, 340)
        lane_y = y1 + 8 + bh.LANE / 2
        self.assertTrue(close(pixel(surface, x1 - 40, lane_y), bh.PALETTE[False]["left"], 0.08))
        self.assertFalse(close(pixel(surface, x0 + 40, lane_y), bh.PALETTE[False]["left"], 0.15))
        right_lane = lane_y + bh.LANE + bh.LANE_GAP
        self.assertFalse(close(pixel(surface, x1 - 40, right_lane), bh.PALETTE[False]["right"], 0.15))

    def test_cursor_and_themes_change_the_picture(self):
        model = bh.build_model(series(NOW - 86400, NOW, 300, left=50, right=55, case=60), NOW)
        plain = bytes(render(model).get_data())
        with_cursor = bytes(render(model, cursor=model.rows[100]).get_data())
        dark = bytes(render(model, dark=True).get_data())
        self.assertNotEqual(plain, with_cursor)
        self.assertNotEqual(plain, dark)

    def test_combined_level_is_drawn_as_its_own_series_with_no_charging_lane(self):
        rows = series(NOW - 86400, NOW, 300, buds=50, charging=LEFT | RIGHT | CASE)
        x0, y0, x1, y1 = bh.plot_rect(700, 340)
        y = y1 - bh.INSET - 0.5 * (y1 - y0 - 2 * bh.INSET)
        for dark in (False, True):
            surface = render(bh.build_model(rows, NOW), dark=dark)
            colors = bh.PALETTE[dark]
            found = [pixel(surface, x, y) for x in range(int(x0) + 20, int(x1) - 20)]
            self.assertTrue(any(close(p, colors["buds"], 0.1) for p in found))
            for comp in bh.COMPONENTS:
                self.assertFalse(any(close(p, colors[comp], 0.08) for p in found), comp)
            for index, comp in enumerate(bh.COMPONENTS):
                lane = y1 + 8 + bh.LANE / 2 + index * (bh.LANE + bh.LANE_GAP)
                self.assertFalse(close(pixel(surface, (x0 + x1) / 2, lane), colors[comp], 0.15), comp)

    def test_source_switch_is_marked_and_lines_do_not_join(self):
        span = 86400
        rows = (series(NOW - span, NOW - span / 2, 300, left=50, right=50)
                + series(NOW - span / 2 + 300, NOW, 300, buds=50))
        model = bh.build_model(rows, NOW)
        surface = render(model, span=span)
        x0, y0, x1, y1 = bh.plot_rect(700, 340)
        switch = bh.source_switches(model, NOW - span, NOW)[0]
        sx = round(x0 + (switch - (NOW - span)) / span * (x1 - x0))
        plain = render(bh.build_model(series(NOW - span, NOW, 300, left=50, right=50), NOW), span=span)
        top = range(int(y0) + 12, int(y0) + 60)              # above the lines, below the 100% rule
        differs = sum(not close(pixel(surface, sx, y), pixel(plain, sx, y), 0.1) for y in top)
        self.assertGreater(differs, 10)                       # a dotted line, not a solid band
        self.assertLess(differs, len(top))
        y = y1 - bh.INSET - 0.5 * (y1 - y0 - 2 * bh.INSET)
        right_side = [pixel(surface, x, y) for x in range(sx + 20, int(x1) - 20)]
        self.assertFalse(any(close(p, bh.PALETTE[False]["left"], 0.08) for p in right_side))

    def test_combined_shapes_draw_at_narrow_and_wide_sizes(self):
        shapes = {
            "combined only": series(NOW - 86400, NOW, 600, buds=lambda t: int(100 - (NOW - t) / 2000)),
            "alternating": [row(NOW - 3600 + i * 60, **({"left": 40, "right": 41} if i % 2 else {"buds": 40}))
                            for i in range(60)],
            "combined then gone": [row(NOW - 7200, buds=30), row(NOW - 7000)],
        }
        for dark in (False, True):
            for name, rows in shapes.items():
                for width in (300, 700, 1200):
                    with self.subTest(shape=name, dark=dark, width=width):
                        model = bh.build_model(rows, NOW)
                        render(model, width=width, dark=dark, span=7200, cursor=model.rows[0])

    def test_x_to_time_is_clamped_to_the_plot(self):
        view = bh.ChartView(bh.Model([], 0, 900), 1000, 2000)
        self.assertEqual(bh.x_to_time(view, -50, 700), 1000)
        self.assertEqual(bh.x_to_time(view, 5000, 700), 2000)
        x0, _, x1, _ = bh.plot_rect(700, 0)
        self.assertAlmostEqual(bh.x_to_time(view, (x0 + x1) / 2, 700), 1500)


class BackendContract(unittest.TestCase):
    """The recorder and this window agree, using a temporary log, never the real one."""

    def test_rows_written_by_the_backend_recorder_display_correctly(self):
        try:
            import buds_features
        except ImportError as error:
            self.skipTest(str(error))
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "history.json"
            log = buds_features.History(path)
            start = int(NOW) - 6 * 3600
            log.observe("a", dict(left=90, right=91, case=None, charging=0), start)
            log.observe("a", dict(left=90, right=91, case=None, charging=0), start + 3600)     # heartbeat
            log.observe("a", dict(left=88, right=89, case=70, charging=LEFT), start + 3900)
            log.observe("b", dict(left=None, right=None, case=None, charging=0), start + 4000)  # nothing
            log.observe("b", dict(left=60, right=61, case=70, charging=0), int(NOW) - 100)     # new session
            rows = buds_features.read_history(path)
        model = bh.build_model(rows, NOW)
        self.assertEqual(model.skipped, 0)
        self.assertEqual([r.left for r in model.rows], [90, 90, 88, 60])
        self.assertEqual(len(bh.segments(model, "left")), 2)                 # offline in between
        self.assertEqual(bh.segments(model, "case")[0][0], (start + 3900, 70))
        self.assertEqual(bh.charging_spans(model, "left"), [(start + 3900, start + 3900)])   # no claim across the silence
        self.assertEqual(bh.component_status(model, "case", NOW)["current"], 70)


class Importing(unittest.TestCase):
    def test_import_needs_neither_a_display_nor_the_backend(self):
        env = {k: v for k, v in os.environ.items()
               if k not in ("DISPLAY", "WAYLAND_DISPLAY", "DBUS_SESSION_BUS_ADDRESS")}
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import buds_history as b; "
                "print('buds_features' in sys.modules, 'gi.repository.Gtk' in sys.modules)")
        out = subprocess.run([sys.executable, "-B", "-I", "-c", code, str(ROOT)], env=env,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["False", "False"])

    def test_default_reader_asks_the_backend_each_time(self):
        calls = []
        fake = types.ModuleType("buds_features")
        fake.read_history = lambda: calls.append(1) or [row(100, 50)]
        with mock.patch.dict(sys.modules, {"buds_features": fake}):
            self.assertEqual(bh.default_reader(), [row(100, 50)])
            bh.default_reader()
        self.assertEqual(len(calls), 2)

    def test_missing_backend_is_an_import_error_the_window_can_show(self):
        with mock.patch.dict(sys.modules, {"buds_features": None}):
            with self.assertRaises(ImportError):
                bh.default_reader()

    def test_window_files_are_read_only(self):
        source = (ROOT / "buds_history.py").read_text()
        for forbidden in ("open(", "write_text", "write_bytes", "unlink", "subprocess", "dbus",
                          "urllib", "socket"):
            self.assertNotIn(forbidden, source, forbidden)

    def test_uses_buds4_pro_branding_without_buds2(self):
        self.assertEqual(bh.APP_ID, "local.seuil.BudsHistory")
        self.assertEqual(bh.TITLE, "Buds4 Pro battery history")
        self.assertNotIn("Buds2", (ROOT / "buds_history.py").read_text())


GUI = os.environ.get("BUDS_HISTORY_GUI_TESTS") == "1" and bool(
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


@unittest.skipUnless(GUI, "set BUDS_HISTORY_GUI_TESTS=1 and run inside a throwaway display")
class Window(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, GLib, Gtk
        cls.Adw, cls.Gdk, cls.GLib, cls.Gtk = Adw, Gdk, GLib, Gtk
        Adw.init()
        cls.window_class = bh.make_window_class()

    def setUp(self):
        self.windows = []
        self.now = NOW

    def tearDown(self):
        for window in self.windows:
            window.close()
        self.pump(0.1)

    def pump(self, seconds=0.2, until=None):
        context = self.GLib.MainContext.default()
        end = self.GLib.get_monotonic_time() + seconds * 1_000_000
        while self.GLib.get_monotonic_time() < end:
            while context.iteration(False):
                pass
            if until and until():
                return True
        return until() if until else None

    def open(self, reader, sync=True):
        with mock.patch.object(self.window_class, "refresh", lambda *a, **k: None):
            window = self.window_class(reader=reader, clock=lambda: self.now, tz=UTC)
        self.windows.append(window)
        window.present()
        window.refresh(sync=sync)
        return window

    def texts(self, window, comp):
        card = window.cards[comp]
        return (card["percent"].get_label(), card["chip"].get_label(), card["seen"].get_label())

    def test_shows_latest_reading_and_charging_for_each_component(self):
        rows = series(NOW - 7200, NOW - 120, 60, left=lambda t: 60, right=70, case=90) \
            + [row(NOW - 60, 61, 71, 91, LEFT | CASE)]
        window = self.open(lambda: rows)
        self.assertEqual(window.stack.get_visible_child_name(), "content")
        self.assertEqual(self.texts(window, "left")[:2], ("61%", "Charging"))
        self.assertEqual(self.texts(window, "right")[:2], ("71%", "Not charging"))
        self.assertEqual(self.texts(window, "case")[:2], ("91%", "Charging"))
        self.assertIn("Today 14:31", self.texts(window, "left")[2])
        self.assertIn("1 min ago", self.texts(window, "left")[2])
        self.assertIn("Latest reading Today 14:31", window.status_label.get_label())

    def test_missing_component_says_so_and_shows_the_last_known_reading(self):
        rows = [row(NOW - 3 * 3600, 80, 80, 95, CASE), row(NOW - 60, 79, None, None)]
        window = self.open(lambda: rows)
        percent, chip, seen = self.texts(window, "case")
        self.assertEqual((percent, chip), ("—", "No current reading"))
        self.assertIn("95%", seen)
        self.assertIn("while charging", seen)
        self.assertIn("3 h ago", seen)
        self.assertEqual(self.texts(window, "left")[0], "79%")

    def test_old_readings_are_not_presented_as_current(self):
        window = self.open(lambda: series(NOW - 9 * 3600, NOW - 6 * 3600, 60, left=50, right=50, case=50))
        for comp in bh.COMPONENTS:
            self.assertEqual(self.texts(window, comp)[0], "—")
        self.assertIn("No reading for 6 h", window.status_label.get_label())
        self.assertIn("buds-stale", window.status_label.get_css_classes())

    def test_disconnect_marker_is_stale_even_when_recent(self):
        rows = series(NOW - 1800, NOW - 300, 60, left=50, right=50, case=50, charging=CASE) \
            + [row(NOW - 240)]
        window = self.open(lambda: rows)
        for comp in bh.COMPONENTS:
            self.assertEqual(self.texts(window, comp)[:2], ("—", "No current reading"))
        self.assertIn("Disconnected 4 min ago", window.status_label.get_label())
        self.assertIn("buds-stale", window.status_label.get_css_classes())
        self.assertIn("while charging", self.texts(window, "case")[2])

    def test_empty_history_shows_art_and_guidance(self):
        window = self.open(lambda: [])
        self.assertEqual(window.stack.get_visible_child_name(), "empty")
        self.assertIn("No battery history", window.empty.get_title())
        self.assertIn("Galaxy Buds4 Pro", window.empty.get_description())
        self.assertEqual(window.window_title.get_title(), "Buds4 Pro battery")
        self.assertFalse(window.banner.get_revealed())

    def test_reader_failure_before_any_data(self):
        def broken():
            raise OSError("disk gone")
        window = self.open(broken)
        self.assertEqual(window.stack.get_visible_child_name(), "empty")
        self.assertTrue(window.banner.get_revealed())
        self.assertIn("disk gone", window.banner.get_title())

    def test_missing_backend_is_reported_not_fatal(self):
        with mock.patch.dict(sys.modules, {"buds_features": None}):
            window = self.open(bh.default_reader)
        self.assertTrue(window.banner.get_revealed())
        self.assertIn("history reader is not available", window.banner.get_title())

    def test_refresh_picks_up_new_readings_and_keeps_data_through_a_failure(self):
        state = {"rows": [row(NOW - 60, 50, 50, 50)], "fail": False}

        def reader():
            if state["fail"]:
                raise RuntimeError("temporary")
            return list(state["rows"])
        window = self.open(reader)
        self.assertEqual(self.texts(window, "left")[0], "50%")
        self.now += 30
        state["rows"].append(row(NOW + 10, 45, 44, 43, RIGHT))
        window.refresh(sync=True)
        self.assertEqual((self.texts(window, "left")[0], self.texts(window, "right")[:2]),
                         ("45%", ("44%", "Charging")))
        state["fail"] = True
        window.refresh(sync=True)
        self.assertTrue(window.banner.get_revealed())
        self.assertIn("showing the last readings", window.banner.get_title())
        self.assertEqual(self.texts(window, "left")[0], "45%")
        state["fail"] = False
        window.refresh(sync=True)
        self.assertFalse(window.banner.get_revealed())

    def test_background_refresh_runs_off_the_main_thread_and_applies_the_result(self):
        import threading
        threads = []

        def reader():
            threads.append(threading.current_thread())
            return [row(NOW - 30, 33, 34, 35)]
        window = self.open(reader, sync=False)
        self.assertTrue(self.pump(3, lambda: window.loaded))
        self.assertNotEqual(threads[0], threading.main_thread())
        self.assertEqual(self.texts(window, "left")[0], "33%")

    def test_overlapping_refreshes_do_not_stack(self):
        count = []
        window = self.open(lambda: count.append(1) or [row(NOW - 30, 33)])
        window.busy = True
        window.refresh(sync=True)
        self.assertEqual(len(count), 1)

    def test_closed_window_stops_refreshing(self):
        count = []
        window = self.open(lambda: count.append(1) or [])
        window.close()
        window.busy = False
        window.refresh(sync=True)
        self.assertFalse(window._tick())
        self.assertEqual(len(count), 1)

    def test_close_removes_timer_and_style_handler(self):
        window = self.open(lambda: [row(NOW - 30, 50, 60, 70)])
        timer_id = window.timer
        self.assertTrue(timer_id)
        manager = self.Adw.StyleManager.get_default()
        try:
            with mock.patch.object(window, "_restyle", wraps=window._restyle) as restyle:
                window.close()
                window._close()  # idempotent
                self.assertEqual(window.timer, 0)
                self.assertIsNone(self.GLib.MainContext.default().find_source_by_id(timer_id))
                manager.set_color_scheme(self.Adw.ColorScheme.FORCE_DARK)
                manager.set_color_scheme(self.Adw.ColorScheme.FORCE_LIGHT)
                self.assertEqual(restyle.call_count, 0)
        finally:
            manager.set_color_scheme(self.Adw.ColorScheme.DEFAULT)

    def test_range_buttons_change_the_chart_window(self):
        window = self.open(lambda: series(NOW - 3 * 86400, NOW - 60, 300, left=50))
        self.assertEqual(window.chart.view.end - window.chart.view.start, 86400)
        window._range_toggled(self.Gtk.ToggleButton(active=True), 7 * 86400)
        self.assertEqual(window.chart.view.end - window.chart.view.start, 7 * 86400)
        window._range_toggled(self.Gtk.ToggleButton(active=True), 3600)
        self.assertEqual(window.chart.view.end - window.chart.view.start, 3600)
        self.assertIn("Tue 15 Dec", window.range_label.get_label())

    def test_keyboard_moves_a_cursor_through_readings_and_describes_it(self):
        rows = [row(NOW - 300, 40, 41, 42), row(NOW - 200, 39, None, 42, LEFT), row(NOW - 100, 38, 39, 42)]
        window = self.open(lambda: rows)
        chart = window.chart
        press = lambda key: chart._key(None, key, 0, 0)
        self.assertTrue(press(self.Gdk.KEY_Left))                  # starts at the newest
        self.assertEqual(chart.view.cursor.time, NOW - 100)
        press(self.Gdk.KEY_Left)
        self.assertEqual(chart.view.cursor.time, NOW - 200)
        self.assertIn("Right no reading", window.readout.get_label())
        self.assertIn("Left 39% charging", window.readout.get_label())
        press(self.Gdk.KEY_Home)
        self.assertEqual(chart.view.cursor.time, NOW - 300)
        press(self.Gdk.KEY_Right)
        press(self.Gdk.KEY_Right)
        press(self.Gdk.KEY_Right)
        self.assertEqual(chart.view.cursor.time, NOW - 100)
        self.assertTrue(press(self.Gdk.KEY_Escape))
        self.assertIsNone(chart.view.cursor)
        self.assertFalse(press(self.Gdk.KEY_a))

    def test_unreadable_entries_are_reported(self):
        window = self.open(lambda: [row(NOW - 30, 50), {"junk": 1}, "x"])
        self.assertTrue(window.note.get_visible())
        self.assertIn("2 history entries couldn", window.note.get_label())
        window = self.open(lambda: [row(NOW - 30, 50)])
        self.assertFalse(window.note.get_visible())

    def test_accessible_labels_describe_the_chart_and_cards(self):
        window = self.open(lambda: [row(NOW - 30, 50, 60, 70, LEFT)])
        self.assertTrue(window.chart.get_focusable())
        self.assertEqual(window.chart.get_accessible_role(), self.Gtk.AccessibleRole.IMG)
        self.assertEqual(window.refresh_button.get_tooltip_text(), "Refresh now (Ctrl+R)")

    def visible(self, widget):
        parent = widget.get_parent()
        return widget.get_visible() and (parent is None or parent.get_visible())

    def test_detailed_history_has_no_combined_card_or_legend(self):
        window = self.open(lambda: [row(NOW - 60, 61, 71, 91, LEFT)])
        self.assertFalse(self.visible(window.cards["buds"]["frame"]))
        self.assertFalse(self.visible(window.legend_items["buds"]))
        for kind in ("left", "right", "case", "charging", "offline"):
            self.assertTrue(self.visible(window.legend_items[kind]), kind)
        self.assertNotIn("combined", window.status_label.get_label())

    def test_combined_level_gets_its_own_card_and_never_an_ear_or_charging_state(self):
        rows = series(NOW - 3600, NOW - 60, 300, case=80, charging=LEFT | RIGHT | CASE, buds=72)
        window = self.open(lambda: rows)
        self.assertEqual(window.stack.get_visible_child_name(), "content")
        self.assertTrue(self.visible(window.cards["buds"]["frame"]))
        self.assertTrue(self.visible(window.legend_items["buds"]))
        self.assertEqual(self.texts(window, "buds")[:2], ("72%", "Charging not reported"))
        for comp in ("left", "right"):
            self.assertEqual(self.texts(window, comp), ("—", "No current reading", "No reading recorded yet"))
        self.assertEqual(self.texts(window, "case")[:2], ("80%", "Charging"))
        self.assertIn("Only a combined Buds level", window.status_label.get_label())
        self.assertNotIn("buds-stale", window.status_label.get_css_classes())
        window.chart._key(None, self.Gdk.KEY_End, 0, 0)
        self.assertIn("Buds 72% combined", window.readout.get_label())
        self.assertNotIn("Left", window.readout.get_label())

    def test_stale_combined_level_is_not_shown_as_current(self):
        window = self.open(lambda: [row(NOW - 4 * 3600, buds=40)])
        percent, chip, seen = self.texts(window, "buds")
        self.assertEqual((percent, chip), ("—", "No current reading"))
        self.assertIn("Last reading 40%", seen)
        self.assertNotIn("charging", seen)
        self.assertIn("buds-stale", window.status_label.get_css_classes())
        self.assertIn("No reading for 4 h", window.status_label.get_label())

    def test_switch_from_combined_back_to_detailed(self):
        rows = [row(NOW - 1200, buds=40), row(NOW - 600, buds=41), row(NOW - 60, 45, 46, 90)]
        window = self.open(lambda: rows)
        self.assertFalse(self.visible(window.cards["buds"]["frame"]))     # not the source now
        self.assertTrue(self.visible(window.legend_items["buds"]))        # still in the chart
        self.assertEqual(self.texts(window, "left")[0], "45%")
        self.assertEqual(self.texts(window, "buds")[0], "—")
        window._range_toggled(self.Gtk.ToggleButton(active=True), 3600)
        self.assertTrue(self.visible(window.legend_items["buds"]))
        rows[:] = [row(NOW - 8 * 86400, buds=40), row(NOW - 60, 45, 46, 90)]
        window.refresh(sync=True)
        self.assertFalse(self.visible(window.legend_items["buds"]))       # outside every range shown

    def test_switch_from_detailed_to_combined_keeps_ear_history_as_history(self):
        rows = [row(NOW - 1800, 70, 71, 90, LEFT), row(NOW - 60, buds=69)]
        window = self.open(lambda: rows)
        self.assertEqual(self.texts(window, "buds")[0], "69%")
        percent, chip, seen = self.texts(window, "left")
        self.assertEqual((percent, chip), ("—", "No current reading"))
        self.assertIn("Last reading 70% while charging", seen)

    def test_narrow_window_fits_with_every_card(self):
        rows = [row(NOW - 1800, 70, 71, 90, LEFT), row(NOW - 60, case=89, buds=69)]
        window = self.open(lambda: rows)
        window.set_default_size(360, 600)
        self.pump(0.4)
        minimum, _natural, _, _ = window.get_content().measure(self.Gtk.Orientation.HORIZONTAL, -1)
        self.assertLessEqual(minimum, 360)
        self.assertLessEqual(window.get_width(), 400)
        for comp in bh.SERIES:
            frame = window.cards[comp]["frame"]
            if self.visible(frame):
                self.assertGreater(frame.get_width(), 0)
                self.assertLessEqual(frame.get_width(), window.get_width())

    def test_both_colour_schemes_render_all_states(self):
        manager = self.Adw.StyleManager.get_default()
        try:
            for scheme in (self.Adw.ColorScheme.FORCE_LIGHT, self.Adw.ColorScheme.FORCE_DARK):
                manager.set_color_scheme(scheme)
                for rows in ([], [row(NOW - 30, 50, 60, 70)], [row(NOW - 8 * 3600, 5, 5, 5)],
                             [row(NOW - 30, buds=50)], [row(NOW - 600, 50, 50), row(NOW - 30, buds=49)]):
                    window = self.open(lambda rows=rows: rows)
                    self.pump(0.3)
                    self.assertEqual(manager.get_dark(), scheme == self.Adw.ColorScheme.FORCE_DARK)
        finally:
            manager.set_color_scheme(self.Adw.ColorScheme.DEFAULT)

    def test_export_clear_buttons_and_corrupt_art_fallback(self):
        import json
        import tempfile

        exported = []
        cleared = []
        data = [row(NOW - 120, 80, 75, 60, LEFT)]

        def reader():
            return list(data)

        def exporter(path, content):
            exported.append((str(path), content))
            return True

        def clearer():
            cleared.append(True)
            data.clear()
            return True

        with mock.patch.object(self.window_class, "refresh", lambda *a, **k: None):
            window = self.window_class(reader=reader, clock=lambda: self.now, tz=UTC,
                                       exporter=exporter, clearer=clearer)
        self.windows.append(window)
        window.present()
        self.assertFalse(window.export_button.get_sensitive())
        self.assertFalse(window.clear_button.get_sensitive())

        window.refresh(sync=True)
        self.assertTrue(window.export_button.get_sensitive())
        self.assertTrue(window.clear_button.get_sensitive())
        self.assertTrue(window._export_to_path("/tmp/fake.csv"))
        self.assertTrue(window._export_to_path("/tmp/fake.json"))
        self.assertTrue(exported[0][1].startswith("time_unix,time_iso,"))
        self.assertEqual(json.loads(exported[1][1])[0]["left"], 80)
        dlg = window._make_export_dialog()
        filters = dlg.get_filters()
        self.assertEqual([filters.get_item(i).get_name() for i in range(filters.get_n_items())],
                         ["CSV (*.csv)", "JSON (*.json)"])
        self.assertEqual(dlg.get_default_filter().get_name(), "CSV (*.csv)")

        self.assertTrue(window._clear_confirmed())
        self.assertEqual(cleared, [True])
        self.assertEqual(window.stack.get_visible_child_name(), "empty")
        self.assertFalse(window.export_button.get_sensitive())
        self.assertFalse(window.clear_button.get_sensitive())
        self.pump(0.5, until=lambda: not window.busy)

        # Only the user's own picture is shown: none without one, or when it cannot be read.
        with tempfile.TemporaryDirectory(prefix="buds-hist-art-") as tmp:
            bad = Path(tmp) / "galaxy-buds-seuil" / "art" / "buds.png"
            bad.parent.mkdir(parents=True)
            bad.write_bytes(b"not a png")
            with mock.patch.object(self.GLib, "get_user_data_dir", return_value=tmp):
                self.assertIsNone(window._art(96, 48))
                bad.write_bytes(base64.b64decode(
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPj/HwADBwIAMCbHYQAAAABJRU5ErkJggg=="))
                self.assertIsNotNone(window._art(96, 48))
                bad.unlink()
                self.assertIsNone(window._art(96, 48))


class ExportFormatting(unittest.TestCase):
    def test_csv_and_json_formats(self):
        import json

        model = bh.build_model(
            [row(NOW - 120, 80, 75, 60, LEFT), row(NOW - 60, buds=72)],
            NOW,
        )
        csv_text = bh.format_csv(model, UTC)
        lines = csv_text.strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(
            lines[0],
            "time_unix,time_iso,left_pct,right_pct,case_pct,buds_combined_pct,"
            "left_charging,right_charging,case_charging",
        )
        self.assertIn(",80,75,60,,1,0,0", lines[1])
        self.assertIn(",,,,72,,,", lines[2])

        parsed = json.loads(bh.format_json(model, UTC))
        self.assertEqual(len(parsed), 2)
        self.assertNotIn("budsBattery", parsed[0])
        self.assertEqual(parsed[1]["budsBattery"], 72)


if __name__ == "__main__":
    unittest.main()
