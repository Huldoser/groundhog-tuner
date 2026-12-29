import datetime
import io
import os
import sqlite3
import struct
import tempfile
import time
import unittest
from contextlib import closing
from unittest import mock
from zoneinfo import ZoneInfo

import history

HOUR = 3600
MIDNIGHT = int(datetime.datetime(2000, 1, 2, tzinfo=datetime.UTC).timestamp())


def _local_clock(transition, before, after):
    # One synthetic TZif transition, with two UTC offsets and no DST rules.
    # ZoneInfo.from_file does not need the OS zone database or the tzdata package.
    header = struct.pack(">4s16x6I", b"TZif", 0, 0, 0, 1, 2, 4)
    data = struct.pack(
        ">iBiBBiBB4s", transition, 1, before, 0, 0, after, 0, 2, b"A\0B\0"
    )
    zone = ZoneInfo.from_file(io.BytesIO(header + data))

    class LocalDateTime(datetime.datetime):
        def timestamp(self):
            return datetime.datetime.timestamp(self.replace(tzinfo=zone))

        @classmethod
        def fromtimestamp(cls, stamp):
            return datetime.datetime.fromtimestamp(stamp, zone).replace(tzinfo=None)

    return mock.patch(
        "history.datetime", wraps=datetime, datetime=LocalDateTime, time=datetime.time
    )


def _info(**overrides):
    info = {
        "frequency": 550,
        "coreVoltage": 1150,
        "hashRate": 1100,
        "hashRate_1m": 1110,
        "hashRate_10m": 1120,
        "errorPercentage": 1.0,
        "temp": 63.5,
        "vrTemp": 70.0,
        "power": 17.5,
        "uptimeSeconds": 7200,
    }
    info.update(overrides)
    return info


def _sample(ts, ip="a", good=1000.0, power=17.0, settled=1, **extra):
    sample = {
        "ts": ts,
        "ip": ip,
        "name": ip,
        "frequency": 550,
        "voltage": 1150,
        "hashrate": good,
        "good_hashrate": good,
        "error_pct": 0.0,
        "asic_temp": 64.0,
        "vr_temp": 70.0,
        "power": power,
        "settled": settled,
        "phase": "hold",
    }
    sample.update(extra)
    return sample


class SampleTests(unittest.TestCase):
    def test_sample_prefers_the_ten_minute_rate_and_takes_errors_out(self):
        now = 1_800_000_000
        sample = history.sample_from_info("a", "Alpha", _info(), "hold", True, now)
        self.assertEqual(sample["hashrate"], 1120)
        self.assertAlmostEqual(sample["good_hashrate"], 1120 * 0.99)
        self.assertEqual((sample["frequency"], sample["voltage"]), (550, 1150))
        self.assertEqual(sample["settled"], 1)

    def test_sample_falls_back_to_the_one_minute_rate(self):
        sample = history.sample_from_info(
            "a", "Alpha", _info(hashRate_10m=0), "climb", True, 1
        )
        self.assertEqual(sample["hashrate"], 1110)

    def test_sample_uses_the_hotter_available_sensor(self):
        for first, second, expected in ((60, 69, 69), (-1, 65, 65), (61, -1, 61)):
            info = _info(temp=first, temp2=second)
            sample = history.sample_from_info("a", "A", info, "hold", True, 1)
            self.assertEqual(sample["asic_temp"], expected)

    def test_missing_error_rate_does_not_mean_zero_errors(self):
        for error in (None, "n/a", -1, 101, False):
            with self.subTest(error=error):
                sample = history.sample_from_info(
                    "a", "A", _info(errorPercentage=error), "hold", True, 1
                )
                self.assertIsNone(sample["good_hashrate"])
                self.assertIsNotNone(history.metric_value(sample, "efficiency"))
                self.assertEqual(sample["settled"], 1)

    def test_a_dead_board_is_never_settled(self):
        sample = history.sample_from_info(
            "a",
            "A",
            _info(hashRate=0, hashRate_1m=0, hashRate_10m=0),
            "",
            True,
            1,
        )
        self.assertIsNone(sample["good_hashrate"])
        self.assertEqual(sample["settled"], 0)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, "history.db")

    def tearDown(self):
        self.directory.cleanup()

    def test_schema_failure_closes_the_database_on_reads_and_writes(self):
        with closing(sqlite3.connect(self.path)) as db:
            # Opening the table succeeds, but its timestamp index cannot be built.
            db.execute("CREATE TABLE samples (ip TEXT)")
        for operation, args in (
            (history.load_samples, ()),
            (history.record_event, ("a", "reset")),
        ):
            with (
                self.subTest(operation=operation.__name__),
                closing(sqlite3.connect(self.path)) as db,
                mock.patch("history.sqlite3.connect", return_value=db),
            ):
                with self.assertRaises(sqlite3.OperationalError):
                    operation(*args, path=self.path)
                with self.assertRaises(sqlite3.ProgrammingError):
                    db.execute("SELECT 1")

    def test_failed_sample_batch_rolls_back_and_allows_retry(self):
        history.record_samples([_sample(100)], self.path)
        with self.assertRaises(sqlite3.IntegrityError):
            history.record_samples([_sample(700), _sample(800, ip=None)], self.path)
        history.record_samples([_sample(900)], self.path)
        rows = history.load_samples(path=self.path)
        self.assertEqual([row["ts"] for row in rows], [100, 900])

    def test_existing_database_keeps_legacy_columns_and_reset_events(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE samples (
                    ts INTEGER NOT NULL, ip TEXT NOT NULL, name TEXT,
                    frequency INTEGER, voltage INTEGER, hashrate REAL,
                    good_hashrate REAL, error_pct REAL, asic_temp REAL,
                    vr_temp REAL, power REAL, settled INTEGER NOT NULL DEFAULT 0,
                    phase TEXT, outdoor_temp REAL, humidity REAL, apparent_temp REAL,
                    wind_speed REAL, cloud_cover REAL, precipitation REAL,
                    weather_code INTEGER, is_day INTEGER, PRIMARY KEY (ip, ts)
                );
                INSERT INTO samples (ts, ip, good_hashrate, settled, outdoor_temp)
                VALUES (100, 'a', 850, 1, -7.5);
                CREATE TABLE events (ts INTEGER NOT NULL, ip TEXT NOT NULL, kind TEXT NOT NULL);
                INSERT INTO events VALUES (80, 'a', 'reset');
            """)
        saved = history.period_samples("reset", 700, ip="a", path=self.path)
        self.assertEqual(
            history.summarize(saved, "good_hashrate", ip="a")["best"]["value"], 850
        )
        self.assertNotIn("outdoor_temp", saved[0])
        history.record_samples([_sample(100, good=900), _sample(700)], self.path)
        self.assertEqual(history.last_events("reset", self.path), {"a": 80})
        self.assertEqual(
            [row["good_hashrate"] for row in history.load_samples(path=self.path)],
            [900, 1000],
        )
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT outdoor_temp FROM samples ORDER BY ts").fetchall(),
                [(-7.5,), (None,)],
            )

    def test_samples_and_events_round_trip(self):
        self.assertEqual(history.load_samples(path=self.path), [])
        history.record_samples([_sample(100), _sample(700, ip="b")], self.path)
        history.record_samples([_sample(100, good=900.0)], self.path)
        loaded = history.load_samples(path=self.path)
        self.assertEqual(
            [(row["ts"], row["ip"]) for row in loaded], [(100, "a"), (700, "b")]
        )
        self.assertEqual(loaded[0]["good_hashrate"], 900.0)
        self.assertEqual(len(history.load_samples(since=500, path=self.path)), 1)
        history.record_event("a", "reset", ts=50, path=self.path)
        history.record_event("a", "reset", ts=400, path=self.path)
        self.assertEqual(history.last_events("reset", self.path), {"a": 400})

    def test_sample_queries_stream_complete_rows_in_time_and_address_order(self):
        rows = [
            _sample(100, ip="a", phase="start", name="First", vr_temp=None),
            _sample(100, ip="b", power=None, settled=0),
            _sample(700, ip="a", error_pct=0.75, hashrate=1024),
        ]
        history.record_samples(rows[::-1], self.path)

        class StreamingCursor(sqlite3.Cursor):
            def fetchall(self):
                raise AssertionError("Buffered all raw rows before decoding")

        class StreamingConnection(sqlite3.Connection):
            def execute(self, query, *args):
                return self.cursor(factory=StreamingCursor).execute(query, *args)

        with (
            closing(sqlite3.connect(self.path, factory=StreamingConnection)) as db,
            mock.patch("history.sqlite3.connect", return_value=db),
        ):
            self.assertEqual(history.load_samples(path=self.path), rows)
        self.assertEqual(
            history.period_samples("all", 800, path=self.path, fleet={"a", "b"}), rows
        )

    def test_since_reset_starts_each_miner_at_its_own_reset(self):
        history.record_samples(
            [_sample(100), _sample(100, ip="b"), _sample(900), _sample(900, ip="b")],
            self.path,
        )
        history.record_event("a", "reset", ts=500, path=self.path)
        fleet = history.period_samples("reset", 1000, path=self.path)
        self.assertEqual(
            sorted((row["ip"], row["ts"]) for row in fleet),
            [("a", 900), ("b", 100), ("b", 900)],
        )
        one = history.period_samples("reset", 1000, ip="a", path=self.path)
        self.assertEqual([row["ts"] for row in one], [900])

    def test_since_repaste_starts_each_miner_at_its_repaste_day(self):
        history.record_samples(
            [_sample(100), _sample(100, ip="b"), _sample(900), _sample(900, ip="b")],
            self.path,
        )
        repastes = {"b": 500}
        fleet = history.period_samples(
            "repaste", 1000, path=self.path, repastes=repastes
        )
        self.assertEqual(
            sorted((row["ip"], row["ts"]) for row in fleet),
            [("a", 100), ("a", 900), ("b", 900)],
        )
        one = history.period_samples(
            "repaste", 1000, ip="b", path=self.path, repastes=repastes
        )
        self.assertEqual([row["ts"] for row in one], [900])
        never = history.period_samples("repaste", 1000, ip="a", path=self.path)
        self.assertEqual([row["ts"] for row in never], [100, 900])

    def test_a_repaste_starts_when_the_miner_came_back_that_day(self):
        start = history.day_start("2026-06-12")
        stamps = [start - 600, start + 600]
        # A short gap in the morning, then the long one: off for the repaste.
        stamps += range(start + 2400, start + 4 * HOUR, 600)
        stamps += range(start + 6 * HOUR, start + 8 * HOUR, 600)
        history.record_samples([_sample(ts) for ts in stamps], self.path)
        history.record_samples([_sample(start + 600, ip="c")], self.path)
        moments = history.repaste_moments(
            {"a": start, "b": start, "c": start}, self.path
        )
        self.assertEqual(moments, {"a": start + 6 * HOUR, "b": start, "c": start})

    def test_change_day_ends_on_its_local_date_even_when_clocks_move(self):
        start = MIDNIGHT
        for hours in (23, 23.75, 24.5, 25):
            with self.subTest(hours=hours):
                # Simulate the clock change without changing the host time zone.
                end = start + int(hours * HOUR)
                late, following = f"late-{hours}", f"next-{hours}"
                history.record_samples(
                    [
                        _sample(end - 1800, ip=late),
                        _sample(end - 600, ip=late),
                        _sample(end - 1800, ip=following),
                        _sample(end, ip=following),
                    ],
                    self.path,
                )
                with _local_clock(start + 12 * HOUR, 0, 24 * HOUR - (end - start)):
                    moments = history.repaste_moments(
                        {late: start, following: start}, self.path
                    )
                self.assertEqual(moments, {late: end - 600, following: start})

    def test_backward_jump_after_midnight_uses_the_date_of_each_gap_end(self):
        start = MIDNIGHT - 24 * HOUR
        self.record_gap_readings("next-date", MIDNIGHT - 1800, MIDNIGHT)
        self.record_gap_readings("resumed-date", MIDNIGHT, MIDNIGHT + 2400)
        self.record_gap_readings("lookback", MIDNIGHT - 1170, MIDNIGHT + 30)
        with _local_clock(MIDNIGHT + 60, 0, -HOUR):
            self.assertEqual(
                history.repaste_moments(
                    {"next-date": start, "resumed-date": start, "lookback": MIDNIGHT},
                    self.path,
                ),
                {
                    "next-date": start,
                    "resumed-date": MIDNIGHT + 2400,
                    "lookback": MIDNIGHT + 30,
                },
            )

    def record_gap_readings(self, ip, before, after):
        history.record_samples([_sample(before, ip), _sample(after, ip)], self.path)

    def test_day_start_uses_the_beginning_of_the_local_date(self):
        for transition, before, after, expected in (
            # Repeated midnight, then dates beginning at 00:15 and 00:20.
            (MIDNIGHT - 1740, 1800, -1800, MIDNIGHT - 1800),
            (MIDNIGHT - HOUR, HOUR, HOUR + 900, MIDNIGHT - HOUR),
            (MIDNIGHT - 600, 0, 1800, MIDNIGHT - 600),
            # The entire date is skipped.
            (MIDNIGHT + 10 * HOUR, -10 * HOUR, 14 * HOUR, None),
        ):
            with self.subTest(transition=transition, before=before, after=after):
                with _local_clock(transition, before, after):
                    self.assertEqual(history.day_start("2000-01-02"), expected)

    def test_gap_still_counts_when_tomorrow_has_no_midnight(self):
        start = MIDNIGHT - 25 * HOUR
        transition = MIDNIGHT - HOUR
        before, after = transition - 2400, transition - 600
        self.record_gap_readings("a", before, after)
        history.record_samples([_sample(transition + 2400)], self.path)
        with _local_clock(transition, HOUR, HOUR + 900):
            self.assertEqual(
                history.repaste_moments({"a": start}, self.path), {"a": after}
            )

    def test_unrepresentable_dates_do_not_break_history(self):
        self.record_gap_readings("a", MIDNIGHT, MIDNIGHT + 1800)
        bad_clock = mock.Mock()
        bad_clock.combine.return_value.timestamp.side_effect = OverflowError
        bad_clock.fromtimestamp.side_effect = OSError
        with mock.patch(
            "history.datetime", wraps=datetime, datetime=bad_clock, time=datetime.time
        ):
            self.assertIsNone(history.day_start("2000-01-02"))
            self.assertEqual(
                history.repaste_moments({"a": MIDNIGHT}, self.path), {"a": MIDNIGHT}
            )

    def test_day_start_is_local_midnight(self):
        start = history.day_start("2026-10-04")
        self.assertEqual(time.localtime(start)[:6], (2026, 10, 4, 0, 0, 0))
        self.assertIsNone(history.day_start(""))
        self.assertIsNone(history.day_start("yesterday"))


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, "history.db")
        self.now = 1_800_000_000.0
        self.recorder = history.HistoryRecorder(
            path_fn=lambda: self.path, clock=lambda: self.now
        )

    def tearDown(self):
        self.directory.cleanup()

    def _observe(self, **overrides):
        readings = [
            ("a", "Alpha", _info(**overrides), "hold"),
            ("b", "Beta", _info(), "climb"),
            ("c", "Gone", "c -> Error: timeout", ""),
        ]
        return self.recorder.observe(readings)

    def test_first_write_waits_a_full_interval_then_saves_every_live_miner(self):
        self.assertEqual(self._observe(), 0)
        self.assertFalse(os.path.exists(self.path))
        self.now += history.SAMPLE_SECONDS - 1
        self.assertEqual(self._observe(), 0)
        self.now += 1
        self.assertEqual(self._observe(), 2)
        rows = history.load_samples(path=self.path)
        self.assertEqual({row["ip"] for row in rows}, {"a", "b"})
        self.assertEqual({row["ts"] for row in rows}, {int(self.now)})
        self.assertTrue(all(row["settled"] for row in rows))

    def test_a_new_setpoint_or_restart_is_not_settled(self):
        self._observe()
        self.now += history.SAMPLE_SECONDS - 60
        self._observe(frequency=560)
        self.now += 60
        self._observe(frequency=560)
        rows = {row["ip"]: row for row in history.load_samples(path=self.path)}
        self.assertEqual(rows["a"]["settled"], 0)
        self.assertEqual(rows["b"]["settled"], 1)

        self.now += history.SAMPLE_SECONDS
        self._observe(frequency=560, uptimeSeconds=120)
        latest = history.load_samples(since=int(self.now), path=self.path)
        self.assertEqual({row["ip"]: row["settled"] for row in latest}["a"], 0)

    def test_settled_samples_need_valid_clocks_and_uptime(self):
        invalid = {
            "missing": {"frequency": None},
            "zero": {"coreVoltage": 0},
            "flag": {"frequency": True},
            "unknown": {"uptimeSeconds": None},
            "overflow": {"coreVoltage": 1e20},
            "huge": {"frequency": 10**340},
        }
        readings = [(ip, ip, _info(**fields), "hold") for ip, fields in invalid.items()]
        readings.append(("healthy", "A", _info(), "hold"))
        no_rate = {"frequency": 550, "coreVoltage": 1150, "uptimeSeconds": 7200}
        readings.append(("idle", "B", no_rate, "hold"))
        self.recorder.observe(readings)
        self.now += history.SAMPLE_SECONDS
        self.recorder.observe(readings)
        rows = {row["ip"]: row for row in history.load_samples(path=self.path)}
        self.assertEqual(
            {ip for ip, row in rows.items() if row["settled"]}, {"healthy"}
        )
        self.assertIsNone(rows["overflow"]["voltage"])
        self.assertIsNone(rows["huge"]["frequency"])
        self.assertIsNone(rows["flag"]["frequency"])
        self.assertIsNone(
            history.summarize(list(rows.values()), "good_hashrate")["best"]
        )

    def test_interruptions_between_writes_restart_only_that_miners_clock(self):
        interruptions = {
            "off": {"hashRate": 0},
            "fault": {"power_fault": "1"},
            "hot": {"overheat_mode": 1},
            "paused": {"miningPaused": True},
            "unknown": {"coreVoltage": None},
        }
        steady = _info(power_fault="none", overheat_mode="0", miningPaused="false")
        del steady["hashRate"]  # Some reports have only a rolling average.
        healthy = [(ip, ip, _info(), "hold") for ip in interruptions]
        healthy.append(("steady", "A", steady, "hold"))
        self.recorder.observe(healthy)
        self.now += history.SAMPLE_SECONDS - 30
        self.recorder.observe(
            [(ip, ip, _info(**fields), "hold") for ip, fields in interruptions.items()]
        )
        self.now += 30
        self.recorder.observe(healthy)
        rows = history.load_samples(path=self.path)
        self.assertEqual({r["ip"] for r in rows if r["settled"]}, {"steady"})
        self.assertTrue(all(r["good_hashrate"] for r in rows))
        self.now += history.SAMPLE_SECONDS
        self.recorder.observe(healthy)
        recovered = history.load_samples(since=self.now, path=self.path)
        self.assertEqual(len(recovered), len(healthy))
        self.assertTrue(all(row["settled"] for row in recovered))

    def test_null_rates_allow_settling_but_zero_rates_do_not(self):
        readings = [
            ("null-live", "A", _info(hashRate=None), "hold"),
            ("zero-live", "B", _info(hashRate=0), "hold"),
            ("null-1m", "C", _info(hashRate_1m=None), "hold"),
            ("zero-1m", "D", _info(hashRate_1m=0), "hold"),
        ]
        for _, _, info, _ in readings[2:]:
            del info["hashRate"]
        self.recorder.observe(readings)
        self.now += history.SAMPLE_SECONDS
        self.recorder.observe(readings)
        rows = {row["ip"]: row for row in history.load_samples(path=self.path)}
        for ip, settled in (
            ("null-live", 1),
            ("zero-live", 0),
            ("null-1m", 1),
            ("zero-1m", 0),
        ):
            with self.subTest(ip=ip):
                self.assertEqual(rows[ip]["hashrate"], 1120)
                self.assertEqual(rows[ip]["settled"], settled)

    def test_an_old_average_cannot_rank_a_stopped_miner(self):
        self._observe()
        self.now += history.SAMPLE_SECONDS
        self._observe(hashRate=0, hashRate_1m=0)
        rows = history.load_samples(path=self.path, ip="a")
        self.assertEqual(rows[0]["settled"], 0)
        self.assertEqual(rows[0]["hashrate"], 1120)
        self.assertIsNone(history.summarize(rows, "good_hashrate", ip="a")["best"])

    def test_forget_restarts_the_settle_clock(self):
        self._observe()
        self.now += history.SAMPLE_SECONDS - 30
        self.recorder.forget("a")
        self._observe()
        self.now += 30
        self._observe()
        rows = {row["ip"]: row for row in history.load_samples(path=self.path)}
        self.assertEqual(rows["a"]["settled"], 0)
        self.assertEqual(rows["b"]["settled"], 1)


class SummaryTests(unittest.TestCase):
    def _hour(self, day, hour):
        return int(time.mktime((2026, 1, day, hour, 0, 0, 0, 0, -1)))

    def test_fleet_totals_add_good_hashrate_and_pool_efficiency(self):
        ts = self._hour(5, 9)
        samples = [
            _sample(ts, ip="a", good=1000.0, power=20.0),
            _sample(ts, ip="b", good=500.0, power=10.0),
        ]
        hash_points = history.fleet_points(samples, "good_hashrate")
        self.assertEqual(hash_points[0]["value"], 1500.0)
        efficiency = history.fleet_points(samples, "efficiency")
        self.assertAlmostEqual(efficiency[0]["value"], 30.0 / 1.5)

    def test_fleet_results_require_matching_measurements_in_one_round(self):
        for metric, missing in (
            ("efficiency", {"power": None}),
            ("efficiency", {"hashrate": 0}),
            ("frequency", {"frequency": None}),
            ("good_hashrate", {"good_hashrate": None}),
        ):
            with self.subTest(metric=metric, missing=missing):
                samples = [_sample(100), _sample(100, ip="b", **missing)]
                result = history.summarize(samples, metric)
                self.assertIsNone(result["best"])
                self.assertIsNone(result["typical"])
                self.assertEqual(len(result["series"]["a"]), 1)
        # Independent observations within a ten-minute bucket are not one poll.
        split = [_sample(100), _sample(101, ip="b")]
        self.assertIsNone(history.summarize(split, "good_hashrate")["best"])

    def test_a_round_with_an_unsettled_miner_is_not_a_result(self):
        ts = self._hour(5, 9)
        samples = [_sample(ts, ip="a"), _sample(ts, ip="b", settled=0)]
        summary = history.summarize(samples, "good_hashrate")
        self.assertEqual(summary["settled_count"], 0)
        self.assertIsNone(summary["best"])
        self.assertEqual(len(summary["series"]), 2)

    def test_best_and_typical_exclude_unsettled_readings_but_chart_shows_them(self):
        start = self._hour(1, 8)
        samples = [
            _sample(start, good=900),
            _sample(start + 600, good=1100),
            _sample(start + 1200, good=5000, settled=0),
        ]
        summary = history.summarize(samples, "good_hashrate", ip="a")
        self.assertEqual(summary["best"]["value"], 1100)
        self.assertEqual(summary["best"]["ts"], start + 600)
        self.assertEqual(summary["best"]["asic_temp"], 64.0)
        self.assertEqual(summary["typical"], 1000)
        self.assertEqual(summary["sample_count"], 3)
        self.assertEqual(summary["settled_count"], 2)
        self.assertEqual(
            [point[1] for point in summary["series"]["a"]], [900, 1100, 5000]
        )

    def test_best_efficiency_is_the_lowest_settled_reading(self):
        samples = [_sample(100, power=16.0), _sample(700, power=20.0)]
        summary = history.summarize(samples, "efficiency", ip="a")
        self.assertAlmostEqual(summary["best"]["value"], 16.0)
        self.assertAlmostEqual(summary["typical"], 18.0)

    def test_efficiency_omits_samples_without_power(self):
        samples = [_sample(100), _sample(700, power=None), _sample(1300)]
        summary = history.summarize(samples, "efficiency", ip="a")
        self.assertEqual(summary["series"]["a"], [[100, 17.0], [1300, 17.0]])
        self.assertEqual(summary["settled_count"], 2)

    def test_overflowing_fleet_totals_do_not_become_results(self):
        samples = [_sample(100, ip, good=1e308, power=1e308) for ip in ("a", "b")]
        for metric in ("good_hashrate", "efficiency"):
            with self.subTest(metric=metric):
                result = history.summarize(samples, metric)
                self.assertIsNone(result["best"])
                self.assertIsNone(result["typical"])

    def test_unrepresentable_efficiency_is_not_a_result_or_chart_point(self):
        for rate in (1e-322, 1e-308):
            for ip in (None, "a"):
                with self.subTest(rate=rate, ip=ip):
                    samples = [_sample(100, hashrate=rate), _sample(700)]
                    result = history.summarize(samples, "efficiency", ip=ip)
                    self.assertEqual(result["settled_count"], 1)
                    self.assertEqual(result["series"]["a"], [[700, 17.0]])

    def test_chart_and_ranking_share_one_measurement_per_included_row(self):
        samples = [
            _sample(100, ip="a", power=20),
            _sample(100, ip="b", power=10, good=500),
            _sample(700, ip="a", power=15, settled=0),
            _sample(700, ip="b", power=None),
            _sample(1300, ip="a", power=30),
        ]
        for ip, expected_count, typical in [(None, 5, 20), ("a", 3, 25)]:
            with (
                self.subTest(ip=ip),
                mock.patch.object(
                    history, "metric_value", wraps=history.metric_value
                ) as measure,
            ):
                result = history.summarize(samples, "efficiency", ip=ip)
                self.assertEqual(result["typical"], typical)
                self.assertEqual(result["best"]["ts"], 100)
                self.assertEqual(
                    result["series"]["a"], [[100, 20], [700, 15], [1300, 30]]
                )
                self.assertEqual(measure.call_count, expected_count)

    def test_selected_miner_bounds_include_unsettled_rows_in_any_order(self):
        rows = [_sample(700, settled=0), _sample(100), _sample(1300, ip="b")]
        result = history.summarize(rows, "good_hashrate", ip="a")
        self.assertEqual((result["first"], result["last"]), (100, 700))
        self.assertEqual(result["best"]["ts"], 100)
        self.assertEqual(result["series"], {"a": [[100, 1000], [700, 1000]]})

    def test_point_helpers_keep_full_results_for_iterables(self):
        samples = [_sample(700, good=910, settled=0), _sample(100)]
        self.assertEqual(
            history.miner_points(iter(samples), "good_hashrate"),
            [
                dict(samples[0], value=910, settled=False, miners=1),
                dict(samples[1], value=1000, settled=True, miners=1),
            ],
        )
        points = history.fleet_points(iter(samples), "good_hashrate", fleet={"a"})
        self.assertEqual([point["ts"] for point in points], [100, 700])
        self.assertEqual([point["value"] for point in points], [1000, 910])
        self.assertEqual([point["asic_temp"] for point in points], [64, 64])
        self.assertFalse(points[1]["settled"])
        self.assertEqual(
            history.summarize(iter(samples), "good_hashrate", fleet={"a"}),
            history.summarize(samples, "good_hashrate", fleet={"a"}),
        )

    def test_fleet_summary_only_averages_conditions_for_the_first_best_round(self):
        inspected = []

        class Reading(dict):
            def get(self, key, default=None):
                if key == "asic_temp":
                    inspected.append(self["ts"])
                return super().get(key, default)

        samples = [
            Reading(_sample(1300, good=1100)),
            Reading(_sample(1300, ip="b", good=900)),
            Reading(_sample(100, good=800)),
            Reading(_sample(100, ip="b", good=800)),
            Reading(_sample(700, asic_temp=52, voltage=None)),
            Reading(_sample(700, ip="b", asic_temp=62, voltage=1110)),
            Reading(_sample(1900, good=3500)),
        ]
        summary = history.summarize(samples, "good_hashrate")
        self.assertEqual(summary["sample_count"], 4)
        self.assertEqual(summary["settled_count"], 3)
        self.assertEqual(summary["typical"], 2000)
        self.assertEqual(summary["best"]["ts"], 700)
        self.assertEqual(summary["best"]["asic_temp"], 57)
        self.assertEqual(summary["best"]["voltage"], 1110)
        self.assertEqual(inspected, [700, 700])

    def test_long_series_are_averaged_down(self):
        start = self._hour(1, 0)
        samples = [_sample(start + index * 600) for index in range(2000)]
        summary = history.summarize(samples, "good_hashrate", ip="a")
        self.assertLessEqual(len(summary["series"]["a"]), history.MAX_SERIES_POINTS + 1)
        self.assertEqual(summary["series"]["a"][0][1], 1000.0)


if __name__ == "__main__":
    unittest.main()


class EdgeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.directory.name, "history.db")

    def tearDown(self):
        self.directory.cleanup()

    def test_nothing_is_written_or_read_before_the_first_sample(self):
        history.record_samples([], self.path)
        self.assertFalse(os.path.exists(self.path))
        self.assertEqual(history.last_events("reset", self.path), {})

    def test_readings_that_are_not_finite_are_dropped(self):
        self.assertIsNone(history._number(float("nan")))
        self.assertIsNone(history._number("-inf"))

    def test_each_metric_reads_its_own_value(self):
        sample = _sample(100, frequency=900)
        self.assertEqual(history.metric_value(sample, "frequency"), 900)
        self.assertIsNone(history.metric_value(dict(sample, power=None), "efficiency"))
        points = history.fleet_points(
            [_sample(100, frequency=900), _sample(100, ip="b", frequency=1000)],
            "frequency",
        )
        self.assertEqual(points[0]["value"], 950)

    def test_an_unknown_metric_falls_back_to_good_hashrate(self):
        samples = [_sample(100), _sample(700)]
        self.assertEqual(
            history.summarize(samples, "nonsense"),
            history.summarize(samples, "good_hashrate"),
        )
        self.assertEqual(history._downsample([], 3600), [])
