"""Exercise the local desktop page with Chrome and the real settings bridge."""

import math
import os
import time
import unittest
from pathlib import Path
from unittest import mock

import boards
import config
import dashboard
import history
from test_dashboard import temp_config
from test_dashboard_paths import GAMMA_INFO


@unittest.skipUnless(os.getenv("GROUNDHOG_UI_TESTS") == "1", "Optional browser checks")
class SettingsBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        driver = sync_playwright().start()
        cls.addClassCleanup(driver.stop)
        cls.browser = driver.chromium.launch(channel="chrome")
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        miners = [
            config.new_miner_record(
                "Bitaxe",
                f"192.0.2.{i}",
                name,
                config.get_default_config(),
                board=boards.board_named(board),
                mode=mode,
            )
            for i, (name, board, mode) in enumerate(
                [
                    ("Alpha", "601", "balanced"),
                    ("Bravo", "601", "balanced"),
                    ("Charlie", "601", "max_hashrate"),
                    ("Delta", "402", "balanced"),
                ],
                1,
            )
        ]
        miners[1].update(enabled=False, max_watts=25)
        self.enterContext(temp_config(miners))
        self.enterContext(
            mock.patch.object(dashboard, "local_ipv4", return_value="192.0.2.1")
        )
        self.app = dashboard.TunerDashboard()
        self.app.load_rows()
        bridge = dashboard.DashboardApi(self.app)
        page = self.page = self.browser.new_page(offline=True)
        self.addCleanup(page.close)
        page.set_default_timeout(3000)
        self.errors = []
        page.on("pageerror", lambda exc: self.errors.append(str(exc)))
        page.expose_function("readTuner", bridge.get_autotuner_settings)
        page.expose_function("saveTuner", bridge.save_autotuner_settings)
        page.expose_function("saveEdit", bridge.edit_miner)
        page.expose_function("snapshot", bridge.get_snapshot)
        page.expose_function("readHistory", bridge.get_history)
        page.goto(Path(__file__).with_name("web").joinpath("index.html").as_uri())
        page.evaluate("""async () => {
            window.pywebview = { api: {get_autotuner_settings: readTuner,
                get_history: readHistory, save_autotuner_settings: saveTuner, get_snapshot: snapshot} };
            await poll();
        }""")

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def select(self, index):
        self.page.locator("#tuner-list button").nth(index).click()

    def test_fleet_confirmation_keeps_the_roster_from_before_the_prompt(self):
        p = self.page
        bridge = dashboard.DashboardApi(self.app)
        launches = []

        def command(method, *args):
            with mock.patch.object(
                dashboard.threading.Thread, "start", side_effect=RuntimeError("refused")
            ) as start:
                result = getattr(bridge, method)(*args)
                launches.append(start.call_count)
                return result

        p.expose_function("fleetCommand", command)
        p.evaluate("""() => {
            for (const method of ["reset_baseline", "restart_all_miners"]) {
                window.pywebview.api[method] = (...args) => fleetCommand(method, ...args);
            }
        }""")
        for button in ("#reset", "#restart-all"):
            with self.subTest(button=button):
                p.click("#settings-open")
                p.click(button)
                p.wait_for_selector("#confirm-ok")
                # A new row at the same address, even with the same board.
                saved = config.load_config()
                previous = saved["miners"].pop()
                config.save_config(saved)
                saved["miners"].append(previous)
                config.save_config(saved)
                self.app.load_rows()
                p.evaluate("poll()")
                p.click("#confirm-ok")
                p.wait_for_selector("#notice")
                message = p.inner_text("#notice-message")
                p.click("#notice-ok")
                self.assertEqual(launches[-1], 0)
                self.assertIn("changed", message)

    def test_partial_history_draws_only_miners_with_recorded_points(self):
        saved = config.load_config()
        saved["miners"][2]["ip"] = "constructor"
        config.save_config(saved)
        now = int(time.time())
        history.record_samples(
            [
                {"ip": ip, "ts": now, "good_hashrate": 900, "settled": 1}
                for ip in ("192.0.2.1", "192.0.2.2", "192.0.2.99")
            ]
        )
        p = self.page
        p.click("#tab-history")
        p.wait_for_selector("#history-kpis .kpi")
        self.assertIn("all saved miners", p.inner_text("#history-kpis"))
        legend = p.locator("#trend-legend button")
        self.assertEqual(legend.all_text_contents(), ["Alpha", "Bravo"])
        self.assertEqual(p.locator("#trend-chart svg .series").count(), 2)
        legend.first.click()
        p.wait_for_function("() => !historyState.loading")
        self.assertEqual(p.input_value("#history-miner"), "192.0.2.1")
        self.assertIn("900", p.inner_text("#history-kpis"))

    def open_empty_history(self):
        self.page.click("#tab-history")
        self.page.wait_for_function("() => !historyState.loading")

    def test_history_chart_handles_roundoff_between_constant_buckets(self):
        self.open_empty_history()
        # Three identical readings and one later reading average to adjacent
        # floats. Stop a non-advancing tick loop before it hangs the browser.
        ip = "192.0.2.1"
        history.record_samples(
            [
                {
                    "ip": ip,
                    "ts": 1700000000 + t,
                    "power": 25.4,
                    "hashrate": 1000,
                    "settled": 1,
                }
                for t in (0, 600, 1200, 720000)
            ]
        )
        data = self.app.get_history({"ip": ip, "period": "all", "metric": "efficiency"})
        self.assertEqual(len(data["series"][ip]), 2)
        low, high = sorted(value for _, value in data["series"][ip])
        self.assertAlmostEqual(low, 25.4)
        self.assertEqual(math.nextafter(low, math.inf), high)
        self.page.evaluate(
            """data => {
                const original = Number.prototype.toFixed;
                let calls = 0;
                try {
                    Number.prototype.toFixed = function (digits) {
                        if (++calls > 32) throw Error("History axis did not advance");
                        return original.call(this, digits);
                    };
                    if (!renderHistory(data)) throw Error("History chart failed to render");
                } finally {
                    Number.prototype.toFixed = original;
                }
            }""",
            data,
        )
        self.assertEqual(self.page.locator("#trend-chart .series").count(), 1)
        self.assert_history_axis()

    def assert_history_axis(self):
        labels = self.page.locator('#trend-chart .tick text[text-anchor="end"]')
        values = labels.all_text_contents()
        self.assertGreaterEqual(len(values), 2)
        self.assertLessEqual(len(values), 8)
        self.assertEqual(len(set(values)), len(values), values)
        self.assertTrue(
            self.page.evaluate("""() => {
                const {chart, series} = historyState.geometry;
                return series.every(item => item.points.every(([, value]) => {
                    const y = chart.y(value);
                    return y >= chart.margin.top - 0.01 && y <= chart.plotBottom + 0.01;
                }));
            }""")
        )
        return values

    def test_history_chart_distinguishes_narrow_ranges_in_display_units(self):
        self.open_empty_history()
        p = self.page
        ip = "192.0.2.1"
        for metric, low, high, unit, digits, expected in (
            ("good_hashrate", 900.1, 900.4, "GH/s", 1, [900.1, 900.2, 900.3, 900.4]),
            ("good_hashrate", 1120, 1121, "TH/s", 2, [1.12, 1.13]),
            ("frequency", 700, 701, "MHz", 0, [700, 701]),
            ("efficiency", 25.4, 25.401, "J/TH", 2, [25.4, 25.41]),
            ("good_hashrate", 700, 900, "GH/s", 0, [700, 750, 800, 850, 900]),
        ):
            with self.subTest(metric=metric, low=low):
                history.record_samples(
                    [
                        {
                            "ip": ip,
                            "ts": 1700000000 + index * 600,
                            "hashrate": 1000,
                            "settled": 1,
                            "power" if metric == "efficiency" else metric: value,
                        }
                        for index, value in enumerate((low, high))
                    ]
                )
                data = self.app.get_history(
                    {"ip": ip, "period": "all", "metric": metric}
                )
                self.assertTrue(p.evaluate("data => renderHistory(data)", data))
                self.assertIn(unit, p.inner_text("#trend-sub"))
                self.assertEqual(
                    self.assert_history_axis(),
                    p.evaluate(
                        "([ticks, digits]) => ticks.map(n => formatValue(n, digits))",
                        [expected, digits],
                    ),
                )

    def open_miner_history(self):
        now = int(time.time())
        history.record_samples(
            [
                {"ip": "192.0.2.1", "ts": now, "good_hashrate": 900, "settled": 1},
                {"ip": "192.0.2.2", "ts": now, "good_hashrate": 500, "settled": 1},
            ]
        )
        p = self.page
        p.click("#tab-history")
        p.wait_for_selector("#history-kpis .kpi")
        p.select_option("#history-miner", "192.0.2.1")
        p.wait_for_function("() => !historyState.loading")
        self.assertIn("900", p.inner_text("#history-kpis"))
        self.assertTrue(p.is_visible("#trend-chart svg"))
        return p

    def reload_with_saved_history_miner(self):
        p = self.open_miner_history()
        p.reload()
        return p

    def test_history_restored_miner_survives_first_read_failure_and_timeout(self):
        p = self.reload_with_saved_history_miner()
        p.clock.install()
        p.evaluate("""() => {
            window.requestsSeen = [];
            window.pywebview = {api: {get_history: async filters => {
                const attempt = requestsSeen.push(filters.ip);
                if (attempt === 1) throw Error('first read failed');
                const data = await readHistory(filters);
                return new Promise(resolve => {
                    if (attempt === 2) window.finishSlowRead = () => resolve(data);
                    else window.finishRetry = () => resolve(data);
                });
            }}};
        }""")
        picker = p.locator("#history-miner")
        p.click("#tab-history")
        p.wait_for_selector("#history-retry")
        self.assertEqual(p.evaluate("requestsSeen"), ["192.0.2.1"])
        self.assertIn("could not be read", p.inner_text("#history-message"))
        self.assertEqual(picker.input_value(), "192.0.2.1")
        self.assertEqual(
            picker.locator("option").all_text_contents(), ["All miners", "192.0.2.1"]
        )
        self.assertFalse(p.is_visible("#history-kpis"))
        p.click("#history-retry")
        p.wait_for_function("() => !!window.finishSlowRead")
        p.clock.fast_forward(15000)
        self.assertTrue(p.is_visible("#history-retry"))
        self.assertIn("Still waiting", p.inner_text("#history-message"))
        self.assertEqual(picker.input_value(), "192.0.2.1")
        p.click("#history-retry")
        p.wait_for_function("() => !!window.finishRetry")
        self.assertEqual(p.evaluate("requestsSeen"), ["192.0.2.1"] * 3)
        p.evaluate("finishSlowRead()")
        self.assertFalse(p.is_visible("#history-kpis"))
        self.assertEqual(picker.locator("option:checked").text_content(), "192.0.2.1")
        p.evaluate("finishRetry()")
        p.wait_for_selector("#trend-chart svg")
        self.assertEqual(picker.input_value(), "192.0.2.1")
        self.assertEqual(picker.locator("option:checked").text_content(), "Alpha")
        self.assertIn("900", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_can_choose_all_miners_before_first_success(self):
        p = self.reload_with_saved_history_miner()
        p.clock.install()
        p.evaluate("""() => {
            window.requestsSeen = [];
            window.pywebview = {api: {get_history: async filters => {
                requestsSeen.push(filters.ip);
                const data = await readHistory(filters);
                if (!filters.ip) return data;
                return new Promise(resolve => { window.finishOld = () => resolve(data); });
            }}};
        }""")
        picker = p.locator("#history-miner")
        p.click("#tab-history")
        p.wait_for_function("() => !!window.finishOld")
        self.assertEqual(picker.input_value(), "192.0.2.1")
        picker.select_option("")
        self.assertEqual(picker.input_value(), "")
        self.assertEqual(
            p.evaluate("JSON.parse(localStorage.getItem(FILTER_KEY)).ip"), ""
        )
        self.assertEqual(p.evaluate("requestsSeen"), ["192.0.2.1"])
        p.clock.fast_forward(15000)
        p.wait_for_selector("#trend-chart svg")
        p.evaluate("finishOld()")
        self.assertEqual(p.evaluate("requestsSeen"), ["192.0.2.1", ""])
        self.assertEqual(picker.input_value(), "")
        self.assertEqual(p.locator("#trend-chart path.series").count(), 2)
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_missing_restored_miner_normalizes_to_all_on_success(self):
        p = self.reload_with_saved_history_miner()
        saved = config.load_config()
        saved["miners"] = [
            miner for miner in saved["miners"] if miner["ip"] != "192.0.2.1"
        ]
        config.save_config(saved)
        p.evaluate("""() => {
            window.pywebview = {api: {get_history: async filters => {
                const data = await readHistory(filters);
                return new Promise(resolve => { window.finishRead = () => resolve(data); });
            }}};
        }""")
        picker = p.locator("#history-miner")
        p.click("#tab-history")
        p.wait_for_function("() => !!window.finishRead")
        self.assertEqual(picker.input_value(), "192.0.2.1")
        p.evaluate("finishRead()")
        p.wait_for_selector("#trend-chart svg")
        self.assertEqual(picker.input_value(), "")
        self.assertEqual(picker.locator("option:checked").text_content(), "All miners")
        self.assertEqual(
            picker.locator("option").all_text_contents(),
            ["All miners", "Bravo", "Charlie", "Delta"],
        )
        self.assertEqual(
            p.evaluate("JSON.parse(localStorage.getItem(FILTER_KEY)).ip"), ""
        )
        self.assertEqual(p.locator("#trend-chart path.series").count(), 1)

    def test_history_draws_a_large_fleet_after_showing_one_miner(self):
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.pywebview.api.get_history = async filters => {
                const data = await readHistory(filters);
                if (filters.ip) return data;
                // Expand a real bridge reply without writing a fleet-sized SQLite fixture.
                const seeds = data.miners.slice(0, 2).map(miner => data.series[miner.ip][0][1]);
                const miners = Array.from({length: 400}, (_, i) => ({
                    ip: `miner-${i}.example`, name: `Miner ${i}`, slot: i % 8,
                }));
                miners.splice(0, 2, ...data.miners.slice(0, 2));
                const last = data.last;
                const interval = data.sample_minutes * 60;
                const first = last - 359 * interval;
                const series = Object.fromEntries(miners.map((miner, i) => [miner.ip,
                    Array.from({length: 360}, (_, j) => [first + j * interval,
                        i === 399 && j === 359 ? 1750 : seeds[i % 2]]),
                ]));
                return {...data, miners, series, first, last, hours: 60,
                    sample_count: 360, settled_count: 360, typical: 280000,
                    best: {value: 281250, ts: last, ip: null}};
            };
        }""")
        p.select_option("#history-miner", "")
        p.wait_for_function("() => !historyState.loading")
        chart = p.locator("#trend-chart svg")
        self.assertEqual(chart.locator("path.series").count(), 400, self.errors)
        self.assertTrue(chart.is_visible())
        self.assertEqual(p.locator("#trend-legend button").count(), 400)
        self.assertEqual(p.input_value("#history-miner"), "")
        self.assertFalse(p.is_visible("#history-status"))
        self.assertIn("TH/s", p.inner_text("#trend-sub"))
        self.assertEqual(
            p.locator("#history-kpis .kpi-label").first.text_content(),
            "Best fleet total",
        )
        self.assertEqual(
            p.locator("#history-kpis .kpi-value").first.text_content(),
            p.evaluate("formatValue(281.25, 2) + 'TH/s'"),
        )
        self.assertEqual(
            chart.locator('.tick text[text-anchor="end"]').all_text_contents(),
            p.evaluate("[0.5, 0.75, 1, 1.25, 1.5, 1.75].map(n => formatValue(n, 2))"),
        )
        self.assertTrue(
            p.evaluate("""() => {
            const chart = document.querySelector('#trend-chart');
            return chart.clientWidth > 320 && chart.firstChild.viewBox.baseVal.width === chart.clientWidth;
        }""")
        )

    def test_history_failed_replacement_stays_hidden_and_retries_inline(self):
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.realDrawLineChart = drawLineChart;
            window.pywebview.api.get_history = async filters => {
                const data = await readHistory(filters);
                return new Promise(resolve => { window.finishRead = () => resolve(data); });
            };
            drawLineChart = () => {
                window.figuresDuringDraw = getComputedStyle($('history-kpis')).visibility;
                throw new Error('renderer failed');
            };
        }""")
        p.select_option("#history-miner", "")
        p.wait_for_function("() => !!window.finishRead")
        p.evaluate("showNotice({message: 'Another action'}); finishRead()")
        p.wait_for_function("() => !historyState.loading")
        self.assertFalse(p.is_visible("#trend-chart"))
        self.assertFalse(p.is_visible("#history-kpis"))
        self.assertEqual(p.evaluate("figuresDuringDraw"), "hidden")
        self.assertTrue(p.is_visible("#notice"))
        self.assertEqual(p.inner_text("#notice-message"), "Another action")
        p.click("#notice-ok")
        self.assertTrue(p.is_visible("#history-retry"))
        self.assertIn("could not be displayed", p.inner_text("#history-message"))
        self.assertEqual(p.input_value("#history-miner"), "")
        self.assertEqual(
            p.evaluate("JSON.parse(localStorage.getItem(FILTER_KEY)).ip"), ""
        )
        self.assertTrue(p.evaluate("!historyState.data && !historyState.geometry"))
        p.evaluate("""() => {
            drawLineChart = realDrawLineChart;
            window.pywebview.api.get_history = readHistory;
        }""")
        p.click("#history-retry")
        p.wait_for_selector("#trend-chart svg")
        self.assertEqual(p.locator("#trend-chart .series").count(), 2)
        self.assertEqual(
            p.locator("#history-kpis .kpi-label").first.text_content(),
            "Best fleet total",
        )
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_failed_cached_redraw_can_retry_inline(self):
        for redraw in ("resize", "tab return"):
            with self.subTest(redraw=redraw):
                p = self.open_miner_history()
                if redraw == "tab return":
                    p.click("#tab-miners")
                p.evaluate("""() => {
                    window.realDrawLineChart = drawLineChart;
                    window.redrawAttempted = false;
                    drawLineChart = () => {
                        window.redrawAttempted = true;
                        throw new Error('cached renderer failed');
                    };
                }""")
                try:
                    if redraw == "resize":
                        p.set_viewport_size({"width": 850, "height": 500})
                    else:
                        p.click("#tab-history")
                    p.wait_for_function("() => redrawAttempted")
                    self.assertFalse(p.is_visible("#trend-chart"))
                    self.assertFalse(p.is_visible("#history-kpis"))
                    self.assertTrue(p.is_visible("#history-retry"))
                    self.assertEqual(p.input_value("#history-miner"), "192.0.2.1")
                finally:
                    p.evaluate("drawLineChart = realDrawLineChart; undefined")
                p.click("#history-retry")
                p.wait_for_selector("#trend-chart svg")
                self.assertIn("900", p.inner_text("#history-kpis"))
                self.assertFalse(p.is_visible("#history-status"))

    def test_history_rejected_filter_never_shows_another_miners_readings(self):
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.pywebview.api.get_history = async () => { throw new Error('offline'); };
        }""")
        p.select_option("#history-miner", "192.0.2.2")
        p.wait_for_function("() => !historyState.loading")
        self.assertEqual(p.input_value("#history-miner"), "192.0.2.2")
        self.assertFalse(p.is_visible("#history-kpis"), p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#trend-chart"))
        self.assertIn("could not", p.inner_text("#history-status"))
        p.click("#tab-miners")
        p.click("#tab-history")
        p.wait_for_function("() => !historyState.loading")
        self.assertFalse(p.is_visible("#history-kpis"))
        self.assertFalse(p.is_visible("#trend-chart"))
        p.evaluate("() => { window.pywebview.api.get_history = readHistory; }")
        p.click("#history-retry")
        p.wait_for_selector("#trend-chart svg")
        self.assertIn("500", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_retry_replaces_a_lost_read_without_timer_pileup(self):
        self.page.clock.install()
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.reads = [];
            window.pywebview.api.get_history = async filters => {
                const data = await readHistory(filters);
                return new Promise(resolve => reads.push(() => resolve(data)));
            };
        }""")
        p.click('[data-period="all"]')
        p.wait_for_function("() => reads.length === 1")
        self.assertFalse(p.is_visible("#history-kpis"))
        p.set_viewport_size({"width": 850, "height": 500})
        p.clock.run_for(15000)
        self.assertFalse(p.is_visible("#trend-chart"))
        self.assertTrue(p.is_visible("#history-retry"), p.inner_text("#history-status"))
        p.clock.fast_forward(180000)
        self.assertEqual(p.evaluate("reads.length"), 1)
        p.click("#history-retry")
        p.wait_for_function("() => reads.length === 2")
        p.evaluate("reads[0]()")
        self.assertFalse(p.is_visible("#history-kpis"))
        p.evaluate("reads[1]()")
        p.wait_for_selector("#trend-chart svg")
        self.assertIn("900", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_redraw_failure_during_a_lost_refresh_can_recover(self):
        self.page.clock.install()
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.pywebview.api.get_history = () => new Promise(resolve => {
                const old = {...historyState.data, typical: 777};
                window.releaseOld = () => resolve(old);
            });
            loadHistory();
            const draw = drawLineChart;
            try {
                drawLineChart = () => { throw Error('redraw failed'); };
                renderHistory(historyState.data);
            } finally {
                drawLineChart = draw;
                window.pywebview.api.get_history = readHistory;
            }
        }""")
        self.assertFalse(p.is_visible("#trend-chart"))
        self.assertIn("could not be displayed", p.inner_text("#history-message"))
        p.clock.run_for(15000)
        self.assertNotIn("last successful", p.inner_text("#history-message"))
        self.assertTrue(p.is_enabled("#history-retry"))
        p.click("#history-retry")
        p.wait_for_selector("#trend-chart svg")
        p.evaluate("releaseOld()")
        self.assertEqual(p.evaluate("historyState.data.typical"), 900)
        self.assertNotIn("777", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_database_error_keeps_matching_data_until_timer_recovers(self):
        self.page.clock.install()
        p = self.open_miner_history()
        failure = dashboard.sqlite3.OperationalError("locked <b>locally</b>")
        with mock.patch.object(history, "period_samples", side_effect=failure):
            p.evaluate("loadHistory()")
        self.assertIn("locked <b>locally</b>", p.inner_text("#history-message"))
        self.assertIn("last successful", p.inner_text("#history-message"))
        self.assertTrue(p.is_visible("#history-retry"))
        self.assertTrue(p.is_visible("#trend-chart svg"))
        self.assertIn("900", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#notice"))
        p.clock.fast_forward(60000)
        p.wait_for_selector("#history-status", state="hidden")
        self.assertIn("900", p.inner_text("#history-kpis"))

    def test_history_timeout_loads_only_latest_queued_selection(self):
        self.page.clock.install()
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.requestsSeen = [];
            window.pywebview.api.get_history = async filters => {
                requestsSeen.push(filters);
                const data = await readHistory(filters);
                if (filters.period === 'all') {
                    await new Promise(resolve => { window.finishRead = resolve; });
                }
                return data;
            };
        }""")
        p.click('[data-period="all"]')
        p.wait_for_function("() => !!window.finishRead")
        p.click('[data-period="24h"]')
        p.select_option("#history-miner", "192.0.2.2")
        self.assertEqual(p.evaluate("requestsSeen.length"), 1)
        p.clock.fast_forward(15000)
        p.wait_for_function("() => !historyState.loading")
        self.assertEqual(p.evaluate("requestsSeen.length"), 2)
        self.assertEqual(p.evaluate("requestsSeen[1].period"), "24h")
        self.assertIn("500", p.inner_text("#history-kpis"))
        p.evaluate("finishRead()")
        p.wait_for_function("() => !historyState.loading")
        self.assertEqual(p.input_value("#history-miner"), "192.0.2.2")
        self.assertIn("500", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#history-status"))

    def test_history_slow_reply_without_retry_still_renders(self):
        self.page.clock.install()
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.pywebview.api.get_history = async filters => {
                const data = await readHistory(filters);
                return new Promise(resolve => { window.finishRead = () => resolve(data); });
            };
        }""")
        p.select_option("#history-miner", "192.0.2.2")
        p.wait_for_function("() => !!window.finishRead")
        p.clock.fast_forward(15000)
        self.assertTrue(p.is_visible("#history-retry"))
        p.evaluate("finishRead()")
        p.wait_for_selector("#trend-chart svg")
        self.assertIn("500", p.inner_text("#history-kpis"))
        self.assertFalse(p.is_visible("#history-status"))

    def test_hidden_history_error_does_not_take_over_a_newer_notice(self):
        p = self.open_miner_history()
        p.evaluate("""() => {
            window.pywebview.api.get_history = () => new Promise(resolve => {
                window.finishRead = () => resolve({ok: false, message: 'Read failed',
                    notice: {title: 'History', message: 'Read failed'}});
            });
        }""")
        p.select_option("#history-miner", "192.0.2.2")
        p.click("#tab-miners")
        p.evaluate("showNotice({message: 'Another action'}); finishRead()")
        p.wait_for_function("() => !historyState.loading")
        self.assertEqual(p.inner_text("#notice-message"), "Another action")
        p.click("#notice-ok")
        p.evaluate("window.pywebview = null")
        p.click("#tab-history")
        self.assertFalse(p.is_visible("#history-kpis"))
        self.assertTrue(p.is_visible("#history-retry"))
        p.evaluate("() => { window.pywebview = {api: {get_history: readHistory}}; }")
        p.click("#history-retry")
        p.wait_for_selector("#trend-chart svg")
        self.assertIn("500", p.inner_text("#history-kpis"))

    def test_slow_history_read_and_cached_redraw_keep_the_latest_filters(self):
        p = self.page
        p.evaluate("""() => {
            window.requestsSeen = [];
            window.pywebview.api.get_history = async filters => {
                requestsSeen.push(filters);
                if (requestsSeen.length === 2) {
                    await new Promise(resolve => { window.finishRead = resolve; });
                }
                return readHistory(filters);
            };
        }""")
        p.click("#tab-history")
        p.wait_for_selector("#history-kpis .kpi")
        self.assertIn("all saved miners", p.inner_text("#history-kpis"))
        p.click('[data-period="all"]')
        p.wait_for_function("() => !!window.finishRead")
        p.click('[data-period="24h"]')
        p.click('[data-metric="efficiency"]')
        p.select_option("#history-miner", "192.0.2.1")
        p.click("#tab-miners")
        p.click("#tab-history")
        p.evaluate("finishRead()")
        p.wait_for_function("() => requestsSeen.length >= 3 && !historyState.loading")
        self.assertEqual(
            p.evaluate("requestsSeen.at(-1)"),
            {"ip": "192.0.2.1", "period": "24h", "metric": "efficiency"},
        )
        self.assertEqual(p.input_value("#history-miner"), "192.0.2.1")
        self.assertEqual(p.inner_text("#trend-title"), "Efficiency over time")

    def open_miner_save_form(self, dialog):
        p = self.page
        if dialog == "edit":
            # Target the visible part of the row. Scrolling a clipped cell
            # fully into view can dismiss its menu after the right-click.
            p.locator('#miner-body tr[data-ip="192.0.2.1"] td').first.click(
                button="right", position={"x": 20, "y": 25}
            )
            p.click('[data-menu="edit"]')
        else:
            p.evaluate("openTuner()")

    def hold_miner_save_for_repeat_test(self, dialog):
        p = self.page
        p.evaluate(
            """dialog => {
                window.saveRequests = [];
                const method = dialog === 'edit' ? 'edit_miner' : 'save_autotuner_settings';
                pywebview.api[method] = () => new Promise(resolve => saveRequests.push(resolve));
            }""",
            dialog,
        )
        p.evaluate("""() => {
            window.lastEnterRepeats = null;
            document.addEventListener('keydown', event => {
                if (event.key === 'Enter') window.lastEnterRepeats = event.repeat;
            }, true);
        }""")
        self.open_miner_save_form(dialog)

    def test_miner_save_enter_repeat_cannot_close_pending_form(self):
        p = self.page
        for dialog, field in (("edit", "#edit-name"), ("tuner", "#tune-min_freq")):
            with self.subTest(dialog=dialog):
                self.hold_miner_save_for_repeat_test(dialog)
                close = p.locator(f"#{dialog}-form button[data-close]")
                p.focus(field)
                try:
                    p.keyboard.down("Enter")
                    self.assertEqual(p.evaluate("saveRequests.length"), 1)
                    self.assertTrue(
                        close.evaluate("el => el === document.activeElement")
                    )
                    p.keyboard.down("Enter")
                    self.assertTrue(p.evaluate("lastEnterRepeats"))
                finally:
                    p.keyboard.up("Enter")
                self.assertTrue(
                    p.is_visible(f"#{dialog}"), "Repeat closed a pending save"
                )
                self.assertEqual(p.evaluate("saveRequests.length"), 1)
                self.assertTrue(close.evaluate("el => el === document.activeElement"))
                p.keyboard.press("Enter")
                self.assertFalse(p.evaluate("lastEnterRepeats"))
                self.assertFalse(p.is_visible(f"#{dialog}"))
                self.assertEqual(p.evaluate("saveRequests.length"), 1)

    def test_miner_save_enter_repeat_cannot_retry_after_dismissing_notice(self):
        p = self.page
        for dialog in ("edit", "tuner"):
            with self.subTest(dialog=dialog):
                self.hold_miner_save_for_repeat_test(dialog)
                p.click(f"#{dialog}-submit")
                self.assertEqual(p.evaluate("saveRequests.length"), 1)
                p.evaluate("showNotice({message: 'An unrelated notice.'})")
                p.evaluate("saveRequests[0]({ok: false, message: 'Save refused.'})")
                p.wait_for_selector(f"#{dialog}-error:not(:empty)")
                self.assertEqual(p.evaluate("document.activeElement.id"), "notice-ok")
                try:
                    p.keyboard.down("Enter")
                    self.assertFalse(p.is_visible("#notice"))
                    self.assertEqual(
                        p.evaluate("document.activeElement.id"), f"{dialog}-submit"
                    )
                    p.keyboard.down("Enter")
                    self.assertTrue(p.evaluate("lastEnterRepeats"))
                finally:
                    p.keyboard.up("Enter")
                try:
                    self.assertEqual(
                        p.evaluate("saveRequests.length"),
                        1,
                        "Repeat retried a refused save",
                    )
                    self.assertEqual(
                        p.evaluate("document.activeElement.id"), f"{dialog}-submit"
                    )
                    p.keyboard.press("Enter")
                    self.assertFalse(p.evaluate("lastEnterRepeats"))
                    self.assertEqual(p.evaluate("saveRequests.length"), 2)
                    p.evaluate("saveRequests[1]({ok: true})")
                    p.wait_for_selector(f"#{dialog}", state="hidden")
                finally:
                    if p.is_visible(f"#{dialog}"):
                        p.keyboard.press("Escape")

    def test_miner_save_with_committed_write_and_held_reply(self):
        p = self.page
        p.clock.install()
        for dialog, field, value, key, saved in (
            ("edit", "#edit-name", "Changed", "nickname", "Changed"),
            ("tuner", "#tune-max_watts", "30", "max_watts", 30),
        ):
            with self.subTest(dialog=dialog):
                p.evaluate(
                    """dialog => {
                        window.heldSaves = [];
                        window.saveCalls = 0;
                        const holdReply = async (...args) => {
                            saveCalls++;
                            const result = await (dialog === 'edit' ? saveEdit : saveTuner)(...args);
                            return new Promise(resolve => heldSaves.push(() => resolve(result)));
                        };
                        pywebview.api[dialog === 'edit' ? 'edit_miner' : 'save_autotuner_settings'] = holdReply;
                    }""",
                    dialog,
                )
                self.open_miner_save_form(dialog)
                p.fill(field, value)
                p.click(f"#{dialog}-submit")
                p.wait_for_function("heldSaves.length === 1")
                self.assertEqual(config.get_miners()[0][key], saved)
                self.assertEqual(p.inner_text(f"#{dialog}-error"), "")
                p.clock.run_for(15_000)
                try:
                    self.assertIn("Could not confirm", p.inner_text(f"#{dialog}-error"))
                    self.assertTrue(p.is_disabled(f"#{dialog}-submit"))
                    self.assertTrue(p.is_disabled(field))
                    p.evaluate("id => $(id + '-form').requestSubmit()", dialog)
                    self.assertEqual(p.evaluate("saveCalls"), 1)
                finally:
                    p.get_by_role("button", name="Close", exact=True).click()
                # Stand in for the desktop's regular snapshot poll.
                p.evaluate("poll()")
                self.open_miner_save_form(dialog)
                actual = p.input_value(field)
                self.assertEqual(float(actual) if dialog == "tuner" else actual, saved)
                p.fill(field, "New draft" if dialog == "edit" else "31")
                p.evaluate("""async () => {
                    window.latePolls = 0;
                    pywebview.api.get_snapshot = (...args) => {
                        latePolls++;
                        return snapshot(...args);
                    };
                    heldSaves[0]();
                    await new Promise(requestAnimationFrame);
                }""")
                with self.subTest(stage="late reply"):
                    self.assertEqual(p.evaluate("latePolls"), 0)
                self.assertTrue(p.is_visible(f"#{dialog}"))
                self.assertTrue(p.is_enabled(field))
                self.assertEqual(
                    p.input_value(field), "New draft" if dialog == "edit" else "31"
                )
                self.assertEqual(p.inner_text(f"#{dialog}-error"), "")
                p.keyboard.press("Escape")

    def test_miner_save_keyboard_pending_and_refusal_at_short_height(self):
        p = self.page
        p.set_viewport_size({"width": 800, "height": 450})
        for dialog, field, value, key, focused in (
            ("edit", "#edit-name", "Changed", "nickname", "#edit-name"),
            ("tuner", "#tune-max_watts", "30", "max_watts", "#tune-min_freq"),
        ):
            with self.subTest(dialog=dialog):
                p.evaluate(
                    """dialog => {
                        const submit = dialog === 'edit' ? saveEdit : saveTuner;
                        pywebview.api[dialog === 'edit' ? 'edit_miner' : 'save_autotuner_settings'] =
                            (...args) => new Promise(resolve => {
                                window.releaseMinerReply = () => resolve(submit(...args));
                            });
                    }""",
                    dialog,
                )
                self.open_miner_save_form(dialog)
                p.fill(field, value)
                original = config.get_miners()[0][key]
                p.focus(focused)
                p.keyboard.press("Enter")
                self.assertTrue(p.is_disabled(f"#{dialog}-submit"))
                p.evaluate(
                    "new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
                )
                for keypress in (None, "Tab", "Shift+Tab"):
                    with self.subTest(keypress=keypress):
                        if keypress:
                            p.keyboard.press(keypress)
                        self.assertEqual(
                            p.evaluate(
                                "document.activeElement.getAttribute('data-close')"
                            ),
                            dialog,
                            p.evaluate(
                                "document.activeElement.tagName + '#' + document.activeElement.id"
                            ),
                        )
                with mock.patch.object(
                    config, "_write_config", side_effect=PermissionError
                ):
                    p.evaluate("releaseMinerReply()")
                    p.wait_for_selector(f"#{dialog}-error:not(:empty)")
                self.assertEqual(config.get_miners()[0][key], original)
                self.assertTrue(p.is_visible(f"#{dialog}"))
                self.assertIn("file access", p.inner_text(f"#{dialog}-error"))
                try:
                    self.assertEqual(
                        p.get_by_role("alert").get_attribute("id"), f"{dialog}-error"
                    )
                    for selector in (f"#{dialog}-error", f"#{dialog}-submit"):
                        with self.subTest(selector=selector):
                            box = p.locator(selector).bounding_box()
                            form = p.locator(f"#{dialog}-form").bounding_box()
                            self.assertGreaterEqual(box["y"], form["y"], selector)
                            self.assertLessEqual(
                                box["y"] + box["height"],
                                form["y"] + form["height"],
                                selector,
                            )
                    self.assertEqual(
                        p.evaluate("document.activeElement.id"), f"{dialog}-submit"
                    )
                    p.keyboard.press("Enter")
                    self.assertTrue(p.is_disabled(f"#{dialog}-submit"))
                    p.evaluate("releaseMinerReply()")
                    p.wait_for_selector(f"#{dialog}", state="hidden")
                    self.assertEqual(
                        config.get_miners()[0][key],
                        float(value) if dialog == "tuner" else value,
                    )
                finally:
                    if p.is_visible(f"#{dialog}"):
                        p.locator(f"#{dialog}-form button[data-close]").click()

    def test_miner_save_feedback_does_not_take_focus_from_a_notice(self):
        p = self.page
        p.set_viewport_size({"width": 800, "height": 450})
        p.clock.install()
        p.evaluate("""() => {
            pywebview.api.save_autotuner_settings = () => new Promise(resolve => {
                window.refuseSave = () => resolve({ok: false, message: 'Save refused.'});
            });
        }""")
        p.evaluate("openTuner()")
        p.press("#tune-min_freq", "Enter")
        p.evaluate("showNotice({message: 'A different notice.'})")
        p.clock.run_for(15_000)
        p.keyboard.press("Shift+Tab")
        self.assertEqual(p.evaluate("document.activeElement.id"), "notice-ok")
        p.keyboard.press("Escape")
        with self.subTest(stage="still pending"):
            self.assertEqual(
                p.evaluate("document.activeElement.getAttribute('data-close')"), "tuner"
            )
        p.evaluate("showNotice({message: 'Another notice.'})")
        p.evaluate("refuseSave()")
        self.assertEqual(p.evaluate("document.activeElement.id"), "notice-ok")
        p.keyboard.press("Escape")
        self.assertEqual(p.evaluate("document.activeElement.id"), "tuner-submit")
        self.assertEqual(p.inner_text("#tuner-error"), "Save refused.")
        self.assertGreaterEqual(p.locator("#tuner-error").bounding_box()["y"], 0)
        self.assertLessEqual(p.locator("#tuner-submit").bounding_box()["y"], 450)

    def test_edit_locks_fields_during_board_check_and_restores_them_for_retry(self):
        p = self.page
        p.evaluate("""() => {
            pywebview.api.edit_miner = (...args) => new Promise(resolve => {
                window.finishEdit = () => resolve(saveEdit(...args));
            });
        }""")
        p.locator('#miner-body tr[data-ip="192.0.2.1"] td').first.click(button="right")
        p.click('[data-menu="edit"]')
        p.fill("#edit-ip", "192.0.2.2")  # In use, so no network call.
        p.fill("#edit-name", "New name")
        p.click("#edit-submit")
        self.assertIn("Checking board", p.inner_text("#edit-submit"))
        self.assertEqual(p.locator("#edit-form input:enabled").count(), 0)
        self.assertEqual(p.inner_text("#edit-form button[data-close]"), "Close")
        p.evaluate("finishEdit()")
        p.wait_for_selector("#edit-error:not(:empty)")
        self.assertIn("already exists", p.inner_text("#edit-error"))
        self.assertEqual(p.locator("#edit-form :disabled").count(), 0)
        self.assertEqual(p.inner_text("#edit-form button[data-close]"), "Cancel")
        self.assertEqual(p.input_value("#edit-name"), "New name")
        p.fill("#edit-ip", "192.0.2.1")
        p.click("#edit-submit")
        self.assertIn("Saving", p.inner_text("#edit-submit"))
        p.evaluate("finishEdit()")
        p.wait_for_selector("#edit", state="hidden")
        self.assertEqual(config.get_miners()[0]["nickname"], "New name")

    def test_edit_handles_a_lost_reply_without_claiming_the_write_failed(self):
        p = self.page
        p.evaluate("""() => {
            pywebview.api.edit_miner = async (...args) => {
                await saveEdit(...args);
                throw new Error('Reply lost');
            };
        }""")
        p.locator('#miner-body tr[data-ip="192.0.2.1"] td').first.click(button="right")
        p.click('[data-menu="edit"]')
        p.fill("#edit-name", "Changed")
        p.click("#edit-submit")
        p.wait_for_function("() => !$('edit-submit').disabled")
        self.assertIn("Could not confirm", p.inner_text("#edit-error"))
        self.assertEqual(config.get_miners()[0]["nickname"], "Changed")
        self.assertTrue(p.is_enabled("#edit-name"))
        self.assertTrue(p.is_visible("#edit"))

    def test_late_edit_results_do_not_change_a_reopened_form(self):
        p = self.page
        p.evaluate("""() => {
            window.replies = [];
            window.pywebview.api.edit_miner = async (...args) => {
                const result = await saveEdit(...args);
                return new Promise(resolve => replies.push(() => resolve(result)));
            };
        }""")

        def edit(ip):
            p.locator(f'#miner-body tr[data-ip="{ip}"] td').first.click(button="right")
            p.click('[data-menu="edit"]')

        edit("192.0.2.1")
        p.fill("#edit-ip", "192.0.2.2")  # Already saved: the first reply is an error.
        p.click("#edit-submit")
        p.wait_for_function("() => replies.length === 1")
        p.keyboard.press("Escape")
        edit("192.0.2.1")
        p.fill("#edit-name", "First")
        p.click("#edit-submit")
        p.wait_for_function("() => replies.length === 2")
        p.evaluate("replies.shift()()")
        self.assertEqual(p.text_content("#edit-error"), "")
        self.assertTrue(p.is_disabled("#edit-submit"))
        p.click('button[data-close="edit"]')
        edit("192.0.2.2")
        p.fill("#edit-name", "Second")
        p.evaluate("replies.shift()()")  # A late success must not dismiss this draft.
        self.assertTrue(p.is_visible("#edit"))
        self.assertEqual(p.input_value("#edit-name"), "Second")
        self.assertEqual(config.get_miner_defaults("192.0.2.1")["nickname"], "First")
        p.click("#edit-submit")
        p.wait_for_function("() => replies.length === 1")
        p.evaluate("replies.shift()()")
        p.wait_for_selector("#edit", state="hidden")
        self.assertEqual(config.get_miner_defaults("192.0.2.2")["nickname"], "Second")

    def replace_saved_row(self, ip):
        # Even an identical record at the same address has a new row identity.
        saved = config.load_config()
        self.assertTrue(config.remove_miner(ip))
        self.assertTrue(config.save_config(saved))
        self.app.load_rows()

    def defer_command_with_peer_menu(self, action="remove", *, replaced=False):
        p = self.page
        method = {
            "remove": "remove_miner_address",
            "restart": "restart_miner",
            "reset-miner": "reset_miner_baseline",
        }[action]
        command = getattr(dashboard.DashboardApi(self.app), method)
        launches = []

        def run_command(*args):
            with mock.patch.object(
                dashboard.threading.Thread, "start", side_effect=RuntimeError("refused")
            ) as start:
                result = command(*args)
                launches.append(start.call_count)
                return result

        p.expose_function("rowCommand", run_command)
        p.evaluate(
            """method => {
            pywebview.api[method] = async (...args) => {
                const result = await rowCommand(...args);
                return new Promise(resolve => {
                    window.finishCommand = () => { resolve(result); return result; };
                });
            };
        }""",
            method,
        )
        ip = "192.0.2.1"
        p.locator(f'#miner-body tr[data-ip="{ip}"] td').first.click(button="right")
        p.click(f'[data-menu="{action}"]')
        if replaced:
            self.replace_saved_row(ip)
        p.click("#confirm-ok")
        p.wait_for_function("() => !!window.finishCommand")
        self.assertEqual(launches, [0])
        p.locator('#miner-body tr[data-ip="192.0.2.2"] td').first.click(button="right")
        self.assertFalse(p.is_visible("#notice"))
        self.assertTrue(p.is_visible("#row-menu"))
        result = p.evaluate("finishCommand()")
        self.assertEqual(result["ok"], not replaced)
        if replaced:
            p.wait_for_selector("#notice")
            expected = "not found or changed" if action == "remove" else "changed"
            self.assertIn(expected, p.inner_text("#notice-message"))
            p.wait_for_function("() => !polling")

    def test_a_late_removal_reply_does_not_clear_the_next_row_menu(self):
        p = self.page
        self.defer_command_with_peer_menu()
        self.assertEqual(config.get_miner_defaults("192.0.2.1"), {})
        p.wait_for_selector('#miner-body tr[data-ip="192.0.2.1"]', state="detached")
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertEqual(p.locator("#miner-body tr.selected").count(), 1)
        p.click('[data-menu="edit"]')
        self.assertEqual(p.input_value("#edit-name"), "Bravo")

    def check_refused_command_preserves_peer(self, action, key):
        p = self.page
        before = config.load_config()
        self.defer_command_with_peer_menu(action, replaced=True)
        self.assertEqual(config.load_config(), before)
        self.assertTrue(p.is_visible("#row-menu"))
        p.keyboard.press(key)
        self.assertFalse(p.is_visible("#notice"))
        self.assertTrue(p.is_visible("#row-menu"))
        p.click('[data-menu="edit"]')
        self.assertTrue(p.is_visible("#edit"), p.text_content("#notice-title"))
        self.assertEqual(p.input_value("#edit-ip"), "192.0.2.2")
        self.assertEqual(p.input_value("#edit-name"), "Bravo")
        p.evaluate("() => { pywebview.api.edit_miner = saveEdit; }")
        p.fill("#edit-name", "Edited Bravo")
        p.click("#edit-submit")
        p.wait_for_selector("#edit", state="hidden")
        before["miners"][1]["nickname"] = "Edited Bravo"
        self.assertEqual(config.load_config(), before)

    def test_enter_dismisses_refused_removal_without_clearing_peer_menu(self):
        self.check_refused_command_preserves_peer("remove", "Enter")

    def test_escape_dismisses_refused_removal_without_clearing_peer_menu(self):
        self.check_refused_command_preserves_peer("remove", "Escape")

    def test_a_late_restart_refusal_keeps_the_peer_menu_usable(self):
        self.check_refused_command_preserves_peer("restart", "Enter")

    def test_a_late_reset_refusal_keeps_the_peer_menu_usable(self):
        self.check_refused_command_preserves_peer("reset-miner", "Escape")

    def check_pointer_dismissal_preserves_peer_menu(self, target):
        p = self.page
        self.defer_command_with_peer_menu(replaced=True)
        point = p.evaluate(
            """target => {
                const menu = document.querySelector("#row-menu");
                const item = menu.querySelector('[data-menu="edit"]');
                const ok = document.querySelector("#notice-ok").getBoundingClientRect();
                const {x, y} = target === "ok"
                    ? {x: ok.x + ok.width / 2, y: ok.y + ok.height / 2}
                    : {x: ok.x + ok.width / 2, y: 80};
                const rect = item.getBoundingClientRect();
                menu.style.left = `${menu.offsetLeft + x - rect.x - rect.width / 2}px`;
                menu.style.top = `${menu.offsetTop + y - rect.y - rect.height / 2}px`;
                const moved = item.getBoundingClientRect();
                const dialog = document.querySelector("#notice .dialog").getBoundingClientRect();
                return {x, y, overlaps: x > moved.left && x < moved.right &&
                    y > moved.top && y < moved.bottom, aboveDialog: y < dialog.top};
            }""",
            target,
        )
        self.assertTrue(point["overlaps"])
        if target == "backdrop":
            self.assertTrue(point["aboveDialog"])
        p.mouse.click(point["x"], point["y"])
        self.assertFalse(p.is_visible("#edit"), "Notice click activated the peer Edit")
        self.assertFalse(p.is_visible("#notice"))
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertEqual(
            p.get_attribute("#miner-body tr.selected", "data-ip"), "192.0.2.2"
        )
        p.mouse.click(point["x"], point["y"])
        self.assertTrue(p.is_visible("#edit"))
        self.assertEqual(p.input_value("#edit-ip"), "192.0.2.2")
        self.assertEqual(p.input_value("#edit-name"), "Bravo")

    def test_notice_ok_owns_pointer_over_peer_menu(self):
        self.check_pointer_dismissal_preserves_peer_menu("ok")

    def test_notice_backdrop_owns_pointer_over_peer_menu(self):
        self.check_pointer_dismissal_preserves_peer_menu("backdrop")

    def test_notice_contains_keyboard_focus_over_peer_menu(self):
        p = self.page
        self.defer_command_with_peer_menu(replaced=True)
        for key in ("Shift+Tab", "Tab"):
            p.keyboard.press(key)
            self.assertEqual(p.evaluate("document.activeElement.id"), "notice-ok")
        p.keyboard.press("Enter")
        self.assertFalse(p.is_visible("#notice"))
        self.assertFalse(p.is_visible("#edit"))
        self.assertTrue(p.is_visible("#row-menu"))
        p.click('[data-menu="edit"]')
        self.assertEqual(p.input_value("#edit-ip"), "192.0.2.2")

    def test_notice_owns_escape_and_pointer_over_settings_menu(self):
        p = self.page
        p.click("#settings-open")
        p.evaluate('showNotice({message: "A delayed refusal"})')
        p.keyboard.press("Escape")
        self.assertFalse(p.is_visible("#notice"))
        self.assertTrue(p.is_visible("#settings-menu"))

        item = p.locator("#restart-all").bounding_box()
        p.evaluate('showNotice({message: "A delayed refusal"})')
        p.mouse.click(item["x"] + item["width"] / 2, item["y"] + item["height"] / 2)
        self.assertFalse(p.is_visible("#confirm"))
        self.assertFalse(p.is_visible("#notice"))
        self.assertTrue(p.is_visible("#settings-menu"))
        p.click("#restart-all")
        self.assertTrue(p.is_visible("#confirm"))

    def test_peer_menu_expires_under_a_refused_removal_notice(self):
        p = self.page
        self.defer_command_with_peer_menu(replaced=True)
        self.assertTrue(p.is_visible("#row-menu"))
        self.replace_saved_row("192.0.2.2")
        p.evaluate("poll()")
        self.assertTrue(p.is_visible("#notice"))
        self.assertFalse(p.is_visible("#row-menu"))
        p.keyboard.press("Enter")
        self.assertFalse(p.is_visible("#notice"))
        self.assertEqual(p.locator("#miner-body tr.selected").count(), 0)

    def test_a_row_menu_cannot_follow_an_address_to_its_next_owner(self):
        p = self.page
        ip = "192.0.2.1"
        row = p.locator(f'#miner-body tr[data-ip="{ip}"] td').first
        row.click(button="right")
        config.update_miner("192.0.2.2", {"nickname": "Renamed peer"})
        self.app.load_rows()
        p.evaluate("poll()")
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertEqual(p.locator("#miner-body tr.selected").count(), 1)

        saved = config.load_config()
        self.assertTrue(config.remove_miner(ip))
        self.assertTrue(config.save_config(saved))
        self.app.load_rows()
        p.evaluate("poll()")
        self.assertFalse(p.is_visible("#row-menu"))
        self.assertEqual(p.locator("#miner-body tr.selected").count(), 0)

        row.click(button="right")
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertTrue(config.remove_miner(ip))
        self.app.load_rows()
        p.evaluate("poll()")
        self.assertFalse(p.is_visible("#row-menu"))
        self.assertEqual(p.locator("#miner-body tr.selected").count(), 0)

    def test_reset_prompt_keeps_the_nickname_and_stock_clocks_literal(self):
        ip = "192.0.2.4"
        name = "Rig $& {board} {stock}"
        self.assertTrue(self.app.edit_miner(ip, name, ip)["ok"])
        p = self.page
        p.evaluate("poll()")
        p.locator(f'#miner-body tr[data-ip="{ip}"] td').first.click(button="right")
        p.click('[data-menu="reset-miner"]')
        board = boards.board_named("402")
        expected = dashboard.MINER_BASELINE_PROMPT.format(
            miner=f"{name} ({ip})", board=board.name, stock=dashboard.stock_text(board)
        )
        self.assertEqual(p.text_content("#confirm-message"), expected)
        p.keyboard.press("Escape")

    def test_open_row_actions_expire_when_an_address_moves_away_and_back(self):
        p = self.page
        bridge = dashboard.DashboardApi(self.app)
        other = "192.0.2.9"
        self.enterContext(
            mock.patch.object(
                dashboard,
                "get_system_info",
                return_value={"ASICModel": "BM1370", "boardVersion": "601"},
            )
        )
        restart = self.enterContext(
            mock.patch.object(dashboard, "restart_bitaxe", return_value="Restarting")
        )
        reset = self.enterContext(
            mock.patch.object(dashboard, "reset_miners_to_baseline", return_value=0)
        )
        actions = {
            "edit": "edit_miner",
            "restart": "restart_miner",
            "reset-miner": "reset_miner_baseline",
            "remove": "remove_miner_address",
        }
        for action, method in actions.items():
            with self.subTest(action=action):
                ip = "192.0.2.2" if action == "edit" else "192.0.2.1"
                name = config.get_miner_defaults(ip)["nickname"]
                p.expose_function(method, getattr(bridge, method))
                p.evaluate(
                    """method => {
                    window.reply = null;
                    pywebview.api[method] = async (...args) => (window.reply = await window[method](...args));
                }""",
                    method,
                )
                p.locator(f'#miner-body tr[data-ip="{ip}"] td').first.click(
                    button="right"
                )
                p.click(f'[data-menu="{action}"]')
                if action == "edit":
                    p.fill("#edit-name", "Stale draft")
                else:
                    self.assertIn(name, p.inner_text("#confirm-message"))
                self.assertTrue(self.app.edit_miner(ip, name, other)["ok"])
                self.assertTrue(self.app.edit_miner(other, name, ip)["ok"])
                p.evaluate("poll()")
                p.click("#edit-submit" if action == "edit" else "#confirm-ok")
                p.wait_for_function("() => !!window.reply")
                message = p.inner_text(
                    "#edit-error" if action == "edit" else "#notice-message"
                )
                p.keyboard.press("Escape")
                self.assertFalse(p.evaluate("reply.ok"))
                self.assertIn("changed", message)
                self.assertEqual(config.get_miner_defaults(ip)["nickname"], name)
        restart.assert_not_called()
        reset.assert_not_called()

    def test_retyping_watts_preserves_enabled_even_across_rows(self):
        p = self.page
        p.evaluate("openTuner()")
        watts = p.locator("#tune-max_watts")
        watts.fill("")
        self.assertTrue(p.is_checked("#tune-enabled"))
        self.select(1)
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner-error:not(:empty)")
        self.assertEqual(config.get_miners()[0]["max_watts"], 40)
        self.select(0)
        watts.press_sequentially("25")
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        saved = config.get_miners()[0]
        self.assertTrue(saved["enabled"])
        self.assertEqual(saved["max_watts"], 25)

    def test_incompatible_copy_does_not_change_limits(self):
        p = self.page
        p.evaluate("openTuner()")
        for source, reason in [(2, "mode"), (3, "board")]:
            self.select(source)
            p.click("#tuner-copy")
            self.select(0)
            p.click("#tuner-paste")
            self.assertTrue(p.is_visible("#notice"))
            self.assertIn(reason, p.inner_text("#notice-message").lower())
            p.click("#notice-ok")
            self.assertEqual(p.input_value("#tune-max_volt"), "1250")
            self.assertEqual(p.input_value("#tune-max_watts"), "40")

    def test_copy_previews_increase_and_never_enables_the_recipient(self):
        p = self.page
        p.evaluate("openTuner()")
        p.click("#tuner-copy")
        self.select(1)
        p.click("#tuner-paste")
        self.assertTrue(p.is_visible("#confirm"))
        self.assertIn("25 → 40 W", p.inner_text("#confirm-message"))
        self.assertTrue(p.locator("#confirm-cancel:focus").count())
        p.keyboard.press("Enter")
        self.assertEqual(p.input_value("#tune-max_watts"), "25")
        p.click("#tuner-paste")
        p.click("#confirm-ok")
        self.assertEqual(p.input_value("#tune-max_watts"), "40")
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertFalse(config.get_miners()[1]["enabled"])
        self.assertEqual(config.get_miners()[1]["max_watts"], 40)

    def test_overlapping_tuner_opens_save_latest_target_with_current_draft(self):
        p = self.page
        p.evaluate("""() => {
            window.opens = [];
            pywebview.api.get_autotuner_settings = () => new Promise(resolve => {
                opens.push(async () => resolve(await readTuner()));
            });
            window.opened = Promise.all([openTuner('192.0.2.1'), openTuner('192.0.2.2')]);
        }""")
        # Run queued bridge calls newest first, not just their replies.
        reads = p.evaluate("""async () => {
            const count = opens.length;
            while (opens.length) await opens.pop()();
            await opened;
            return count;
        }""")
        self.assertEqual(p.input_value("#tune-max_watts"), "25")
        p.fill("#tune-max_watts", "24")
        p.click("#tuner-submit")
        p.wait_for_function("() => $('tuner').hidden || $('tuner-error').textContent")
        self.assertEqual(p.inner_text("#tuner-error"), "")
        self.assertEqual([m["max_watts"] for m in config.get_miners()[:2]], [40, 24])
        self.assertEqual(reads, 1)

        for ip in ("192.0.2.1", "192.0.2.2"):
            p.evaluate("ip => { window.opened = openTuner(ip); }", ip)
            self.assertEqual(p.evaluate("opens.length"), 1)
            p.evaluate("async () => { await opens.pop()(); await opened; }")
            self.assertTrue(p.is_visible("#tuner"))
            p.keyboard.press("Escape")

    def test_failed_tuner_open_can_be_retried(self):
        p = self.page
        p.evaluate("""() => {
            pywebview.api.get_autotuner_settings = async () => {
                throw new Error('Bridge unavailable');
            };
        }""")
        p.evaluate("openTuner()")
        self.assertFalse(p.is_visible("#tuner"))
        self.assertIn("try again", p.inner_text("#notice-message").lower())
        p.click("#notice-ok")
        p.evaluate("pywebview.api.get_autotuner_settings = readTuner")
        p.evaluate("openTuner('192.0.2.2')")
        self.assertTrue(p.is_visible("#tuner"))
        self.assertEqual(p.input_value("#tune-max_watts"), "25")

    def test_tuner_warning_keeps_keyboard_input_on_the_reviewed_changes(self):
        p = self.page
        p.evaluate("openTuner()")
        p.fill("#tune-max_volt", "1300")
        p.click("#tuner-submit")
        p.wait_for_selector("#confirm-cancel:focus")
        for key, target in (
            ("Shift+Tab", "ok"),
            ("Tab", "cancel"),
            ("Tab", "ok"),
            ("Tab", "cancel"),
        ):
            p.keyboard.press(key)
            self.assertEqual(
                p.evaluate("document.activeElement.id"), f"confirm-{target}"
            )
        p.keyboard.press("Enter")
        self.assertFalse(p.is_visible("#confirm"))
        self.assertTrue(p.is_enabled("#tune-max_volt"))
        self.assertEqual(config.get_miners()[0]["max_volt"], 1250)

    def test_tuner_save_locks_edits_but_keeps_close_available(self):
        p = self.page
        p.evaluate("openTuner()")
        p.fill("#tune-max_watts", "30")
        p.evaluate("""() => {
            pywebview.api.save_autotuner_settings = (...args) => new Promise(resolve => {
                window.finishSave = () => resolve(saveTuner(...args));
            });
        }""")
        p.click("#tuner-submit")
        self.assertTrue(p.is_enabled("#tuner-form button[data-close]"))
        self.assertEqual(p.inner_text("#tuner-form button[data-close]"), "Close")
        self.assertIn("Saving", p.inner_text("#tuner-submit"))
        p.evaluate("$('tune-enabled').click()")
        self.assertTrue(p.is_checked("#tune-enabled"))
        self.assertEqual(
            p.locator(
                "#tuner-form :is(input, select, button):enabled:not([data-close])"
            ).count(),
            0,
        )
        p.evaluate("finishSave()")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertTrue(config.get_miners()[0]["enabled"])
        self.assertEqual(config.get_miners()[0]["max_watts"], 30)

    def test_tuner_lost_save_reply_requires_checking_what_was_saved(self):
        p = self.page
        p.evaluate("openTuner()")
        p.fill("#tune-max_watts", "30")
        p.evaluate("""() => {
            pywebview.api.save_autotuner_settings = async (...args) => {
                await saveTuner(...args);
                throw new Error('Reply lost');
            };
        }""")
        p.click("#tuner-submit")
        p.wait_for_function("() => !$('tuner-submit').disabled")
        self.assertTrue(p.is_visible("#tuner"))
        self.assertIn("reopen", p.inner_text("#tuner-error").lower())
        self.assertEqual(p.input_value("#tune-max_watts"), "30")
        self.assertTrue(p.is_enabled("#tune-max_watts"))
        p.keyboard.press("Escape")
        p.evaluate("openTuner()")
        self.assertEqual(p.inner_text("#tuner-error"), "")
        self.assertEqual(float(p.input_value("#tune-max_watts")), 30)
        self.assertEqual(p.inner_text("#tuner-submit"), "Save")
        self.assertEqual(p.inner_text("#tuner-form button[data-close]"), "Cancel")

    def test_tuner_late_error_cannot_change_a_new_save(self):
        p = self.page
        p.evaluate("""() => {
            window.saves = [];
            pywebview.api.save_autotuner_settings = (...args) => new Promise((resolve, reject) => {
                saves.push({fail: () => reject(new Error('Reply lost')), commit: () => resolve(saveTuner(...args))});
            });
        }""")
        p.evaluate("openTuner()")
        p.click("#tuner-submit")
        p.click("#tuner-form button[data-close]")
        p.evaluate("openTuner('192.0.2.2')")
        p.fill("#tune-max_watts", "24")
        p.click("#tuner-submit")
        p.evaluate("saves[0].fail()")
        self.assertTrue(p.is_disabled("#tuner-submit"))
        self.assertTrue(p.is_disabled("#tune-max_watts"))
        self.assertEqual(p.inner_text("#tuner-error"), "")
        p.evaluate("saves[1].commit()")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertEqual(config.get_miners()[1]["max_watts"], 24)

    def test_tuner_refusal_restores_only_available_controls(self):
        p = self.page
        saved = config.load_config()
        saved["miners"][3] = config.new_miner_record(
            "Bitaxe",
            "192.0.2.4",
            "Delta",
            saved,
            board=boards.board_named("401"),
            mode="balanced",
        )
        config.save_config(saved)
        p.evaluate("openTuner('192.0.2.4')")
        before = p.eval_on_selector_all(
            "#tuner-form :disabled", "items => items.map(i => i.id)"
        )
        self.assertTrue(before)
        with mock.patch.object(config, "_write_config", side_effect=PermissionError):
            p.click("#tuner-submit")
            p.wait_for_selector("#tuner-error:not(:empty)")
        self.assertIn("file access", p.inner_text("#tuner-error"))
        self.assertEqual(
            p.eval_on_selector_all(
                "#tuner-form :disabled", "items => items.map(i => i.id)"
            ),
            before,
        )
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")

    def test_a_late_save_reply_cannot_close_the_next_limits_form(self):
        p = self.page
        p.evaluate("""() => {
            window.replies = [];
            pywebview.api.save_autotuner_settings = async (...args) => {
                const result = await saveTuner(...args);
                return new Promise(resolve => replies.push(() => resolve(result)));
            };
        }""")
        p.evaluate("openTuner()")
        p.fill("#tune-max_watts", "30")
        p.click("#tuner-submit")
        p.wait_for_function("() => replies.length === 1")
        p.keyboard.press("Escape")
        p.evaluate("openTuner()")
        p.fill("#tune-max_watts", "29")
        p.evaluate("replies.shift()()")
        self.assertTrue(p.is_visible("#tuner"))
        self.assertEqual(p.input_value("#tune-max_watts"), "29")
        self.assertTrue(p.is_enabled("#tuner-submit"))
        p.click("#tuner-submit")
        p.wait_for_function("() => replies.length === 1")
        self.assertTrue(p.is_disabled("#tuner-submit"))
        p.evaluate("replies.shift()()")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertEqual(config.get_miners()[0]["max_watts"], 29)

    def test_higher_limits_prompt_expires_when_the_target_is_replaced(self):
        p = self.page
        p.evaluate("openTuner()")
        p.fill("#tune-max_volt", "1300")
        p.click("#tuner-submit")
        p.wait_for_selector("#confirm")
        self.assertIn("Alpha", p.inner_text("#confirm-message"))
        saved = config.load_config()
        original = saved["miners"].pop(0)
        config.save_config(saved)
        saved["miners"].insert(0, original)
        config.save_config(saved)
        p.click("#confirm-ok")
        p.wait_for_function("() => $('tuner').hidden || $('tuner-error').textContent")
        self.assertEqual(config.get_miners()[0]["max_volt"], 1250)
        self.assertIn("reopen", p.inner_text("#tuner-error").lower())
        self.assertTrue(p.is_visible("#tuner"))

    def test_saving_a_draft_cannot_restore_a_peers_old_limits(self):
        p = self.page
        p.evaluate("openTuner()")
        p.fill("#tune-max_watts", "30")
        self.assertTrue(
            config.update_miner("192.0.2.3", {"max_watts": 25, "enabled": False})
        )
        before = config.get_miners()
        p.click("#tuner-submit")
        p.wait_for_function("() => $('tuner').hidden || $('tuner-error').textContent")
        after = config.get_miners()
        self.assertFalse(after[2]["enabled"])
        self.assertEqual(after, before)
        self.assertIn("reopen", p.inner_text("#tuner-error").lower())
        p.keyboard.press("Escape")
        p.evaluate("openTuner()")
        p.fill("#tune-max_watts", "30")
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        saved = config.get_miners()
        self.assertEqual(saved[0]["max_watts"], 30)
        self.assertFalse(saved[2]["enabled"])
        self.assertEqual(saved[2]["max_watts"], 25)

    def test_lower_default_temperature_invalidates_open_tuner_preset(self):
        p = self.page
        bridge = dashboard.DashboardApi(self.app)
        p.evaluate("openTuner()")
        settings = bridge.get_global_settings()["settings"]
        self.assertTrue(
            bridge.save_global_settings(dict(settings, default_target_temp=55))["ok"]
        )
        before = config.load_config()

        p.select_option("#tune-mode", "efficiency")
        p.click("#confirm-ok")
        self.assertGreater(float(p.input_value("#tune-max_temp")), 55)
        p.click("#tuner-submit")
        p.wait_for_function("() => $('tuner').hidden || $('tuner-error').textContent")
        self.assertIn("reopen", p.inner_text("#tuner-error").lower())
        self.assertEqual(config.load_config(), before)

        p.keyboard.press("Escape")
        p.evaluate("openTuner()")
        p.select_option("#tune-mode", "efficiency")
        p.click("#confirm-ok")
        self.assertEqual(float(p.input_value("#tune-max_temp")), 55)
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        saved = config.get_miners()[0]
        self.assertEqual(saved["mode"], "efficiency")
        self.assertEqual(saved["max_temp"], 55)

    def test_manual_increase_needs_confirmation_before_save(self):
        p = self.page
        p.evaluate("openTuner()")
        p.fill("#tune-max_volt", "1300")
        p.click("#tuner-submit")
        p.wait_for_selector("#confirm")
        self.assertIn("1250 → 1300 mV", p.inner_text("#confirm-message"))
        p.keyboard.press("Escape")
        self.assertEqual(config.get_miners()[0]["max_volt"], 1250)
        self.assertTrue(p.is_visible("#tuner"))

    def test_best_sort_uses_full_precision_and_preserves_session_and_log_detail(self):
        p = self.page
        p.evaluate("""() => {
            const miners = lastSnapshot.miners;
            Object.assign(miners[0], {best: '9.01P', best_title: '9007199254740992', session: '4.12G'});
            Object.assign(miners[1], {best: '9.01P', best_title: '9007199254740993', session: '3.00M'});
            const lines = [{id: 100, text: 'Alpha: 525 MHz, 1150 mV', level: 'info'},
                {id: 101, text: 'Bravo: input voltage low', level: 'warning'}];
            applySnapshot({...lastSnapshot, miners, log: lines});
            appendLog(lines);
        }""")
        first = p.locator("#miner-body tr").first
        self.assertEqual(first.get_attribute("data-ip"), "192.0.2.2")
        self.assertIn("3.00M", first.inner_text())
        p.click('[data-sort="best"]')
        self.assertEqual(first.get_attribute("data-ip"), "192.0.2.1")
        for width, height in [(1280, 720), (960, 600), (1440, 900)]:
            p.set_viewport_size({"width": width, "height": height})
            self.assertGreaterEqual(p.locator("#log").bounding_box()["height"], 66)
            table = p.locator("#table-scroll").bounding_box()
            self.assertLess(
                table["y"] + table["height"], p.locator("#log").bounding_box()["y"]
            )
            self.assertGreaterEqual(table["height"], 504 if height == 900 else 170)
        self.assertTrue(p.is_visible("#log"))
        self.assertEqual(p.get_attribute("#log", "tabindex"), "0")
        self.assertEqual(
            p.locator("#log .log-line").all_inner_texts()[-2:],
            ["Alpha: 525 MHz, 1150 mV", "Bravo: input voltage low"],
        )

        p.evaluate(
            "appendLog(Array.from({length: 500}, (_, i) => ({id: i + 102, text: 'Reading ' + i})))"
        )
        self.assertGreaterEqual(
            p.locator("#table-scroll").bounding_box()["height"], 504
        )
        self.assertEqual(p.locator("#log .log-line").count(), 500)

    def hold_snapshot_before_pause(self):
        # Use the real Pause bridge with no live workers. Hold the reply to a
        # periodic read that already captured the previous state.
        p = self.page
        self.app.running = True
        p.expose_function(
            "pauseTuning", dashboard.DashboardApi(self.app).stop_autotuner
        )
        p.evaluate("""async () => {
            pywebview.api.stop_autotuner = pauseTuning;
            await poll();
            pywebview.api.get_snapshot = async (...args) => {
                const before = await snapshot(...args);
                return new Promise(resolve => { window.releaseOld = () => resolve(before); });
            };
            window.oldPoll = poll();
        }""")
        p.wait_for_function("() => !!window.releaseOld")
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.app.log_message("New reading")

    def test_old_poll_cannot_restore_running_or_a_replaced_row_after_pause(self):
        p = self.page
        self.hold_snapshot_before_pause()
        self.replace_saved_row("192.0.2.1")
        p.evaluate("() => { pywebview.api.get_snapshot = snapshot; }")
        p.click("#run")
        p.wait_for_function("() => !runBusy")
        self.assertFalse(self.app.running)
        self.assertEqual(p.get_attribute("#run", "data-action"), "start")
        p.locator('#miner-body tr[data-ip="192.0.2.1"] td').first.click(button="right")
        self.assertTrue(p.is_visible("#row-menu"))
        p.evaluate("async () => { releaseOld(); await oldPoll; }")
        self.assertEqual(p.get_attribute("#run", "data-action"), "start")
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_visible("#row-menu"))
        p.evaluate("poll()")
        self.assertEqual(p.locator("#log .log-line", has_text="New reading").count(), 1)

    def test_old_poll_cannot_unlock_a_pending_pause_refresh(self):
        p = self.page
        self.hold_snapshot_before_pause()
        p.evaluate("""() => {
            window.reads = 0;
            pywebview.api.get_snapshot = () => {
                reads++;
                return new Promise((resolve, reject) => {
                    window.failRefresh = () => reject(new Error('interrupted'));
                });
            };
        }""")
        p.click("#run")
        p.wait_for_function("() => reads === 1")
        p.evaluate("async () => { releaseOld(); await oldPoll; poll(); poll(); }")
        self.assertTrue(p.is_disabled("#run"))
        self.assertEqual(p.evaluate("reads"), 1)
        p.evaluate("failRefresh()")
        p.wait_for_function("() => !polling && !runBusy")
        p.evaluate(
            "async () => { pywebview.api.get_snapshot = snapshot; await poll(); }"
        )
        self.assertEqual(p.get_attribute("#run", "data-action"), "start")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(p.locator("#log .log-line", has_text="New reading").count(), 1)

    def test_poll_recovers_when_pause_snapshot_never_arrives(self):
        p = self.page
        self.app.running = True
        p.expose_function(
            "pauseTuning", dashboard.DashboardApi(self.app).stop_autotuner
        )
        p.evaluate("poll()")
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        p.clock.install(time=0)
        p.clock.pause_at(10_000)
        p.evaluate("""async () => {
            const stale = {
                ...lastSnapshot,
                log: [{id: Number.MAX_SAFE_INTEGER, text: 'Stale reply only'}],
            };
            // Register the production interval without racing a real bridge read.
            pywebview.api.get_snapshot = () => lastSnapshot;
            startPolling();
            await Promise.resolve();
            window.reads = 0;
            window.commands = [];
            pywebview.api.stop_autotuner = () => {
                commands.push('pause');
                return pauseTuning();
            };
            pywebview.api.start_autotuner = () => { commands.push('start'); };
            pywebview.api.get_snapshot = (...args) => {
                reads++;
                if (reads === 1) {
                    return new Promise(resolve => { window.releaseStale = () => resolve(stale); });
                }
                return new Promise(resolve => {
                    window.releaseRecovery = () => resolve(snapshot(...args));
                });
            };
            $('run').click();
        }""")
        p.wait_for_function("() => !!window.releaseStale", polling=50)
        self.assertFalse(self.app.running)
        self.replace_saved_row("192.0.2.1")
        self.app.log_message("Recovered reading")
        p.clock.run_for(5_000)
        self.assertEqual(p.evaluate("reads"), 2, "Timer polling must resume")
        p.clock.run_for(5_000)
        self.assertEqual(p.evaluate("reads"), 2, "A held timer read is single-flight")
        self.assertTrue(p.is_disabled("#run"))
        p.evaluate("$('run').click()")
        self.assertEqual(p.evaluate("commands"), ["pause"])
        p.evaluate("releaseRecovery()")
        p.wait_for_function("() => $('run').dataset.action === 'start'", polling=50)
        self.assertTrue(p.is_enabled("#run"))
        row = p.locator('#miner-body tr[data-ip="192.0.2.1"]')
        row.locator("td").first.dispatch_event("contextmenu")
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertTrue(row.evaluate("row => row.classList.contains('selected')"))
        self.assertEqual(
            p.locator("#log .log-line", has_text="Recovered reading").count(), 1
        )

        p.evaluate("async () => { releaseStale(); await Promise.resolve(); }")
        self.assertEqual(p.get_attribute("#run", "data-action"), "start")
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertTrue(row.evaluate("row => row.classList.contains('selected')"))
        self.assertEqual(
            p.locator("#log .log-line", has_text="Recovered reading").count(), 1
        )
        self.assertEqual(
            p.locator("#log .log-line", has_text="Stale reply only").count(), 0
        )
        self.assertEqual(p.evaluate("commands"), ["pause"])

    def start_with_held_snapshot_reads(self):
        p = self.page
        p.clock.install(time=0)
        p.clock.pause_at(10_000)
        p.evaluate("""async () => {
            pywebview.api.get_snapshot = () => lastSnapshot;
            startPolling();
            await Promise.resolve();
            window.replies = [];
            window.commands = [];
            pywebview.api.start_autotuner = () => { commands.push('start'); };
            pywebview.api.stop_autotuner = () => { commands.push('pause'); };
            pywebview.api.get_snapshot = () => new Promise(resolve => replies.push(resolve));
        }""")
        # Hold the timer read, then Start off the interval boundary.
        p.clock.run_for(600)
        self.assertEqual(p.evaluate("replies.length"), 1)
        p.evaluate("async () => { $('run').click(); await Promise.resolve(); }")
        self.assertEqual(p.evaluate("replies.length"), 2)
        self.assertEqual(p.evaluate("commands"), ["start"])
        # Simulate the completed Start without launching workers.
        self.app.running = True
        self.assertTrue(p.is_disabled("#run"))

    def reply_to_snapshot_read(self, index, snapshot):
        self.page.evaluate(
            "async ([index, reply]) => { replies[index](reply); await Promise.resolve(); }",
            [index, snapshot],
        )

    def test_late_start_snapshot_can_recover_before_next_timer_poll(self):
        p = self.page
        self.start_with_held_snapshot_reads()
        # Pass the deadline but not the next interval tick.
        p.clock.run_for(2_001)
        self.assertEqual(p.evaluate("replies.length"), 2)
        self.assertTrue(p.is_disabled("#run"))
        p.evaluate("$('run').click()")
        self.reply_to_snapshot_read(1, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.assertTrue(p.is_enabled("#run"))

        p.clock.run_for(5_000)
        self.assertEqual(
            p.evaluate("replies.length"), 3, "Timer reads are single-flight"
        )
        self.app.log_message("Later timer reading")
        self.reply_to_snapshot_read(2, p.evaluate("snapshot(0, false)"))
        self.assertEqual(
            p.locator("#log .log-line", has_text="Later timer reading").count(), 1
        )
        p.clock.run_for(500)
        self.assertEqual(p.evaluate("replies.length"), 4, "Timer polling continues")
        self.assertEqual(p.evaluate("commands"), ["start"])

    def test_timer_recovers_when_both_start_snapshot_reads_are_lost(self):
        p = self.page
        before = p.evaluate("snapshot(0, false)")
        self.start_with_held_snapshot_reads()
        old_started = p.evaluate("snapshot(0, false)")
        before["log"] = [{"id": 2**53 - 1, "text": "Stale pre-Start reading"}]
        old_started["log"] = [{"id": 2**53 - 1, "text": "Stale post-Start reading"}]
        self.replace_saved_row("192.0.2.1")
        self.app.log_message("Recovered Start reading")
        p.clock.run_for(5_000)
        self.assertEqual(p.evaluate("replies.length"), 3, "Timer polling must recover")
        self.assertTrue(p.is_disabled("#run"))
        p.evaluate("$('run').click()")

        self.reply_to_snapshot_read(0, before)
        p.clock.run_for(5_000)
        self.assertEqual(
            p.evaluate("replies.length"), 3, "Old reply cannot unlock the poll"
        )
        self.assertTrue(p.is_disabled("#run"))
        self.reply_to_snapshot_read(2, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.assertTrue(p.is_enabled("#run"))
        row = p.locator('#miner-body tr[data-ip="192.0.2.1"]')
        row.locator("td").first.dispatch_event("contextmenu")
        self.assertTrue(p.is_visible("#row-menu"))
        self.reply_to_snapshot_read(1, old_started)
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.assertTrue(p.is_enabled("#run"))
        self.assertTrue(p.is_visible("#row-menu"))
        self.assertTrue(row.evaluate("row => row.classList.contains('selected')"))
        self.assertEqual(
            p.locator("#log .log-line", has_text="Recovered Start reading").count(), 1
        )
        self.assertEqual(
            p.locator("#log .log-line", has_text="Stale pre-Start").count(), 0
        )
        self.assertEqual(
            p.locator("#log .log-line", has_text="Stale post-Start").count(), 0
        )
        self.assertEqual(p.evaluate("commands"), ["start"])

    def hold_roster_refresh_after_start(self):
        p = self.page
        for ip in ("192.0.2.2", "192.0.2.3", "192.0.2.4"):
            self.assertTrue(config.update_miner(ip, {"enabled": False}))
        p.clock.install(time=0)
        p.clock.pause_at(10_000)
        p.evaluate("""async () => {
            pywebview.api.get_snapshot = () => lastSnapshot;
            startPolling();
            await Promise.resolve();
            window.replies = [];
            window.commands = [];
            pywebview.api.start_autotuner = () => { commands.push('start'); };
            pywebview.api.stop_autotuner = () => { commands.push('pause'); };
            pywebview.api.get_snapshot = () => new Promise((resolve, reject) => {
                replies.push({resolve, reject});
            });
            $('run').click();
        }""")
        self.assertEqual(p.evaluate("replies.length"), 1)
        # Simulate Start completing without spawning a live worker, and capture
        # the running read before dismissing the last active miner.
        self.app.running = True
        running = p.evaluate("snapshot(0, false)")
        self.assertEqual(running["controls"]["status"], "running")
        return running

    def save_last_active_miner_disabled(self):
        p = self.page
        p.evaluate("""() => {
            window.saveCount = 0;
            pywebview.api.save_autotuner_settings = (...args) => {
                saveCount++;
                return finishRosterSave(...args);
            };
        }""")

        def finish_save(*args):
            result = dashboard.DashboardApi(self.app).save_autotuner_settings(*args)
            if result["ok"]:
                self.app.running = False  # The last simulated worker has exited.
            return result

        p.expose_function("finishRosterSave", finish_save)
        p.evaluate("openTuner('192.0.2.1')")
        p.uncheck("#tune-enabled")
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertFalse(any(miner["enabled"] for miner in config.get_miners()))
        self.assertFalse(self.app.running)

    def deliver_roster_snapshot(self, index, reply):
        self.page.evaluate(
            "async ([i, reply]) => { replies[i].resolve(reply); await Promise.resolve(); }",
            [index, reply],
        )

    def test_roster_refresh_rejects_running_snapshot_after_last_miner_disabled(self):
        p = self.page
        running = self.hold_roster_refresh_after_start()
        self.save_last_active_miner_disabled()
        self.deliver_roster_snapshot(0, running)
        self.assertTrue(p.is_disabled("#run"), "Stale running reply enabled Pause")
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertEqual(p.evaluate("replies.length"), 2)
        self.deliver_roster_snapshot(1, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))
        p.evaluate("$('run').click()")
        self.assertEqual(p.evaluate("commands"), ["start", "start"])
        self.assertEqual(p.evaluate("saveCount"), 1)

    def test_roster_refresh_recovers_after_rejection_and_lost_reply(self):
        p = self.page
        running = self.hold_roster_refresh_after_start()
        self.save_last_active_miner_disabled()
        self.assertEqual(
            p.evaluate("replies.length"), 2, "Save must bypass the held read"
        )
        p.evaluate("replies[1].reject(new Error('interrupted'))")
        # The older read stays held until successive timer polls can recover.
        p.clock.run_for(500)
        self.assertEqual(p.evaluate("replies.length"), 3)
        p.clock.run_for(500)
        self.assertEqual(
            p.evaluate("replies.length"), 3, "Timer reads are single-flight"
        )
        p.evaluate("$('run').click()")
        self.assertEqual(p.evaluate("commands"), ["start"])
        self.deliver_roster_snapshot(0, running)
        self.assertTrue(
            p.is_disabled("#run"), "Old Start cannot rearm Run after rejection"
        )
        self.deliver_roster_snapshot(2, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(p.evaluate("saveCount"), 1)

    def test_roster_refresh_resumes_timer_when_both_reads_are_lost(self):
        p = self.page
        running = self.hold_roster_refresh_after_start()
        self.save_last_active_miner_disabled()
        self.assertEqual(p.evaluate("replies.length"), 2)
        stopped = p.evaluate("snapshot(0, false)")
        stopped["log"] = [{"id": 2**53 - 1, "text": "Outdated save snapshot"}]
        self.app.log_message("Timer recovered after save")
        p.clock.run_for(5_000)
        self.assertEqual(
            p.evaluate("replies.length"), 3, "Timer must replace lost refresh"
        )
        p.evaluate("$('run').click()")
        self.assertEqual(p.evaluate("commands"), ["start"])
        self.deliver_roster_snapshot(0, running)
        self.assertTrue(p.is_disabled("#run"))
        self.deliver_roster_snapshot(2, p.evaluate("snapshot(0, false)"))
        self.deliver_roster_snapshot(1, stopped)
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(
            p.locator("#log .log-line", has_text="Timer recovered after save").count(),
            1,
        )
        self.assertEqual(
            p.locator("#log .log-line", has_text="Outdated save snapshot").count(), 0
        )
        self.assertEqual(p.evaluate("saveCount"), 1)

    def reject_refresh_after_active_save(self):
        p = self.page
        self.app.running = True
        p.evaluate("poll()")
        p.clock.install(time=0)
        p.clock.pause_at(10_000)
        p.evaluate("""async () => {
            pywebview.api.get_snapshot = () => lastSnapshot;
            startPolling();
            await Promise.resolve();
            window.replies = [];
            window.commands = [];
            window.saves = [];
            pywebview.api.save_autotuner_settings = (...args) => {
                saves.push(args);
                return {ok: true};
            };
            pywebview.api.stop_autotuner = () => { commands.push('pause'); };
            pywebview.api.start_autotuner = () => { commands.push('start'); };
            pywebview.api.get_snapshot = () => new Promise((resolve, reject) => {
                replies.push({resolve, reject});
            });
        }""")
        p.evaluate("openTuner('192.0.2.1')")
        p.fill("#tune-max_watts", "30")
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertEqual(p.evaluate("saves.map(([rows]) => rows[0].enabled)"), [True])
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.assertTrue(p.is_disabled("#run"))
        self.assertEqual(p.evaluate("replies.length"), 1)
        p.evaluate("replies[0].reject(new Error('post-save read interrupted'))")
        p.clock.run_for(500)
        self.assertEqual(p.evaluate("replies.length"), 2)

    def test_tuner_snapshot_recovery_replaces_lost_timer_retry_and_restores_pause(self):
        p = self.page
        idle = p.evaluate("snapshot(0, false)")
        self.reject_refresh_after_active_save()
        p.clock.run_for(5_000)
        self.assertEqual(
            p.evaluate("replies.length"), 2, "A timer read is single-flight"
        )
        p.clock.run_for(6_000)
        self.assertEqual(
            p.evaluate("replies.length"), 3, "Lost recovery read blocked Pause"
        )
        self.deliver_roster_snapshot(1, idle)
        self.assertTrue(p.is_disabled("#run"))
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        p.clock.run_for(500)
        self.assertEqual(
            p.evaluate("replies.length"), 3, "Stale reply unlocked recovery"
        )

        self.deliver_roster_snapshot(2, p.evaluate("snapshot(0, false)"))
        self.assertTrue(p.is_enabled("#run"))
        p.locator("#run").click()
        self.assertEqual(p.evaluate("commands"), ["pause"])
        self.assertEqual(p.evaluate("replies.length"), 4)
        self.app.running = False
        p.evaluate("replies[3].reject(new Error('post-Pause read interrupted'))")
        p.clock.run_for(500)
        self.assertEqual(p.evaluate("replies.length"), 5)
        p.clock.run_for(11_000)
        self.assertEqual(p.evaluate("replies.length"), 6)
        self.assertTrue(p.is_disabled("#run"))
        self.deliver_roster_snapshot(5, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(p.evaluate("commands"), ["pause"])

    def test_tuner_snapshot_recovery_caps_automatic_reads_and_allows_manual_check(self):
        p = self.page
        self.reject_refresh_after_active_save()
        p.clock.run_for(60_000)
        self.assertEqual(
            p.evaluate("replies.length"), 4, "Expected three timer retries"
        )
        self.assertTrue(p.is_disabled("#run"))
        check = p.get_by_role("button", name="Check status")
        self.assertTrue(check.is_visible())
        check.click()
        self.assertEqual(p.evaluate("commands"), [])
        self.assertEqual(p.evaluate("replies.length"), 5)
        self.assertTrue(p.is_disabled("#run"))
        self.assertFalse(check.is_visible())
        # A superseded reply must neither rearm Run nor release the manual read.
        self.deliver_roster_snapshot(3, p.evaluate("snapshot(0, false)"))
        self.assertTrue(p.is_disabled("#run"))
        p.clock.run_for(5_000)
        self.assertEqual(p.evaluate("replies.length"), 5)
        self.deliver_roster_snapshot(4, {"miners": []})
        self.assertTrue(p.is_disabled("#run"), "A reply without controls rearmed Run")
        self.assertTrue(check.is_visible())
        check.click()
        p.clock.run_for(11_000)
        self.assertEqual(
            p.evaluate("replies.length"), 6, "Manual timeout must not auto-retry"
        )
        self.assertTrue(check.is_visible())
        check.click()
        self.deliver_roster_snapshot(5, p.evaluate("snapshot(0, false)"))
        self.assertTrue(p.is_disabled("#run"))
        self.deliver_roster_snapshot(6, p.evaluate("snapshot(0, false)"))
        self.assertTrue(p.is_enabled("#run"))
        self.assertFalse(check.is_visible())
        self.assertEqual(p.evaluate("commands"), [])

    def check_status_repeat_click(self, width, height, action, fullscreen=False):
        p = self.page
        p.set_viewport_size({"width": width, "height": height})
        idle = p.evaluate("snapshot(0, false)")
        self.reject_refresh_after_active_save()
        p.clock.run_for(60_000)
        p.evaluate(
            "([reply, fullscreen]) => {"
            "  document.body.classList.toggle('fullscreen', fullscreen);"
            "  pywebview.api.get_snapshot = () => reply;"
            "  window.clickTargets = [];"
            "  document.addEventListener('click', e => clickTargets.push([e.target.id, e.detail]));"
            "}",
            [
                idle if action == "start" else p.evaluate("snapshot(0, false)"),
                fullscreen,
            ],
        )
        check = p.get_by_role("button", name="Check status")
        bounds = check.bounding_box()
        self.assertIsNotNone(bounds)
        x = bounds["x"] + bounds["width"] / 2
        y = bounds["y"] + bounds["height"] / 2
        self.assertTrue(0 <= x < width and 0 <= y < height)
        p.mouse.click(x, y, click_count=1)
        self.assertFalse(check.is_visible())
        self.assertTrue(p.is_enabled("#run"))
        p.mouse.click(x, y, click_count=1)
        self.assertEqual(p.evaluate("clickTargets[0]"), ["check-status", 1])
        self.assertEqual(p.evaluate("commands"), [], p.evaluate("clickTargets"))
        self.assertTrue(
            p.evaluate(
                "([x, y]) => !!document.elementFromPoint(x, y)?.closest('footer')",
                [x, y],
            )
        )
        p.locator("#run").click()
        self.assertEqual(p.evaluate("commands"), [action])

    def test_check_status_repeat_click_does_not_start_at_standard_width(self):
        self.check_status_repeat_click(1280, 720, "start")

    def test_check_status_repeat_click_does_not_pause_in_small_fullscreen(self):
        self.check_status_repeat_click(620, 500, "pause", fullscreen=True)

    def test_roster_refresh_cannot_overwrite_newer_pause_refresh(self):
        p = self.page
        self.app.running = True
        p.expose_function(
            "pauseTuning", dashboard.DashboardApi(self.app).stop_autotuner
        )
        p.evaluate("""async () => {
            await poll();
            window.replies = [];
            pywebview.api.save_autotuner_settings = () => ({ok: true});
            pywebview.api.get_snapshot = () => new Promise(resolve => replies.push({resolve}));
            pywebview.api.stop_autotuner = () => new Promise(resolve => {
                window.finishPause = async () => resolve(await pauseTuning());
            });
            $('run').click();
        }""")
        p.evaluate("openTuner('192.0.2.1')")
        p.fill("#tune-max_watts", "30")
        p.click("#tuner-submit")
        p.wait_for_selector("#tuner", state="hidden")
        self.assertEqual(p.evaluate("replies.length"), 1)
        running = p.evaluate("snapshot(0, false)")
        self.assertEqual(running["controls"]["status"], "running")
        p.evaluate("finishPause()")
        self.assertEqual(p.evaluate("replies.length"), 2)
        self.deliver_roster_snapshot(1, p.evaluate("snapshot(0, false)"))
        self.deliver_roster_snapshot(0, running)
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))

    def check_dismissed_roster_save(self, dialog, field, draft):
        p = self.page
        self.app.running = True
        p.evaluate("poll()")
        running = p.evaluate("snapshot(0, false)")
        p.evaluate("""() => {
            window.replies = [];
            pywebview.api.get_snapshot = () => new Promise(resolve => replies.push({resolve}));
            poll();
        }""")
        self.hold_miner_save_for_repeat_test(dialog)
        if dialog == "edit":
            p.fill("#edit-ip", "192.0.2.9")
        else:
            p.uncheck("#tune-enabled")
        p.click(f"#{dialog}-submit")
        self.assertEqual(p.evaluate("saveRequests.length"), 1)
        p.keyboard.press("Escape")
        self.open_miner_save_form(dialog)
        p.fill(field, draft)

        # The first save retired the active worker, not the newer form.
        self.app.running = False
        p.evaluate("saveRequests[0]({ok: true})")
        self.deliver_roster_snapshot(0, running)
        self.assertTrue(p.is_disabled("#run"), "Stale Pause enabled after late save")
        self.assertEqual(p.evaluate("replies.length"), 2)
        self.deliver_roster_snapshot(1, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        self.assertTrue(p.is_enabled("#run"))
        self.assertTrue(p.is_visible(f"#{dialog}"))
        self.assertTrue(p.is_enabled(f"#{dialog}-submit"))
        self.assertEqual(p.input_value(field), draft)
        self.assertEqual(p.evaluate("saveRequests.length"), 1)

    def test_dismissed_roster_save_refreshes_after_address_change(self):
        self.check_dismissed_roster_save("edit", "#edit-name", "New name")

    def test_dismissed_roster_save_refreshes_after_disabling_miner(self):
        self.check_dismissed_roster_save("tuner", "#tune-max_watts", "23")

    def begin_dismissed_metadata_save(self, field, value):
        p = self.page
        p.evaluate("""() => {
            window.replies = [];
            pywebview.api.edit_miner = async (...args) => {
                const result = await saveEdit(...args);
                if (window.deliverEdit) return result;
                return new Promise(resolve => { window.deliverEdit = () => resolve(result); });
            };
        }""")
        self.open_miner_save_form("edit")
        p.fill(field, value)
        p.click("#edit-submit")
        p.wait_for_function("() => !!window.deliverEdit")
        p.click("#edit-form button[data-close]")

    def test_dismissed_metadata_save_refreshes_idle_before_immediate_reopen(self):
        p = self.page
        self.begin_dismissed_metadata_save("#edit-name", "New nickname")
        self.assertEqual(config.get_miners()[0]["nickname"], "New nickname")
        p.evaluate("""() => {
            pywebview.api.get_snapshot = (...args) => {
                replies.push(args);
                return snapshot(...args);
            };
            deliverEdit();
        }""")
        self.assertEqual(
            p.evaluate("replies.length"), 1, "Dismissed save did not read back"
        )
        p.wait_for_function("() => !polling")
        self.open_miner_save_form("edit")
        self.assertEqual(p.input_value("#edit-name"), "New nickname")
        p.fill("#edit-repasted", "2025-01-02")
        p.click("#edit-submit")
        p.wait_for_selector("#edit", state="hidden")
        saved = config.get_miners()[0]
        self.assertEqual(
            (saved["nickname"], saved["repasted_on"]), ("New nickname", "2025-01-02")
        )
        p.wait_for_function("() => !polling")
        self.open_miner_save_form("edit")
        p.click("#edit-submit")
        p.wait_for_selector("#edit", state="hidden")
        self.assertEqual(
            p.evaluate("replies.length"), 2, "Unchanged edit reread the list"
        )

    def test_dismissed_metadata_save_cannot_be_reverted_by_edit_opened_before_readback(
        self,
    ):
        p = self.page
        stale = p.evaluate("snapshot(0, false)")
        self.begin_dismissed_metadata_save("#edit-repasted", "2025-01-02")
        p.evaluate("""() => {
            pywebview.api.get_snapshot = () => new Promise(resolve => replies.push({resolve}));
            poll();
        }""")
        self.open_miner_save_form("edit")
        self.assertEqual(p.input_value("#edit-repasted"), "")
        p.fill("#edit-name", "New draft")
        p.evaluate("deliverEdit()")
        p.click("#edit-submit")
        p.wait_for_function("() => $('edit').hidden || !$('edit-submit').disabled")
        self.assertEqual(config.get_miners()[0]["repasted_on"], "2025-01-02")
        self.assertIn("Reopen Edit Miner", p.inner_text("#edit-error"))
        self.assertEqual(p.input_value("#edit-name"), "New draft")
        self.assertEqual(p.input_value("#edit-repasted"), "")
        self.assertEqual(p.evaluate("replies.length"), 2)
        fresh = p.evaluate("snapshot(0, false)")
        self.deliver_roster_snapshot(1, fresh)
        self.deliver_roster_snapshot(0, stale)
        self.assertEqual(p.input_value("#edit-name"), "New draft")
        self.assertEqual(p.input_value("#edit-repasted"), "")
        p.click("#edit-form button[data-close]")
        self.open_miner_save_form("edit")
        self.assertEqual(p.input_value("#edit-repasted"), "2025-01-02")
        p.fill("#edit-name", "New draft")
        p.click("#edit-submit")
        p.wait_for_selector("#edit", state="hidden")
        saved = config.get_miners()[0]
        self.assertEqual(
            (saved["nickname"], saved["repasted_on"]), ("New draft", "2025-01-02")
        )

    def hold_metadata_edit_and_snapshot(self, field, value):
        p = self.page
        stale = p.evaluate("snapshot(0, false)")
        p.clock.install(time="2026-01-01T12:00:00Z")
        p.clock.pause_at("2026-01-01T12:00:01Z")
        p.evaluate("""() => {
            window.replies = [];
            window.edits = [];
            window.commands = [];
            pywebview.api.start_autotuner = () => commands.push('start');
            pywebview.api.stop_autotuner = () => commands.push('pause');
            pywebview.api.get_snapshot = () => new Promise(resolve => replies.push({resolve}));
            poll();
            pywebview.api.edit_miner = async (...args) => {
                const result = await saveEdit(...args);
                edits.push(result);
                if (edits.length !== 1) return result;
                return new Promise(resolve => { window.deliverEdit = () => resolve(result); });
            };
        }""")
        self.open_miner_save_form("edit")
        p.fill(field, value)
        p.click("#edit-submit")
        p.wait_for_function("() => !!window.deliverEdit")
        self.assertTrue(p.evaluate("edits[0].ok"))
        return stale

    def assert_metadata_recovery_kept_run(self):
        p = self.page
        self.assertEqual(p.inner_text("#run"), "Start Autotuner")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(p.evaluate("commands"), [])

    def check_metadata_edit_timeout(self, field, value, key, dismissed):
        p = self.page
        stale = self.hold_metadata_edit_and_snapshot(field, value)
        self.assertEqual(config.get_miners()[0][key], value)
        if dismissed:
            p.click("#edit-form button[data-close]")
            self.open_miner_save_form("edit")
            p.fill("#edit-name", "Newer draft")
        p.clock.run_for(9999)
        self.assertEqual(p.evaluate("replies.length"), 1)
        p.clock.run_for(1)
        if not dismissed:
            self.assertIn("Could not confirm", p.inner_text("#edit-error"))
            self.assertTrue(p.is_disabled("#edit-submit"))
        self.assertEqual(
            p.evaluate("replies.length"), 2, "Timeout left the lost read in charge"
        )
        self.assert_metadata_recovery_kept_run()
        self.deliver_roster_snapshot(1, p.evaluate("snapshot(0, false)"))
        self.deliver_roster_snapshot(0, stale)
        if dismissed:
            self.assertEqual(p.input_value("#edit-name"), "Newer draft")
            self.assertEqual(p.input_value(field), "")
            self.assertTrue(p.is_enabled("#edit-submit"))
            self.assertEqual(p.inner_text("#edit-error"), "")
        p.click("#edit-form button[data-close]")
        self.open_miner_save_form("edit")
        self.assertEqual(p.input_value(field), value)
        p.fill("#edit-name", "Draft after recovery")
        p.evaluate("async () => { deliverEdit(); await Promise.resolve(); }")
        self.assertEqual(p.evaluate("replies.length"), 2)
        self.assertEqual(p.evaluate("edits.length"), 1)
        self.assertEqual(p.input_value("#edit-name"), "Draft after recovery")
        self.assert_metadata_recovery_kept_run()

    def test_metadata_edit_timeout_refreshes_before_reopening(self):
        with mock.patch.object(self.app, "_start_miners_if_running") as launch:
            self.check_metadata_edit_timeout(
                "#edit-name", "New nickname", "nickname", False
            )
        launch.assert_not_called()

    def test_metadata_edit_timeout_refreshes_after_dismissal_without_touching_draft(
        self,
    ):
        with mock.patch.object(self.app, "_start_miners_if_running") as launch:
            self.check_metadata_edit_timeout(
                "#edit-repasted", "2025-01-02", "repasted_on", True
            )
        launch.assert_not_called()

    def test_metadata_edit_refusal_refreshes_when_reopened_before_timeout(self):
        p = self.page
        with mock.patch.object(self.app, "_start_miners_if_running") as launch:
            stale = self.hold_metadata_edit_and_snapshot("#edit-repasted", "2025-01-02")
            saved = config.load_config()
            p.click("#edit-form button[data-close]")
            self.open_miner_save_form("edit")
            self.assertEqual(p.input_value("#edit-repasted"), "")
            # Even a no-op from this stale form is rejected, not replayed.
            p.click("#edit-submit")
            p.wait_for_selector("#edit-error:not(:empty)")
            self.assertFalse(p.evaluate("edits[1].ok"))
            self.assertIn("Reopen Edit Miner", p.inner_text("#edit-error"))
            self.assertEqual(config.load_config(), saved)
            self.assertEqual(
                p.evaluate("replies.length"), 2, "Refusal left the lost read in charge"
            )
            self.assert_metadata_recovery_kept_run()
            p.fill("#edit-name", "Refused draft")
            self.deliver_roster_snapshot(1, p.evaluate("snapshot(0, false)"))
            self.deliver_roster_snapshot(0, stale)
            self.assertEqual(p.input_value("#edit-name"), "Refused draft")
            self.assertEqual(p.input_value("#edit-repasted"), "")
            p.click("#edit-form button[data-close]")
            self.open_miner_save_form("edit")
            self.assertEqual(p.input_value("#edit-repasted"), "2025-01-02")
            p.fill("#edit-name", "Refused draft")
            p.click("#edit-submit")
            p.wait_for_selector("#edit", state="hidden")
            actual = config.get_miners()[0]
            self.assertEqual(
                (actual["nickname"], actual["repasted_on"]),
                ("Refused draft", "2025-01-02"),
            )
            self.assertEqual(p.evaluate("edits.length"), 3)
            self.assert_metadata_recovery_kept_run()
        launch.assert_not_called()

    def check_unconfirmed_roster_save(self, dialog, outcome):
        p = self.page
        old, new = "192.0.2.1", "192.0.2.9"
        for ip in ("192.0.2.2", "192.0.2.3", "192.0.2.4"):
            self.assertTrue(config.update_miner(ip, {"enabled": False}))
        stop = self.app._miner_stops[old] = dashboard.threading.Event()
        self.app.threads = [mock.Mock(miner_ip=old, is_alive=lambda: not stop.is_set())]
        self.app.running = True
        stale = p.evaluate("snapshot(0, false)")
        self.assertEqual(stale["controls"]["status"], "running")
        p.clock.install(time=0)
        p.clock.pause_at(1000)
        p.evaluate(
            """dialog => {
            window.replies = [];
            window.commands = [];
            window.saveCalls = 0;
            pywebview.api.start_autotuner = () => { commands.push('start'); };
            pywebview.api.stop_autotuner = () => { commands.push('pause'); };
            pywebview.api.get_snapshot = () => new Promise(resolve => replies.push({resolve}));
            poll();
            const save = dialog === 'edit' ? saveEdit : saveTuner;
            pywebview.api[dialog === 'edit' ? 'edit_miner' : 'save_autotuner_settings'] = async (...args) => {
                saveCalls++;
                window.savedReply = await save(...args);
                return new Promise((resolve, reject) => {
                    window.rejectSave = () => reject(new Error('Reply lost'));
                });
            };
        }""",
            dialog,
        )
        self.open_miner_save_form(dialog)
        if dialog == "edit":
            p.fill("#edit-ip", new)
        else:
            p.uncheck("#tune-enabled")
        with (
            mock.patch.object(
                dashboard, "get_system_info", return_value=GAMMA_INFO
            ) as probe,
            mock.patch.object(
                dashboard.threading.Thread,
                "start",
                side_effect=RuntimeError("no live launches"),
            ) as launch,
        ):
            p.click(f"#{dialog}-submit")
            p.wait_for_function("() => !!window.rejectSave")
        self.assertTrue(p.evaluate("savedReply.ok"))
        self.assertTrue(stop.is_set(), "Real bridge did not retire the old worker")
        if dialog == "edit":
            probe.assert_called_once_with(new)
            launch.assert_called_once()
            self.assertEqual(config.get_miners()[0]["ip"], new)
        else:
            probe.assert_not_called()
            launch.assert_not_called()
            self.assertFalse(config.get_miners()[0]["enabled"])

        p.click(f"#{dialog}-form button[data-close]")
        self.open_miner_save_form(dialog)
        field, draft = (
            ("#edit-name", "New draft")
            if dialog == "edit"
            else ("#tune-max_watts", "31")
        )
        p.fill(field, draft)
        if outcome == "rejected":
            p.evaluate("rejectSave()")
        else:
            p.clock.run_for(9999)
            self.assertEqual(p.evaluate("replies.length"), 1)
            p.clock.run_for(1)
        self.deliver_roster_snapshot(0, stale)
        self.assertTrue(
            p.is_disabled("#run"), "Unconfirmed save let a stale read enable Pause"
        )
        self.assertEqual(p.evaluate("replies.length"), 2)
        fresh = p.evaluate("snapshot(0, false)")
        self.assertEqual(fresh["controls"]["status"], "idle")
        self.deliver_roster_snapshot(1, fresh)
        self.assertTrue(p.is_visible(f"#{dialog}"))
        self.assertTrue(p.is_enabled(f"#{dialog}-submit"))
        self.assertEqual(p.input_value(field), draft)
        self.assertEqual(p.inner_text(f"#{dialog}-error"), "")
        p.keyboard.press("Escape")
        self.assertEqual(p.inner_text("#run"), "Start Autotuner")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(p.evaluate("commands"), [])
        p.click("#run")
        self.app.running = True  # The intentional Start ran on a simulated worker.
        self.deliver_roster_snapshot(2, p.evaluate("snapshot(0, false)"))
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.assertTrue(p.is_enabled("#run"))
        self.assertEqual(p.evaluate("commands"), ["start"])
        self.assertEqual(p.evaluate("saveCalls"), 1)

    def test_unconfirmed_roster_save_rejected_after_address_write(self):
        self.check_unconfirmed_roster_save("edit", "rejected")

    def test_unconfirmed_roster_save_timeout_after_disabling_last_worker(self):
        self.check_unconfirmed_roster_save("tuner", "timeout")

    def test_unconfirmed_roster_save_rejected_after_disabling_last_worker(self):
        self.check_unconfirmed_roster_save("tuner", "rejected")

    def test_unconfirmed_roster_save_timeout_after_address_write(self):
        self.check_unconfirmed_roster_save("edit", "timeout")

    def test_roster_refresh_after_deleting_or_moving_active_miner(self):
        p = self.page
        self.app.running = True
        p.evaluate("poll()")
        for method in ("remove", "edit"):
            with self.subTest(method=method):
                # Use only the bridge to model a successful delete or address
                # move retiring the active worker; no address probe or device.
                p.evaluate("""() => {
                    window.replies = [];
                    pywebview.api.get_snapshot = () => new Promise(resolve => replies.push({resolve}));
                    pywebview.api.remove_miner_address = pywebview.api.edit_miner = () => ({ok: true});
                    poll();
                }""")
                self.app.running = True
                running = p.evaluate("snapshot(0, false)")
                p.locator('#miner-body tr[data-ip="192.0.2.1"] td').first.click(
                    button="right"
                )
                p.click(f'[data-menu="{method}"]')
                if method == "edit":
                    p.fill("#edit-ip", "192.0.2.9")
                p.click("#edit-submit" if method == "edit" else "#confirm-ok")
                self.app.running = False
                self.deliver_roster_snapshot(0, running)
                self.assertTrue(
                    p.is_disabled("#run"), f"Stale Pause enabled after {method}"
                )
                self.assertEqual(p.evaluate("replies.length"), 2)
                self.deliver_roster_snapshot(1, p.evaluate("snapshot(0, false)"))
                self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
                self.assertTrue(p.is_enabled("#run"))

    def test_monitor_and_pause_explain_who_controls_the_clocks(self):
        p = self.page
        self.assertEqual(p.inner_text("#status-pill"), "Monitoring")
        p.evaluate('applyControls({status: "running", status_label: "Running"})')
        self.assertEqual(p.inner_text("#run"), "Pause tuning")
        self.assertIn("current clocks", p.get_attribute("#run", "title"))

    def test_double_click_opens_this_miners_limits_not_reset(self):
        p = self.page
        p.locator('#miner-body tr[data-ip="192.0.2.2"] td').first.dblclick()
        p.wait_for_selector("#tuner")
        self.assertIn("Bravo", p.inner_text("#tuner-title"))
        self.assertFalse(p.is_visible("#confirm"))
        self.assertEqual(p.input_value("#tune-max_watts"), "25")
