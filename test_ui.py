"""Exercise the local desktop page with Chrome and the real settings bridge."""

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
        app = dashboard.TunerDashboard()
        app._rows = [dashboard.blank_miner_row(m["nickname"], m["ip"]) for m in miners]
        bridge = dashboard.DashboardApi(app)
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
