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
