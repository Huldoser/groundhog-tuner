"""Every guard, fallback, and error path of the dashboard and its page API."""

import sqlite3
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

import config
import dashboard
import history
from boards import board_for_record
from dashboard import ALL_AUTOTUNE_FIELDS, DashboardApi, TunerDashboard
from test_dashboard import blank_miner_row, temp_config

GAMMA_INFO = {"ASICModel": "BM1370", "boardVersion": "601", "hostname": "goose"}


def _gamma(ip="10.0.0.8", name="Alpha", **changes):
    miner = config.new_miner_record("BM1370 601", ip, name, config.get_default_config())
    miner.update(changes)
    return miner


class _InlineThread:
    """A thread that runs its target as soon as it starts."""

    def __init__(self, target=None, args=(), kwargs=None, daemon=None):
        self.target, self.args, self.kwargs = target, args, kwargs or {}

    def start(self):
        self.target(*self.args, **self.kwargs)


class _Thread:
    """A tuner thread the dashboard only asks about."""

    def __init__(self, ip, alive=True):
        self.miner_ip = ip
        self.alive = alive

    def is_alive(self):
        return self.alive

    def start(self):
        pass

    def join(self, timeout=None):
        pass


class HelperTests(unittest.TestCase):
    def test_a_start_below_its_min_is_an_order_error(self):
        fields = {"min_freq": 500, "start_freq": 400, "max_freq": 900}
        self.assertEqual(
            dashboard.limit_order_error(fields, "Alpha"),
            "Alpha: Frequency start must be at or above min.",
        )

    def test_plain_numbers_ignore_blanks_and_other_types(self):
        self.assertIsNone(dashboard._plain_number("   "))
        self.assertIsNone(dashboard._plain_number([1]))

    def test_share_counts_round_or_keep_their_fraction(self):
        self.assertEqual(dashboard.format_shares(10.6, 2), "11/2")
        self.assertEqual(dashboard._count_text(2.5), "2.5")

    def test_missing_replies_have_empty_titles(self):
        self.assertEqual(dashboard.format_hash_title(None), "")
        self.assertEqual(dashboard.format_share_title(None), "")
        self.assertEqual(dashboard.format_version_title(None), "")
        self.assertEqual(dashboard.pool_host(None), ("", False))
        self.assertIsNone(dashboard.wifi_reading(None))
        self.assertEqual(dashboard.pool_targets(None), [])

    def test_flags_read_text_numbers_and_anything_else(self):
        self.assertFalse(dashboard._flag_set(" false "))
        self.assertTrue(dashboard._flag_set("1"))
        self.assertTrue(dashboard._flag_set(object()))

    def test_reject_reasons_skip_broken_entries(self):
        info = {
            "sharesRejectedReasons": [
                "oops",
                {"message": "", "count": 2},
                {"message": "Stale", "count": None},
                {"message": "Duplicate", "count": 3},
            ]
        }
        self.assertEqual(dashboard.format_share_title(info), "Duplicate 3")

    def test_an_ipv6_address_has_no_scan_range(self):
        self.assertEqual(dashboard.subnet_range_for("fe80::1"), ("", ""))

    def test_local_address_falls_back_to_blank(self):
        with mock.patch("dashboard.socket.socket", side_effect=OSError):
            self.assertEqual(dashboard.local_ipv4(), "")
        sock = mock.Mock()
        sock.connect.side_effect = OSError
        sock.close.side_effect = OSError
        with mock.patch("dashboard.socket.socket", return_value=sock):
            self.assertEqual(dashboard.local_ipv4(), "")
        sock = mock.Mock()
        sock.getsockname.return_value = ("127.0.1.1", 0)
        with mock.patch("dashboard.socket.socket", return_value=sock):
            self.assertEqual(dashboard.local_ipv4(), "")

    def test_the_fleet_counts_trimming_miners(self):
        summary = dashboard.fleet_summary([{"phase": "trim", "hash": 1000}])
        self.assertEqual(summary["trim"], 1)

    def test_odds_and_waits_read_naturally(self):
        self.assertEqual(dashboard._one_in(0.75), "75%")
        self.assertEqual(dashboard._wait_text(3 * 86400), "3 days")
        self.assertEqual(dashboard._wait_text(7200), "2.0 hours")

    def test_an_unknown_alert_has_no_message(self):
        self.assertEqual(dashboard.alert_message("Alpha", "unknown"), "")

    def test_a_port_check_survives_a_failing_close(self):
        sock = mock.Mock()
        sock.close.side_effect = OSError
        self.assertTrue(dashboard.stratum_port_open("h", 1, connect=lambda *a: sock))

    def test_a_connection_without_close_still_counts(self):
        self.assertTrue(
            dashboard.stratum_port_open("h", 1, connect=lambda *a: object())
        )

    def test_a_failed_difficulty_read_is_blank(self):
        def get(url, timeout=None):
            raise OSError("offline")

        status = dashboard.read_network_status(get=get)
        self.assertEqual(status, {"difficulty": None, "pools": []})

    def test_release_lists_skip_broken_and_older_entries(self):
        self.assertEqual(dashboard.latest_stable_firmware(None), "")
        releases = [
            "oops",
            {"tag_name": "v2.15.3"},
            {"tag_name": "v2.14.0"},
        ]
        self.assertEqual(dashboard.latest_stable_firmware(releases), "v2.15.3")

    def test_tolerances_and_switches_from_odd_values(self):
        self.assertEqual(dashboard._configured_tolerance(None, "temp_tolerance"), 3)
        self.assertTrue(dashboard._as_bool(" Yes "))
        self.assertFalse(dashboard._as_bool("off"))
        self.assertEqual(dashboard._coerce_log_id("x"), 0)


class WindowTests(unittest.TestCase):
    def test_the_window_opens_the_local_page(self):
        window = mock.Mock()
        window.events.closing = mock.MagicMock()
        webview = types.ModuleType("webview")
        webview.create_window = mock.Mock(return_value=window)
        webview.start = mock.Mock()
        app = TunerDashboard()
        with (
            mock.patch.dict(sys.modules, {"webview": webview}),
            mock.patch.object(app, "start_background") as background,
        ):
            app.run()
        background.assert_called_once()
        url = webview.create_window.call_args.kwargs["url"]
        self.assertTrue(url.endswith("index.html"))
        self.assertTrue(dashboard.os.path.isabs(url))
        webview.start.assert_called_once_with(app._on_ready)
        self.assertIs(app._window, window)

    def test_window_exit_always_stops_and_joins_tuners_once(self):
        for exit_path in ("return", "closing", "error", "interrupt"):
            with self.subTest(exit_path=exit_path):
                app = TunerDashboard()
                worker = mock.Mock()
                app.running = True
                app.threads = [worker]
                app.stop_event = threading.Event()
                stop = threading.Event()
                app._miner_stops = {"miner": stop}
                webview = mock.MagicMock()
                if exit_path == "closing":
                    closing = webview.create_window.return_value.events.closing
                    webview.start.side_effect = lambda ready, event=closing: (
                        event.__iadd__.call_args.args[0]()
                    )
                with (
                    mock.patch.dict(sys.modules, {"webview": webview}),
                    mock.patch.object(app, "start_background"),
                ):
                    if exit_path in ("error", "interrupt"):
                        error = (
                            RuntimeError("window")
                            if exit_path == "error"
                            else KeyboardInterrupt()
                        )
                        webview.start.side_effect = error
                        with self.assertRaises(type(error)) as raised:
                            app.run()
                        self.assertIs(raised.exception, error)
                    else:
                        app.run()
                self.assertFalse(app.running)
                self.assertTrue(app.stop_event.is_set())
                self.assertTrue(stop.is_set())
                self.assertTrue(app._close_requested.is_set())
                self.assertTrue(app._scan_cancel.is_set())
                self.assertTrue(app._closed.is_set())
                self.assertTrue(app._wake.is_set())
                worker.join.assert_called_once_with(timeout=12)

    def test_failed_startup_stops_background_polling_before_propagating(self):
        for stage in ("second thread", "create window"):
            with self.subTest(stage=stage):
                app = TunerDashboard()
                error = RuntimeError(stage)
                webview = mock.Mock()
                webview.create_window.side_effect = error
                with (
                    mock.patch.dict(sys.modules, {"webview": webview}),
                    mock.patch.object(app, "load_rows"),
                    mock.patch("dashboard.threading.Thread") as thread,
                    self.assertRaises(RuntimeError) as raised,
                ):
                    if stage == "second thread":
                        thread.return_value.start.side_effect = [None, error]
                    app.run()
                self.assertIs(raised.exception, error)
                self.assertEqual(thread.return_value.start.call_count, 2)
                self.assertEqual(webview.create_window.called, stage == "create window")
                self.assertTrue(app._closed.is_set())
                self.assertTrue(app._wake.is_set())

    def test_without_pywebview_the_app_says_what_to_install(self):
        app = TunerDashboard()
        with (
            mock.patch.dict(sys.modules, {"webview": None}),
            mock.patch("builtins.print"),
            self.assertRaises(SystemExit) as stopped,
        ):
            app.run()
        self.assertIn("pip install", str(stopped.exception.code))

    def test_the_window_opens_maximized_when_it_can(self):
        app = TunerDashboard()
        app._on_ready()
        app._window = mock.Mock()
        app._window.maximize.side_effect = RuntimeError("no")
        app._on_ready()
        app._window.maximize.assert_called_once()

    def test_background_work_starts_once(self):
        app = TunerDashboard()
        with (
            mock.patch("dashboard.threading.Thread") as thread,
            mock.patch.object(app, "load_rows") as load,
        ):
            app.start_background()
            app.start_background()
        load.assert_called_once()
        self.assertEqual(thread.call_count, 2)

    def test_a_failed_fullscreen_toggle_is_reported(self):
        app = TunerDashboard()
        app._window = mock.Mock()
        app._window.toggle_fullscreen.side_effect = RuntimeError("no screen")
        self.assertEqual(app.set_fullscreen(True)["message"], "no screen")


class LoopTests(unittest.TestCase):
    def once(self, app):
        app._closed = mock.Mock()
        app._closed.is_set.side_effect = [False, True]
        app._closed.wait.return_value = False

    def test_the_network_loop_survives_every_failure(self):
        app = TunerDashboard()
        self.once(app)
        with (
            mock.patch("dashboard.load_config", side_effect=OSError),
            mock.patch.object(app, "_refresh_network", side_effect=RuntimeError),
            mock.patch.object(app, "_refresh_firmware_if_due", side_effect=OSError),
        ):
            app._network_loop()
        app._closed.wait.assert_called_once()

    def test_a_closed_window_stops_the_loops_before_they_start(self):
        app = TunerDashboard()
        app._closed.set()
        with mock.patch.object(app, "_refresh_network") as refresh:
            app._network_loop()
            app._display_loop()
        refresh.assert_not_called()

    def test_the_display_loop_survives_a_failed_read(self):
        app = TunerDashboard()
        self.once(app)
        app._wake = mock.Mock()
        with mock.patch.object(app, "refresh_once", side_effect=RuntimeError):
            app._display_loop()
        app._wake.wait.assert_called_once_with(dashboard.STATUS_REFRESH_SECONDS)

    def test_a_partial_refresh_joins_readers_before_allowing_a_retry(self):
        app = TunerDashboard()
        app._rows = [
            blank_miner_row("Alpha", "192.0.2.1"),
            blank_miner_row("Bravo", "192.0.2.2"),
        ]
        first, second = mock.Mock(), mock.Mock()
        second.start.side_effect = RuntimeError("refused")
        first.join.side_effect = lambda: self.assertTrue(app._status_refresh_running)
        with (
            mock.patch.object(app, "_apply_results") as apply,
            mock.patch("dashboard.get_system_info", return_value={}) as read,
        ):
            with (
                mock.patch("dashboard.threading.Thread", side_effect=[first, second]),
                self.assertRaisesRegex(RuntimeError, "refused"),
            ):
                app.refresh_once()
            first.join.assert_called_once_with()
            second.join.assert_not_called()
            apply.assert_not_called()
            self.assertFalse(app._status_refresh_running)
            app.refresh_once()
            self.assertEqual(read.call_count, 2)
            apply.assert_called_once()
            self.assertEqual(len(apply.call_args.args[0]), 2)

    def test_a_refresh_runs_once_at_a_time_and_only_with_miners(self):
        app = TunerDashboard()
        with mock.patch("dashboard.get_system_info") as read:
            app.refresh_once()
            app._rows = [blank_miner_row("Alpha", "10.0.0.8")]
            app._status_refresh_running = True
            app.refresh_once()
        read.assert_not_called()


class HistoryPathsTests(unittest.TestCase):
    def test_history_write_errors_are_logged(self):
        app = TunerDashboard()
        app._rows = [blank_miner_row("Alpha", "10.0.0.8")]
        app._history = mock.Mock()
        app._history.observe.side_effect = sqlite3.Error("locked")
        app._history.forget = mock.Mock()
        with mock.patch("dashboard.get_miner_status", return_value={}):
            app._record_history([("10.0.0.8", {})])
        with mock.patch(
            "dashboard.history.record_event", side_effect=sqlite3.Error("locked")
        ):
            app._note_fresh_start(["10.0.0.8"])
        texts = [line["text"] for line in app._log]
        self.assertTrue(any("History sample was not saved" in text for text in texts))
        self.assertTrue(any("was not marked in the history" in text for text in texts))

    def test_an_unreadable_history_is_reported(self):
        with temp_config():
            app = TunerDashboard()
            with mock.patch(
                "dashboard.history.period_samples", side_effect=sqlite3.Error("x")
            ):
                result = app.get_history({"metric": "efficiency"})
            self.assertFalse(result["ok"])
            self.assertIn("could not be read", result["message"])


class StartStopTests(unittest.TestCase):
    def test_start_waits_for_a_baseline_reset(self):
        app = TunerDashboard()
        app._baseline_reset_running = True
        result = app.start_autotuner()
        self.assertEqual(result["notice"]["title"], "Reset in Progress")

    def test_miners_missing_limits_are_skipped_with_a_notice(self):
        ready = _gamma("10.0.0.8", enabled=True)
        incomplete = _gamma("10.0.0.9", "Beta", enabled=True, max_freq="")
        with temp_config([ready, incomplete]):
            app = TunerDashboard()
            with mock.patch.object(
                app,
                "_miner_thread",
                return_value=(threading.Event(), _Thread("10.0.0.8")),
            ):
                result = app.start_autotuner()
            self.assertTrue(result["ok"])
            self.assertEqual(result["notice"]["title"], "Some miners skipped")
            self.assertIn("10.0.0.9: Missing max_freq", result["notice"]["message"])

    def test_no_complete_miner_means_no_start(self):
        with temp_config([_gamma(enabled=True, max_freq="")]):
            result = TunerDashboard().start_autotuner()
        self.assertEqual(result["notice"]["title"], "Incomplete Settings")

    def test_a_damaged_config_stops_the_confirmation(self):
        supra = config.new_miner_record(
            "BM1368 402",
            "10.0.0.2",
            "Supra",
            config.get_default_config(),
            board=dashboard.board_for_info(
                {"ASICModel": "BM1368", "boardVersion": "402"}
            ),
        )
        supra["enabled"] = True
        with temp_config([supra]):
            app = TunerDashboard()
            asked = app.start_autotuner()["confirm"]
            self.assertIn("Supra 402", asked["message"])
            with mock.patch("dashboard.modify_config", return_value=False):
                result = app.start_autotuner(confirmed=asked["token"])
        self.assertEqual(result["notice"]["title"], "Config file damaged")

    def test_a_stop_during_start_leaves_the_miners_stopped(self):
        with temp_config([_gamma(enabled=True)]):
            app = TunerDashboard()
            event = threading.Event()
            thread = _Thread("10.0.0.8")
            thread.start = lambda: setattr(app, "_stop_in_progress", True)
            with mock.patch.object(app, "_miner_thread", return_value=(event, thread)):
                result = app.start_autotuner()
        self.assertTrue(result["ok"])
        self.assertTrue(event.is_set())
        self.assertFalse(app.running)

    def test_stop_twice_or_with_nothing_running_is_fine(self):
        app = TunerDashboard()
        app.running = True
        self.assertEqual(app.stop_autotuner(), {"ok": True})
        self.assertFalse(app.running)
        app._stop_in_progress = True
        self.assertEqual(app.stop_autotuner(), {"ok": True})


class WorkerHandoffTests(unittest.TestCase):
    ip = "192.0.2.1"
    peer = "192.0.2.2"

    def _active(self, ip):
        app = TunerDashboard()
        app.running = True
        app.stop_event = threading.Event()
        app._miner_stops[ip] = threading.Event()
        app.threads = [_Thread(ip)]
        return app

    def _save(self, app, miner, mode="balanced", enabled=True):
        row = {
            "ip": miner["ip"],
            "enabled": enabled,
            "mode": mode,
            "fields": {k: str(miner[k]) for k in ALL_AUTOTUNE_FIELDS},
        }
        return app.save_autotuner_settings([row])

    def test_manual_commands_cannot_interrupt_worker_preparation(self):
        for hot in (False, True):
            miner = _gamma(self.ip, enabled=not hot)
            roster = [miner, _gamma(self.peer)] if hot else [miner]
            with (
                self.subTest(hot=hot),
                temp_config(roster),
                mock.patch(
                    "dashboard.restart_bitaxe", return_value="Restarting"
                ) as restart,
                mock.patch(
                    "dashboard.reset_miners_to_baseline", return_value=0
                ) as reset,
            ):
                app = self._active(self.peer) if hot else TunerDashboard()
                rejected = []

                def prepare(*args, app=app, rejected=rejected, **kwargs):
                    rejected.append(app.restart_miner(self.ip)["ok"])
                    rejected.append(app.reset_miner_baseline(self.ip)["ok"])
                    return threading.Event(), _Thread(self.ip)

                with mock.patch.object(app, "_miner_thread", side_effect=prepare):
                    result = self._save(app, miner) if hot else app.start_autotuner()
                self.assertTrue(result["ok"])
                self.assertEqual(rejected, [False, False])
                restart.assert_not_called()
                reset.assert_not_called()
                self.assertIn(self.ip, app._miner_stops)

    def test_launch_waits_for_a_manual_request_before_saving_or_starting(self):
        for hot in (False, True):
            for reset in (False, True):
                miner = _gamma(self.ip, enabled=not hot)
                roster = [miner, _gamma(self.peer)] if hot else [miner]
                with self.subTest(hot=hot, reset=reset), temp_config(roster):
                    app = self._active(self.peer) if hot else TunerDashboard()
                    action = app.reset_miner_baseline if reset else app.restart_miner
                    target = "reset_miners_to_baseline" if reset else "restart_bitaxe"
                    replies = []

                    def launch(app=app, miner=miner, hot=hot):
                        return self._save(app, miner) if hot else app.start_autotuner()

                    def manual(
                        *args,
                        launch=launch,
                        replies=replies,
                        reset=reset,
                        app=app,
                        hot=hot,
                        **kwargs,
                    ):
                        controls = app.get_snapshot(0)["controls"]
                        if hot:
                            self.assertEqual(controls["status"], "running")
                        replies.append(launch()["ok"])
                        return 0 if reset else f"{self.ip} -> Restarting"

                    with mock.patch.object(
                        app,
                        "_miner_thread",
                        return_value=(threading.Event(), _Thread(self.ip)),
                    ) as prepare:
                        with mock.patch.object(dashboard, target, side_effect=manual):
                            self.assertTrue(action(self.ip)["ok"])
                        self.assertEqual(replies, [False])
                        prepare.assert_not_called()
                        self.assertEqual(config.get_miners(), roster)
                        self.assertTrue(launch()["ok"])
                        prepare.assert_called_once()
                    if hot:
                        self.assertFalse(app._miner_stops[self.peer].is_set())

    def test_single_reset_reserves_its_target_before_reading_the_roster(self):
        with temp_config([_gamma(self.ip)]):
            app = TunerDashboard()
            deletions = []

            def read_roster():
                miners = config.get_miners()
                # A delete races the reset after it has read the old address.
                with mock.patch("dashboard.get_miners", config.get_miners):
                    deletions.append(app.remove_miner_address(self.ip)["ok"])
                return miners

            with (
                mock.patch("dashboard.get_miners", side_effect=read_roster),
                mock.patch.object(app, "log_message"),
                mock.patch(
                    "dashboard.reset_miners_to_baseline", return_value=0
                ) as reset,
            ):
                self.assertTrue(app.reset_miner_baseline(self.ip)["ok"])
            self.assertEqual(deletions, [False])
            self.assertEqual(reset.call_args.args[0], config.get_miners())
            self.assertTrue(app.remove_miner_address(self.ip)["ok"])
            with mock.patch.object(app, "_note_fresh_start") as note:
                self.assertFalse(app.reset_miner_baseline(self.ip)["ok"])
                note.assert_not_called()
            self.assertFalse(app._baseline_reset_running)

    def test_manual_restart_reserves_the_roster_but_not_pause(self):
        roster = [_gamma(self.ip, enabled=False), _gamma(self.peer)]
        with temp_config(roster):
            app = self._active(self.peer)
            peer_stop = app._miner_stops[self.peer]
            held, release = threading.Event(), threading.Event()

            def restart(ip):
                held.set()
                release.wait(3)
                return f"{ip} -> Restarting"

            with (
                mock.patch("dashboard.restart_bitaxe", side_effect=restart),
                mock.patch("dashboard.get_system_info", return_value=GAMMA_INFO),
                mock.patch.object(app, "_miner_thread") as prepare,
            ):
                command = threading.Thread(target=app.restart_miner, args=(self.ip,))
                command.start()
                try:
                    self.assertTrue(held.wait(1))
                    edited = app.edit_miner(self.ip, "Moved", "192.0.2.3")
                    removed = app.remove_miner_address(self.ip)
                    self.assertFalse(edited["ok"])
                    self.assertFalse(removed["ok"])
                    self.assertEqual(config.get_miners(), roster)
                    prepare.assert_not_called()
                    self.assertEqual(
                        app.get_snapshot(0)["controls"]["status"], "running"
                    )
                    with mock.patch("dashboard.threading.Thread", _InlineThread):
                        self.assertTrue(app.stop_autotuner()["ok"])
                    self.assertTrue(peer_stop.wait(1))
                    self.assertTrue(command.is_alive())
                finally:
                    release.set()
                    command.join(2)
                self.assertFalse(command.is_alive())

    def test_restart_reservation_is_released_after_a_failed_request(self):
        with temp_config([_gamma(self.ip)]):
            app = TunerDashboard()

            def refused(ip):
                controls = app.get_snapshot(0)["controls"]
                self.assertEqual(controls["status"], "restarting")
                self.assertFalse(controls["reset_enabled"])
                self.assertFalse(controls["restart_all_enabled"])
                self.assertFalse(app.restart_all_miners()["ok"])
                self.assertFalse(app.reset_baseline()["ok"])
                return f"Error restarting system at {ip}"

            with (
                mock.patch("dashboard.restart_bitaxe", side_effect=refused),
                mock.patch("dashboard.restart_miners") as fleet_restart,
                mock.patch("dashboard.reset_miners_to_baseline") as fleet_reset,
            ):
                self.assertFalse(app.restart_miner(self.ip)["ok"])
                fleet_restart.assert_not_called()
                fleet_reset.assert_not_called()
            self.assertEqual(app.get_snapshot(0)["controls"]["status"], "idle")

    def test_pause_and_close_cancel_a_start_before_workers_are_published(self):
        for action in ("stop_autotuner", "_on_closing"):
            with self.subTest(action=action), temp_config([_gamma(self.ip)]):
                app = TunerDashboard()
                thread = _Thread(self.ip)
                thread.start = mock.Mock()

                cancel = getattr(app, action)

                def prepare(*args, cancel=cancel, worker=thread):
                    cancel()
                    return threading.Event(), worker

                with mock.patch.object(app, "_miner_thread", side_effect=prepare):
                    result = app.start_autotuner()
                thread.start.assert_not_called()
                self.assertFalse(result["ok"])
                self.assertFalse(app.running)
                self.assertFalse(app._start_pending)
                self.assertEqual(app.threads, [])

    def test_start_can_retry_after_config_read_fails_while_reaping(self):
        with (
            temp_config([_gamma(self.ip)]),
            mock.patch("dashboard.local_ipv4", return_value=None),
        ):
            app = TunerDashboard()
            app.load_rows()
            draining = _Thread(self.ip)
            # Alive at admission's reap, gone at its busy check and second reap.
            draining.is_alive = mock.Mock(side_effect=[True, False, False])
            app.threads = [draining]
            with (
                mock.patch(
                    "dashboard.get_miner_status", return_value={"phase": "hold"}
                ),
                mock.patch("dashboard._publish_status") as publish,
                mock.patch(
                    "dashboard.get_miner_defaults", side_effect=OSError("config busy")
                ),
            ):
                with self.assertRaisesRegex(OSError, "config busy"):
                    app.start_autotuner()
                publish.assert_called_once_with(self.ip, phase="stopped")

            replacement = _Thread(self.ip)
            with mock.patch.object(
                app, "_miner_thread", return_value=(threading.Event(), replacement)
            ):
                self.assertTrue(app.start_autotuner()["ok"])
            self.assertEqual(app.threads, [replacement])
            self.assertFalse(app._start_pending)

    def test_close_cancels_start_between_launches(self):
        self._close_during_launch(hot=False, final=False)

    def test_close_cancels_start_at_the_final_launch(self):
        self._close_during_launch(hot=False, final=True)

    def test_close_cancels_handoff_between_launches(self):
        self._close_during_launch(hot=True, final=False)

    def test_close_cancels_handoff_at_the_final_launch(self):
        self._close_during_launch(hot=True, final=True)

    def _close_during_launch(self, *, hot, final):
        ips = [self.ip, self.peer]
        # Keep a distinct existing worker for the handoff.
        existing = "192.0.2.3"
        roster = [_gamma(ip, enabled=not hot) for ip in ips]
        if hot:
            roster.append(_gamma(existing))
        with temp_config(roster), mock.patch("dashboard.local_ipv4", return_value=None):
            app = self._active(existing) if hot else TunerDashboard()
            close = threading.Thread(target=app._on_closing)
            prepare = app._miner_thread
            attempted, launched, entered, late_entries = [], [], [], []
            first_entered = threading.Event()
            close_at = ips[-1] if final else ips[0]

            def monitor(ip, *args, stop_event, **kwargs):
                entered.append(ip)
                if app._scan_cancel.is_set():
                    late_entries.append(ip)
                    return
                if ip == ips[0]:
                    first_entered.set()
                stop_event.wait(2)

            def intercept(miner, *args, **kwargs):
                stop, thread = prepare(miner, *args, **kwargs)
                ip = miner["ip"]
                start = thread.start

                def launch():
                    attempted.append(ip)
                    if ip == ips[0]:
                        start()
                        self.assertTrue(first_entered.wait(2))
                    if ip == close_at:
                        close.start()
                        # Close has announced cancellation, but may still be
                        # waiting for this in-flight Thread.start to return.
                        self.assertTrue(app._scan_cancel.wait(2))
                    if ip != ips[0]:
                        start()
                        # Force the entry decision before Close can obtain the
                        # roster lock and signal this worker's stop event.
                        thread.join(2)
                        self.assertFalse(thread.is_alive())
                    launched.append((thread, stop))

                thread.start = launch
                return stop, thread

            with (
                mock.patch.object(app, "_miner_thread", side_effect=intercept),
                mock.patch("dashboard.monitor_and_adjust", side_effect=monitor),
            ):
                try:
                    if hot:
                        rows = [
                            {
                                "ip": miner["ip"],
                                "enabled": True,
                                "mode": "balanced",
                                "fields": {
                                    k: str(miner[k]) for k in ALL_AUTOTUNE_FIELDS
                                },
                            }
                            for miner in roster[:2]
                        ]
                        result = app.save_autotuner_settings(rows)
                    else:
                        result = app.start_autotuner()
                finally:
                    if close.ident is not None:
                        close.join(3)
                    for thread, _ in launched:
                        thread.join(3)

            self.assertFalse(close.is_alive())
            self.assertTrue(app._closed.is_set())
            self.assertTrue(app.stop_event.is_set())
            self.assertEqual(attempted, ips if final else ips[:1])
            self.assertEqual(late_entries, [])
            self.assertEqual(entered, ips[:1])
            self.assertTrue(all(stop.is_set() for _, stop in launched))
            self.assertTrue(all(not thread.is_alive() for thread, _ in launched))
            self.assertCountEqual(
                [thread.miner_ip for thread in app.threads],
                attempted + ([existing] if hot else []),
            )
            self.assertFalse(app.running)
            self.assertFalse(app._start_pending)
            self.assertEqual(result["ok"], hot)  # Handoff settings were saved.
            self.assertFalse(
                any("Starting autotuning for" in m["text"] for m in app._log)
            )
            if hot:
                self.assertTrue(all(miner["enabled"] for miner in config.get_miners()))
                self.assertTrue(app._miner_stops[existing].is_set())
            else:
                self.assertIn("cancelled", result["notice"]["message"])

    def test_snapshot_reaps_the_last_worker_before_start_returns(self):
        with temp_config([_gamma(self.ip)]):
            app = TunerDashboard()
            worker = _Thread(self.ip, alive=False)
            with (
                mock.patch.object(
                    app, "_miner_thread", return_value=(threading.Event(), worker)
                ),
                mock.patch.object(
                    app._wake, "set", side_effect=lambda: app.get_snapshot(0)
                ),
            ):
                self.assertTrue(app.start_autotuner()["ok"])
            self.assertEqual(app.threads, [])
            self.assertEqual(app.get_snapshot(0)["controls"]["status"], "idle")
            self.assertFalse(app.running)
            worker.alive = True
            with mock.patch.object(
                app, "_miner_thread", return_value=(threading.Event(), worker)
            ):
                self.assertTrue(app.start_autotuner()["ok"])
            self.assertTrue(app.running)

    def test_failed_start_stops_and_tracks_only_the_workers_that_launched(self):
        with temp_config([_gamma(self.ip), _gamma(self.peer)]):
            app = TunerDashboard()
            first = _Thread(self.ip)
            event = threading.Event()
            second = _Thread(self.peer, alive=False)
            second.start = mock.Mock(side_effect=RuntimeError("cannot start thread"))
            with mock.patch.object(
                app,
                "_miner_thread",
                side_effect=[(event, first), (threading.Event(), second)],
            ):
                result = app.start_autotuner()
            self.assertFalse(result["ok"])
            self.assertIn(self.peer, result["notice"]["message"])
            self.assertTrue(event.is_set())
            self.assertTrue(app.stop_event.is_set())
            self.assertFalse(app.running)
            self.assertFalse(app._start_pending)
            self.assertEqual(app.threads, [first])
            self.assertEqual(app.get_snapshot(0)["controls"]["status"], "stopping")
            first.alive = False
            self.assertEqual(app.get_snapshot(0)["controls"]["status"], "idle")

    def test_pause_can_finish_when_the_join_thread_cannot_start(self):
        with temp_config([_gamma(self.ip)]):
            app = self._active(self.ip)
            worker = app.threads[0]
            with mock.patch.object(
                threading.Thread,
                "start",
                side_effect=RuntimeError("cannot start thread"),
            ):
                self.assertTrue(app.stop_autotuner()["ok"])
            self.assertTrue(app._miner_stops[self.ip].is_set())
            self.assertEqual(app.get_snapshot(0)["controls"]["status"], "stopping")
            worker.alive = False
            self.assertEqual(app.get_snapshot(0)["controls"]["status"], "idle")

    def test_failed_hot_start_keeps_the_saved_change_and_running_peer(self):
        miner = _gamma(self.ip, enabled=False)
        with temp_config([_gamma(self.peer), miner]):
            app = self._active(self.peer)
            attempted = _Thread(self.ip, alive=False)
            attempted.start = mock.Mock(side_effect=OSError("cannot start thread"))
            with mock.patch.object(
                app, "_miner_thread", return_value=(threading.Event(), attempted)
            ):
                result = self._save(app, miner)
            self.assertTrue(result["ok"])
            self.assertTrue(config.get_miners()[1]["enabled"])
            self.assertTrue(app.running)
            self.assertEqual([t.miner_ip for t in app.threads], [self.peer])
            self.assertNotIn(self.ip, app._miner_stops)
            self.assertFalse(app._miner_stops[self.peer].is_set())
            errors = [entry["text"] for entry in app._log if entry["level"] == "error"]
            self.assertIn("Could not start tuning", errors[0])
            self.assertFalse(any("Starting autotuning" in m["text"] for m in app._log))

    def test_last_worker_exit_during_a_change_does_not_cancel_the_replacement(self):
        miner = _gamma(self.ip)
        for change in ("mode", "address", "disable"):
            with self.subTest(change=change), temp_config([miner]):
                app = self._active(self.ip)
                old = app.threads[0]
                signal = app._signal_miner_stop
                destination = self.peer if change == "address" else self.ip
                successor = _Thread(destination)
                successor.start = mock.Mock()

                def leave(ip, signal=signal, old=old, app=app):
                    signal(ip)
                    old.alive = False
                    app.get_snapshot(0)

                with (
                    mock.patch.object(app, "_signal_miner_stop", side_effect=leave),
                    mock.patch("dashboard.get_system_info", return_value=GAMMA_INFO),
                    mock.patch.object(
                        app,
                        "_miner_thread",
                        return_value=(threading.Event(), successor),
                    ),
                ):
                    if change == "address":
                        result = app.edit_miner(self.ip, "Moved", destination)
                    else:
                        result = self._save(
                            app, miner, "efficiency", change != "disable"
                        )
                self.assertTrue(result["ok"])
                if change == "disable":
                    successor.start.assert_not_called()
                    self.assertFalse(app.running)
                else:
                    successor.start.assert_called_once_with()
                    self.assertTrue(app.running)
                    self.assertEqual(app.threads, [successor])
                    self.assertFalse(app._miner_stops[destination].is_set())

    def test_concurrent_enables_leave_one_worker_that_pause_can_reach(self):
        miner = _gamma(self.ip, enabled=False)
        with temp_config([_gamma(self.peer), miner]):
            app = self._active(self.peer)
            prepared = threading.Event()
            release = threading.Event()
            events = []
            results = []

            def prepare(*args, **kwargs):
                event = threading.Event()
                events.append(event)
                if len(events) == 1:
                    prepared.set()
                    release.wait(5)
                return event, _Thread(self.ip)

            def enable():
                results.append(self._save(app, miner)["ok"])

            first, second = (threading.Thread(target=enable) for _ in range(2))
            with mock.patch.object(app, "_miner_thread", side_effect=prepare):
                first.start()
                try:
                    self.assertTrue(prepared.wait(2))
                    second.start()
                    second.join(0.1)
                finally:
                    release.set()
                    first.join(2)
                second.join(2)
            self.assertEqual(results, [True, True])
            app._signal_all_stops()
            self.assertEqual([event.is_set() for event in events], [True])
            self.assertCountEqual(
                [t.miner_ip for t in app.threads], [self.ip, self.peer]
            )

    def test_worker_exiting_between_liveness_checks_is_not_lost(self):
        for stopping in (False, True):
            with self.subTest(stopping=stopping), temp_config([_gamma(self.ip)]):
                app = self._active(self.ip)
                thread = app.threads[0]
                thread.is_alive = mock.Mock(side_effect=[True, False, False, False])
                app._stop_in_progress = stopping
                with mock.patch.object(app, "_publish_stopped_phases") as publish:
                    if stopping:
                        app._finish_stop()
                    app.get_snapshot(0)
                    controls = app.get_snapshot(0)["controls"]
                    self.assertEqual(controls["status"], "idle")
                    publish.assert_any_call([thread])
                    self.assertFalse(app.threads)

    def test_pause_publishes_stopped_before_another_session_can_take_over(self):
        with temp_config([_gamma(self.ip)]):
            app = self._active(self.ip)
            app.running = False
            app._stop_in_progress = True
            app.threads[0].alive = False
            phases = []
            replacement = _Thread(self.ip)
            replacement.start = lambda: phases.append("climb")

            def publish(ip, *, phase):
                # Start arrives after the old worker's last phase was checked.
                app.start_autotuner()
                phases.append(phase)

            with (
                mock.patch(
                    "dashboard.get_miner_status", return_value={"phase": "hold"}
                ),
                mock.patch("dashboard._publish_status", side_effect=publish),
                mock.patch.object(
                    app, "_miner_thread", return_value=(threading.Event(), replacement)
                ),
            ):
                app._finish_stop()
                self.assertEqual(phases, ["stopped"])
                self.assertTrue(app.start_autotuner()["ok"])
                self.assertEqual(phases, ["stopped", "climb"])

    def test_pause_during_a_mode_change_does_not_revive_the_session(self):
        miner = _gamma(self.ip)
        with temp_config([miner]):
            app = self._active(self.ip)
            old = app.threads[0]
            new = _Thread(self.ip)
            new.start = mock.Mock()

            def prepare(*args, **kwargs):
                old.alive = False
                app.stop_autotuner()
                return threading.Event(), new

            with (
                mock.patch.object(app, "_miner_thread", side_effect=prepare),
                mock.patch("dashboard.threading.Thread", _InlineThread),
            ):
                self.assertTrue(self._save(app, miner, "efficiency")["ok"])
            self.assertFalse(app.running)
            self.assertTrue(app.stop_event.is_set())
            new.start.assert_not_called()
            self.assertFalse(app.threads)

    def test_cancelled_replacement_waits_but_never_enters_the_monitor(self):
        with temp_config([_gamma(self.ip)]):
            app = TunerDashboard()
            previous = _Thread(self.ip)
            previous.join = mock.Mock()
            with mock.patch("dashboard.monitor_and_adjust") as monitor:
                event, worker = app._miner_thread(_gamma(self.ip), 5, 0, after=previous)
                # A later replacement may already be queued behind this one.
                previous.join.side_effect = event.set
                worker.start()
                worker.join(timeout=2)
                self.assertFalse(worker.is_alive())
                previous.join.assert_called_once_with()
                monitor.assert_not_called()

    def test_snapshot_cannot_reap_a_worker_before_start(self):
        miner = _gamma(self.ip, enabled=False)
        with temp_config([_gamma(self.peer), miner]):
            app = self._active(self.peer)
            new = _Thread(self.ip, alive=False)

            def launch():
                app.get_snapshot(0)
                new.alive = True

            new.start = launch
            with mock.patch.object(
                app, "_miner_thread", return_value=(threading.Event(), new)
            ):
                self.assertTrue(self._save(app, miner)["ok"])
            self.assertIn(new, app.threads)


class BaselineTests(unittest.TestCase):
    def test_a_second_reset_waits_for_the_first(self):
        app = TunerDashboard()
        app._baseline_reset_running = True
        self.assertEqual(app.reset_baseline()["notice"]["title"], "Reset in Progress")
        with temp_config([_gamma()]):
            self.assertEqual(
                app.reset_miner_baseline("10.0.0.8")["notice"]["title"],
                "Reset in Progress",
            )
            app._baseline_reset_running = False
            app._restart_running = True
            self.assertEqual(
                app.reset_miner_baseline("10.0.0.8")["notice"]["title"],
                "Restart in Progress",
            )

    def test_a_reset_needs_a_miner(self):
        with temp_config():
            app = TunerDashboard()
            self.assertEqual(app.reset_baseline()["notice"]["title"], "No Miners Found")
            self.assertFalse(app._baseline_reset_running)
            self.assertEqual(
                app.reset_miner_baseline("")["notice"]["title"], "No Selection"
            )


class SetupAndLimitsTests(unittest.TestCase):
    def test_setup_prefills_the_scan_range_from_the_local_address(self):
        with temp_config(), mock.patch("dashboard.socket.socket") as socket:
            socket.return_value.getsockname.return_value = ("192.0.2.10", 0)
            setup = TunerDashboard().get_setup_state()
        self.assertEqual(
            setup["scan_range"], {"start": "192.0.2.1", "end": "192.0.2.254"}
        )

    def test_setup_refuses_odd_answers_and_a_damaged_config(self):
        app = TunerDashboard()
        self.assertFalse(app.complete_setup(None)["ok"])
        with temp_config():
            with mock.patch("dashboard.modify_config", return_value=False):
                result = app.complete_setup({"cooling": "stock", "goal": "balance"})
            self.assertEqual(result["notice"]["title"], "Config file damaged")
            done = app.complete_setup({"cooling": "stock", "goal": "balance"})
            self.assertTrue(done["ok"])
            self.assertEqual(config.load_config()["supply_watts"], "")
            self.assertFalse(app._wake.is_set())

    def test_one_section_set_for_two_miners_on_the_same_board(self):
        with temp_config([_gamma("10.0.0.8"), _gamma("10.0.0.9", "Beta")]):
            sections = TunerDashboard().get_hardware_limits()["sections"]
        self.assertFalse(any(":" in section["title"] for section in sections))


class BackgroundActionTests(unittest.TestCase):
    def test_reset_marks_saved_stock_clocks_with_broken_console_output(self):
        miner = _gamma(start_freq=600, start_volt=1200)
        ip = miner["ip"]
        with (
            temp_config([miner]),
            mock.patch("autotune.set_system_settings", return_value="Applied"),
            mock.patch.object(
                config, "print", create=True, side_effect=BrokenPipeError("closed pipe")
            ),
        ):
            app = TunerDashboard()
            result = app.reset_miner_baseline(ip)
            saved = config.get_miners()[0]
            self.assertEqual(
                (saved["start_freq"], saved["start_volt"]),
                board_for_record(miner).stock_clocks,
            )
            self.assertTrue(result["ok"], result)
            self.assertEqual(set(history.last_events("reset")), {ip})

    def test_reset_does_not_mark_an_address_removed_before_persistence(self):
        miner = _gamma()

        def apply_and_remove(*_args):
            saved = config.load_config()
            saved["miners"] = []
            config.save_config(saved)
            return "Applied"

        with (
            temp_config([miner]),
            mock.patch("autotune.set_system_settings", side_effect=apply_and_remove),
        ):
            app = TunerDashboard()
            result = app.reset_miner_baseline(miner["ip"])
            self.assertEqual(config.get_miners(), [])
            self.assertFalse(result["ok"], result)
            self.assertEqual(history.last_events("reset"), {})
            self.assertEqual(app._log[-1]["level"], "error")

    def test_reset_does_not_mark_a_failed_config_write(self):
        miner = _gamma(start_freq=600, start_volt=1200)
        with (
            temp_config([miner]) as path,
            mock.patch("autotune.set_system_settings", return_value="Applied"),
            mock.patch("config.os.replace", side_effect=OSError("disk write failed")),
        ):
            app = TunerDashboard()
            before = Path(path).read_bytes()
            result = app.reset_miner_baseline(miner["ip"])
            self.assertEqual(Path(path).read_bytes(), before)
            self.assertFalse(result["ok"], result)
            self.assertIn("disk write failed", result["message"])
            self.assertEqual(history.last_events("reset"), {})
            self.assertEqual(app._log[-1]["level"], "error")

    def test_interrupted_work_is_not_reported_as_a_successful_batch(self):
        for method, target in (
            ("reset_baseline", "reset_miners_to_baseline"),
            ("restart_all_miners", "restart_miners"),
        ):
            with (
                self.subTest(method=method),
                temp_config([_gamma()]),
                mock.patch("dashboard.threading.Thread", _InlineThread),
                mock.patch.object(
                    dashboard, target, side_effect=OSError("interrupted")
                ),
                mock.patch("dashboard.history.record_event") as record,
            ):
                app = TunerDashboard()
                result = getattr(app, method)()
                self.assertTrue(result["ok"])  # The thread itself started.
                self.assertEqual(app._log[-1]["level"], "error")
                self.assertNotIn("success", [line["level"] for line in app._log])
                self.assertEqual(app.get_snapshot(0)["controls"]["status"], "idle")
                record.assert_not_called()

    def test_interrupted_single_reset_does_not_mark_history_or_block_retry(self):
        ip = "192.0.2.1"
        with (
            temp_config([_gamma(ip)]),
            mock.patch("autotune.set_system_settings", side_effect=OSError("stopped")),
            mock.patch("dashboard.history.record_event") as record,
        ):
            app = TunerDashboard()
            result = app.reset_miner_baseline(ip)
            self.assertFalse(result["ok"])
            self.assertEqual(result["notice"]["title"], "Reset Failed")
            self.assertEqual(app._log[-1]["level"], "error")
            self.assertTrue(app.get_snapshot(0)["controls"]["reset_enabled"])
            record.assert_not_called()

    def test_interrupted_reset_only_marks_the_miners_it_finished(self):
        miners = [_gamma(f"192.0.2.{n}") for n in range(1, 4)]
        with (
            temp_config(miners),
            mock.patch("dashboard.threading.Thread", _InlineThread),
            mock.patch("autotune.time"),
            mock.patch(
                "autotune.set_system_settings",
                side_effect=["Applied settings", OSError("interrupted")],
            ) as write,
            mock.patch("dashboard.history.record_event") as record,
        ):
            app = TunerDashboard()
            self.assertTrue(app.reset_baseline()["ok"])
            self.assertEqual(write.call_count, 2)
            self.assertEqual(app._log[-1]["level"], "error")
            record.assert_called_once_with(miners[0]["ip"], "reset")

    def test_refused_launch_leaves_controls_ready_for_an_explicit_retry(self):
        ip = "192.0.2.1"
        for method, args, target, expected in (
            ("reset_baseline", (), "reset_miners_to_baseline", 0),
            ("restart_all_miners", (), "restart_miners", 0),
            ("start_scan", (ip, ip), "detect_miners", []),
        ):
            with (
                self.subTest(method=method),
                temp_config([_gamma(ip)]),
                mock.patch.object(dashboard, target, return_value=expected) as work,
            ):
                app = TunerDashboard()
                app.load_rows()
                api = DashboardApi(app)
                action = getattr(api, method)
                if method != "start_scan":
                    args = ([api.get_snapshot()["miners"][0]["row_id"]],)
                with mock.patch.object(
                    threading.Thread, "start", side_effect=RuntimeError("refused")
                ):
                    result = action(*args)
                self.assertFalse(result["ok"])
                self.assertIn("Could not start", result["message"])
                self.assertEqual(result["notice"]["level"], "error")
                work.assert_not_called()
                snapshot = app.get_snapshot(0)
                self.assertEqual(
                    [entry["level"] for entry in snapshot["log"]], ["success", "error"]
                )
                controls = snapshot["controls"]
                self.assertEqual(controls["status"], "idle")
                self.assertTrue(controls["reset_enabled"])
                self.assertTrue(controls["restart_all_enabled"])
                self.assertTrue(controls["scan_enabled"])
                self.assertIsNone(snapshot["scan"])
                with mock.patch("dashboard.threading.Thread", _InlineThread):
                    self.assertTrue(action(*args)["ok"])
                work.assert_called_once()

    def test_actions_release_controls_when_the_saved_roster_is_unreadable(self):
        ip = "192.0.2.1"
        for method, args, worker in (
            ("reset_baseline", (), "reset_miners_to_baseline"),
            ("restart_all_miners", (), "restart_miners"),
            ("reset_miner_baseline", (ip,), "reset_miners_to_baseline"),
            ("restart_miner", (ip,), "restart_bitaxe"),
        ):
            with (
                self.subTest(method=method),
                temp_config([_gamma(ip)]),
                mock.patch.object(dashboard, worker, return_value=0) as work,
            ):
                app = TunerDashboard()
                app.load_rows()
                api = DashboardApi(app)
                action = getattr(api, method)
                row_id = api.get_snapshot()["miners"][0]["row_id"]
                args = (*args, row_id) if args else ([row_id],)
                if method == "restart_miner":
                    work.return_value = "Restarting"
                with (
                    mock.patch.object(
                        config,
                        "open",
                        create=True,
                        side_effect=PermissionError("denied"),
                    ),
                    mock.patch.object(threading.Thread, "start") as launch,
                ):
                    result = action(*args)
                    snapshot = app.get_snapshot(0)
                launch.assert_not_called()
                work.assert_not_called()
                self.assertFalse(result["ok"])
                self.assertIn("read the saved miner list", result["message"])
                self.assertEqual(result["notice"]["level"], "error")
                self.assertEqual(snapshot["log"][-1]["level"], "error")
                self.assertEqual(snapshot["controls"]["status"], "idle")
                self.assertTrue(snapshot["controls"]["reset_enabled"])
                self.assertTrue(snapshot["controls"]["restart_all_enabled"])
                with mock.patch("dashboard.threading.Thread", _InlineThread):
                    self.assertTrue(action(*args)["ok"])
                work.assert_called_once()

    def test_started_scan_reports_unreadable_settings_and_releases_controls(self):
        ip = "192.0.2.1"
        with temp_config([_gamma(ip)]):
            app = TunerDashboard()
            app.load_rows()
            with mock.patch("dashboard.threading.Thread") as worker:
                self.assertTrue(app.start_scan(ip, ip)["ok"])
            with (
                mock.patch.object(
                    config, "open", create=True, side_effect=PermissionError("denied")
                ),
                mock.patch("config.requests.get") as probe,
            ):
                worker.call_args.kwargs["target"]()
                snapshot = app.get_snapshot(0)
            probe.assert_not_called()
            self.assertIn("Scan failed: denied", snapshot["log"][-1]["text"])
            self.assertEqual(snapshot["log"][-1]["level"], "error")
            self.assertEqual([row["ip"] for row in snapshot["miners"]], [ip])
            self.assertTrue(snapshot["controls"]["scan_enabled"])
            self.assertIsNone(snapshot["scan"])

    def test_refused_scan_launch_reports_failure_with_unreadable_settings(self):
        ip = "192.0.2.1"
        with (
            temp_config([_gamma(ip)]),
            mock.patch("dashboard.detect_miners", return_value=[]) as detect,
        ):
            app = TunerDashboard()
            api = DashboardApi(app)
            with (
                mock.patch.object(
                    config, "open", create=True, side_effect=PermissionError("denied")
                ),
                mock.patch.object(
                    threading.Thread, "start", side_effect=RuntimeError("refused")
                ),
            ):
                result = api.start_scan(ip, ip)
                snapshot = app.get_snapshot(0)
            self.assertFalse(result["ok"])
            self.assertIn("Could not start the network scan", result["message"])
            self.assertEqual(result["notice"]["level"], "error")
            self.assertEqual(snapshot["log"][-1]["level"], "error")
            self.assertIn(result["message"], snapshot["log"][-1]["text"])
            self.assertTrue(snapshot["controls"]["scan_enabled"])
            self.assertIsNone(snapshot["scan"])
            detect.assert_not_called()
            with mock.patch("dashboard.threading.Thread", _InlineThread):
                self.assertTrue(api.start_scan(ip, ip)["ok"])
            detect.assert_called_once()

    def test_refused_scan_launch_logs_retry_without_reading_a_malformed_roster(self):
        ip = "192.0.2.1"
        with (
            temp_config([None]),
            mock.patch("dashboard.detect_miners", return_value=[]) as detect,
        ):
            app = TunerDashboard()
            api = DashboardApi(app)
            with (
                mock.patch("dashboard.get_miners", wraps=config.get_miners) as roster,
                mock.patch.object(
                    threading.Thread, "start", side_effect=RuntimeError("refused")
                ),
            ):
                result = api.start_scan(ip, ip)
            roster.assert_not_called()
            detect.assert_not_called()
            self.assertFalse(result["ok"])
            self.assertIn("Please try again.", result["message"])
            self.assertEqual(result["notice"]["level"], "error")
            snapshot = app.get_snapshot(0)
            self.assertEqual([line["level"] for line in snapshot["log"]], ["error"])
            self.assertIn(result["message"], snapshot["log"][-1]["text"])
            self.assertTrue(snapshot["controls"]["scan_enabled"])
            self.assertIsNone(snapshot["scan"])
            saved = config.get_default_config()
            saved["miners"] = [_gamma(ip)]
            config.save_config(saved)
            with mock.patch("dashboard.threading.Thread", _InlineThread):
                self.assertTrue(api.start_scan(ip, ip)["ok"])
            detect.assert_called_once()
            self.assertEqual(app.get_snapshot(0)["log"][-1]["level"], "success")

    def test_started_scan_logs_original_failure_after_roster_becomes_malformed(self):
        ip = "192.0.2.1"

        def fail_scan(*_args, **_kwargs):
            saved = config.load_config()
            saved["miners"] = [None]
            config.save_config(saved)
            raise OSError("discovery interrupted")

        with (
            temp_config([_gamma(ip, "Alpha")]),
            mock.patch("dashboard.threading.Thread", _InlineThread),
            mock.patch("dashboard.detect_miners", side_effect=fail_scan) as detect,
        ):
            app = TunerDashboard()
            self.assertTrue(app.start_scan(ip, ip)["ok"])
            detect.assert_called_once()
            snapshot = app.get_snapshot(0)
            self.assertEqual(
                [line["level"] for line in snapshot["log"]], ["info", "error"]
            )
            self.assertIn("Scanning network from Alpha", snapshot["log"][0]["text"])
            self.assertIn(
                "Scan failed: discovery interrupted", snapshot["log"][-1]["text"]
            )
            self.assertTrue(snapshot["controls"]["scan_enabled"])
            self.assertIsNone(snapshot["scan"])


class ScanTests(unittest.TestCase):
    def start(self, app, found=None, error=None, cancel=False):
        def detect(start, end, on_progress=None, should_cancel=None):
            on_progress(1, 2, start)
            if cancel:
                app._scan_cancel.set()
            if error is not None:
                raise error
            return found or []

        with (
            mock.patch("dashboard.detect_miners", side_effect=detect),
            mock.patch("dashboard.threading.Thread", _InlineThread),
            mock.patch.object(app, "load_rows"),
        ):
            return app.start_scan("10.0.0.1", "10.0.0.2")

    def test_bad_ranges_are_refused(self):
        app = TunerDashboard()
        self.assertIn("valid", app.start_scan("10.0.0.1", "nope")["message"])
        self.assertIn("after", app.start_scan("10.0.0.9", "10.0.0.1")["message"])

    def test_a_scan_reports_what_it_added(self):
        app = TunerDashboard()
        self.assertEqual(self.start(app, found=[{"ip": "10.0.0.1"}]), {"ok": True})
        self.assertFalse(app._scan_running)
        self.assertIsNone(app._scan)
        self.assertTrue(any("Added 1 miner" in line["text"] for line in app._log))

    def test_a_cancelled_or_failed_scan_says_so(self):
        app = TunerDashboard()
        self.start(app, cancel=True)
        self.start(app, error=RuntimeError("socket"))
        texts = [line["text"] for line in app._log]
        self.assertTrue(any(text.endswith("Scan cancelled.") for text in texts))
        self.assertTrue(any("Scan failed: socket" in text for text in texts))

    def test_one_scan_at_a_time_and_cancel(self):
        app = TunerDashboard()
        self.assertEqual(app.cancel_scan(), {"ok": True, "running": False})
        app._scan_running = True
        app._scan = {"message": "Checking"}
        self.assertEqual(
            app.start_scan("10.0.0.1", "10.0.0.2")["message"],
            "A scan is already running.",
        )
        self.assertEqual(app.cancel_scan(), {"ok": True, "running": True})
        self.assertEqual(app._scan["message"], "Stopping scan...")
        self.assertTrue(app._scan_cancel.is_set())
        app._scan = None
        self.assertEqual(app.cancel_scan(), {"ok": True, "running": True})

    def test_progress_after_the_scan_ended_is_ignored(self):
        app = TunerDashboard()

        def detect(start, end, on_progress=None, should_cancel=None):
            app._scan = None
            on_progress(1, 2, start)
            return []

        with (
            mock.patch("dashboard.detect_miners", side_effect=detect),
            mock.patch("dashboard.threading.Thread", _InlineThread),
            mock.patch.object(app, "load_rows"),
        ):
            self.assertTrue(app.start_scan("10.0.0.1", "10.0.0.2")["ok"])


class RowActionTests(unittest.TestCase):
    def test_a_replacement_gets_a_new_identity_and_no_previous_readings(self):
        ip, peer = "192.0.2.1", "192.0.2.2"
        with temp_config([_gamma(ip), _gamma(peer, "Bravo")]):
            app = TunerDashboard()
            app.load_rows()
            original = app.get_snapshot()["miners"][0]
            app._rows[0]["freq"] = "700"
            config.update_miner(peer, {"nickname": "Peer"})
            app.load_rows()
            kept = app.get_snapshot()["miners"][0]
            self.assertEqual(kept["freq"], "700")
            saved = config.load_config()
            config.remove_miner(ip)
            config.save_config(saved)
            app.load_rows()
            replaced = app.get_snapshot()["miners"][0]
            self.assertEqual(replaced["freq"], original["freq"])
            self.assertIsInstance(original["row_id"], str)
            self.assertEqual(kept["row_id"], original["row_id"])
            self.assertNotEqual(replaced["row_id"], original["row_id"])
            self.assertNotIn("row_id", config.get_miner_defaults(ip))

    def test_page_edit_requires_the_displayed_miner_before_probing(self):
        ip, peer, destination = "192.0.2.1", "192.0.2.2", "192.0.2.3"
        with temp_config([_gamma(ip), _gamma(peer, "Bravo")]):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            original = api.get_snapshot()["miners"][0]["row_id"]
            saved = config.load_config()
            config.remove_miner(ip)
            config.save_config(saved)
            stop = app._miner_stops[ip] = threading.Event()
            with mock.patch(
                "dashboard.get_system_info", return_value=GAMMA_INFO
            ) as probe:
                result = api.edit_miner(ip, "Old form", destination)
                self.assertFalse(result["ok"])
                for value in (original, True, ""):
                    reply = api.edit_miner(ip, "Old form", destination, "", value)
                    self.assertFalse(reply["ok"])
                    self.assertIn("changed", reply["message"])
                probe.assert_not_called()
                self.assertFalse(stop.is_set())
                self.assertEqual(config.load_config(), saved)
                app.load_rows()
                fresh = api.get_snapshot()["miners"][0]["row_id"]
                config.update_miner(peer, {"nickname": "Peer"})
                self.assertTrue(
                    api.edit_miner(ip, "Moved", destination, "", fresh)["ok"]
                )
                probe.assert_called_once_with(destination)
                self.assertTrue(stop.is_set())
                self.assertEqual(
                    config.get_miner_defaults(destination)["nickname"], "Moved"
                )

    def test_fleet_commands_cannot_add_or_replace_a_confirmed_target(self):
        ip, peer = "192.0.2.1", "192.0.2.2"
        with (
            temp_config([_gamma(ip)]),
            mock.patch("dashboard.threading.Thread", _InlineThread),
            mock.patch("dashboard.restart_miners", return_value=0) as restart,
            mock.patch("dashboard.reset_miners_to_baseline", return_value=0) as reset,
        ):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            actions = (api.restart_all_miners, api.reset_baseline)
            for action in actions:
                with self.subTest(method=action.__name__, case="unscoped"):
                    self.assertFalse(action()["ok"])
            before = [row["row_id"] for row in api.get_snapshot()["miners"]]
            saved = config.load_config()
            saved["miners"].append(_gamma(peer, "Bravo"))
            config.save_config(saved)
            for action in actions:
                self.assertFalse(action(before)["ok"])
            app.load_rows()
            both = [row["row_id"] for row in api.get_snapshot()["miners"]]
            config.update_miner(peer, {"board": "402"})
            for action in actions:
                self.assertFalse(action(both)["ok"])
            for invalid in (None, [_gamma(ip)] * 2, [None], [{}], [{"ip": " "}]):
                with mock.patch("dashboard.get_miners", return_value=invalid):
                    for action in actions:
                        self.assertFalse(action(before * 2)["ok"])
            restart.assert_not_called()
            reset.assert_not_called()
            app.load_rows()
            fresh = [row["row_id"] for row in api.get_snapshot()["miners"]]
            config.update_miner(ip, {"nickname": "Renamed"})
            for action in actions:
                self.assertTrue(action(fresh)["ok"])
            for work in (restart, reset):
                work.assert_called_once()
                self.assertEqual(work.call_args.args[0], config.get_miners())

    def test_restart_and_reset_require_the_confirmed_miner(self):
        ip, peer = "192.0.2.1", "192.0.2.2"
        with (
            temp_config([_gamma(ip), _gamma(peer, "Bravo")]),
            mock.patch(
                "dashboard.restart_bitaxe", return_value="Restarting"
            ) as restart,
            mock.patch("dashboard.reset_miners_to_baseline", return_value=0) as reset,
        ):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            original, other = [r["row_id"] for r in api.get_snapshot()["miners"]]
            saved = config.load_config()
            with mock.patch.object(app, "_note_fresh_start") as mark:
                for action in (api.restart_miner, api.reset_miner_baseline):
                    with self.subTest(action=action.__name__, case="missing ID"):
                        self.assertFalse(action(ip)["ok"])
                config.remove_miner(ip)
                for action in (api.restart_miner, api.reset_miner_baseline):
                    with self.subTest(action=action.__name__, case="removed"):
                        self.assertFalse(action(ip, original)["ok"])
                config.save_config(saved)
                app.load_rows()
                fresh = api.get_snapshot()["miners"][0]["row_id"]
                for action in (api.restart_miner, api.reset_miner_baseline):
                    with self.subTest(action=action.__name__, case="replaced"):
                        for value in (original, other, True, ""):
                            reply = action(ip, value)
                            self.assertFalse(reply["ok"])
                            self.assertIn("changed", reply["notice"]["message"])
                        with mock.patch(
                            "dashboard.get_miners", side_effect=PermissionError
                        ):
                            reply = action(ip, fresh)
                            self.assertFalse(reply["ok"])
                            self.assertIn("saved miner list", reply["message"])
                restart.assert_not_called()
                reset.assert_not_called()
                mark.assert_not_called()
            config.update_miner(peer, {"nickname": "Peer"})
            self.assertTrue(api.restart_miner(ip, fresh)["ok"])
            restart.assert_called_once_with(ip)
            self.assertTrue(api.reset_miner_baseline(ip, fresh)["ok"])
            reset.assert_called_once()
            self.assertEqual(reset.call_args.args[0], [saved["miners"][0]])

    def test_restart_and_reset_reject_an_ambiguous_saved_address(self):
        ip = "192.0.2.1"
        with (
            temp_config([_gamma(ip)]),
            mock.patch("dashboard.restart_bitaxe") as restart,
            mock.patch("dashboard.reset_miners_to_baseline") as reset,
        ):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            displayed = api.get_snapshot()["miners"][0]["row_id"]
            with mock.patch("dashboard.get_miners", return_value=[_gamma(ip)] * 2):
                self.assertFalse(api.restart_miner(ip, displayed)["ok"])
                self.assertFalse(api.reset_miner_baseline(ip, displayed)["ok"])
            restart.assert_not_called()
            reset.assert_not_called()

    def test_row_commands_reject_an_ambiguous_or_damaged_list(self):
        ip = "192.0.2.1"
        for peer in (_gamma(ip, "Duplicate"), None, {}):
            with (
                self.subTest(peer=peer),
                temp_config([_gamma(ip)]),
                mock.patch("dashboard.restart_bitaxe") as restart,
                mock.patch("dashboard.reset_miners_to_baseline") as reset,
            ):
                app = TunerDashboard()
                app.load_rows()
                api = DashboardApi(app)
                row_id = api.get_snapshot()["miners"][0]["row_id"]
                stop = app._miner_stops[ip] = threading.Event()
                original = config.load_config()
                damaged = dict(original, miners=[_gamma(ip), peer])
                config.save_config(damaged)
                for action, args in (
                    (api.restart_miner, (ip, row_id)),
                    (api.reset_miner_baseline, (ip, row_id)),
                    (api.edit_miner, (ip, "Edited", ip, "", row_id)),
                    (api.remove_miner_address, (ip, row_id)),
                ):
                    with self.subTest(action=action.__name__):
                        self.assertFalse(action(*args)["ok"])
                        self.assertEqual(config.load_config(), damaged)
                        self.assertFalse(stop.is_set())
                restart.assert_not_called()
                reset.assert_not_called()
                config.save_config(original)
                self.assertTrue(api.edit_miner(ip, "Edited", ip, "", row_id)["ok"])

    def test_delete_after_removal_does_not_need_console_output(self):
        ip = "192.0.2.1"
        with temp_config([_gamma(ip)]):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            displayed = api.get_snapshot()["miners"][0]["row_id"]
            stop = app._miner_stops[ip] = threading.Event()
            config.remove_miner(ip)
            with mock.patch("builtins.print", side_effect=BrokenPipeError):
                reply = api.remove_miner_address(ip, displayed)
            self.assertFalse(reply["ok"])
            self.assertIn("not found", reply["message"])
            self.assertFalse(stop.is_set())

    def test_delete_needs_the_confirmed_row_and_a_successful_save(self):
        ip, peer = "192.0.2.1", "192.0.2.2"
        with temp_config([_gamma(ip), _gamma(peer, "Bravo")]):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            original, other = [r["row_id"] for r in api.get_snapshot()["miners"]]
            saved = config.load_config()
            config.remove_miner(ip)
            config.save_config(saved)
            app.load_rows()
            fresh = api.get_snapshot()["miners"][0]["row_id"]
            stop = app._miner_stops[ip] = threading.Event()
            self.assertFalse(api.remove_miner_address(ip)["ok"])
            for row_id in (original, other, True, ""):
                reply = api.remove_miner_address(ip, row_id)
                self.assertFalse(reply["ok"])
                self.assertIn("changed", reply["message"])
            with mock.patch("config.save_config", return_value=False):
                reply = api.remove_miner_address(ip, fresh)
                self.assertFalse(reply["ok"])
                self.assertIn("config.json", reply["message"])
            with mock.patch("config.os.replace", side_effect=PermissionError):
                reply = api.remove_miner_address(ip, fresh)
                self.assertFalse(reply["ok"])
                self.assertIn("config.json", reply["message"])
            self.assertFalse(stop.is_set())
            self.assertEqual(config.load_config(), saved)
            self.assertEqual(
                [r["ip"] for r in api.get_snapshot()["miners"]], [ip, peer]
            )
            config.update_miner(peer, {"nickname": "Peer"})
            with mock.patch("builtins.print", side_effect=BrokenPipeError):
                self.assertTrue(api.remove_miner_address(ip, fresh)["ok"])
            self.assertTrue(stop.is_set())
            self.assertEqual([r["ip"] for r in api.get_snapshot()["miners"]], [peer])
            self.assertEqual([m["nickname"] for m in config.get_miners()], ["Peer"])

    def test_board_replacement_discards_the_old_miner_state(self):
        ip = "192.0.2.1"
        with temp_config([_gamma(ip)]):
            app = TunerDashboard()
            app.load_rows()
            original = app.get_snapshot()["miners"][0]
            app._alerts[ip] = "offline"
            app._misses[ip] = 2
            config.update_miner(ip, {"board": "403"})
            app.load_rows()
            self.assertNotIn(ip, app._alerts)
            self.assertNotIn(ip, app._misses)
            replaced = app.get_snapshot()["miners"][0]
            self.assertEqual(replaced["board_version"], "403")
            self.assertNotEqual(replaced["row_id"], original["row_id"])


class MinerEditTests(unittest.TestCase):
    def test_edit_metadata_must_match_the_form_before_an_address_probe(self):
        ip = "192.0.2.1"
        with temp_config([_gamma(ip, name="")]):
            app = TunerDashboard()
            app.load_rows()
            api = DashboardApi(app)
            row = api.get_snapshot()["miners"][0]
            args = (ip, "New name", ip, "", row["row_id"])
            original = [row["name"], row["repasted_on"]]
            self.assertEqual(original, [f"Miner-{ip}", ""])
            self.assertTrue(api.edit_miner(*args, original)["ok"])
            saved = config.load_config()
            with (
                mock.patch("dashboard.get_system_info") as probe,
                mock.patch.object(app, "_start_miners_if_running") as start,
            ):
                reply = api.edit_miner(
                    ip, original[0], "192.0.2.9", "2025-01-02", row["row_id"], original
                )
                self.assertFalse(reply["ok"])
                self.assertIn("Reopen Edit Miner", reply["message"])
                self.assertEqual(config.load_config(), saved)
                probe.assert_not_called()
                start.assert_not_called()
            # Existing callers can still omit the optional original metadata.
            self.assertTrue(api.edit_miner(*args)["ok"])

    def test_remove_needs_a_saved_miner(self):
        with temp_config([_gamma()]):
            app = TunerDashboard()
            self.assertEqual(
                app.remove_miner_address("")["notice"]["title"], "No Selection"
            )
            self.assertIn("not found", app.remove_miner_address("10.0.0.9")["message"])

    def test_edit_refuses_what_it_cannot_save(self):
        with temp_config([_gamma("10.0.0.8"), _gamma("10.0.0.9", "Beta")]):
            app = TunerDashboard()
            self.assertIn("required", app.edit_miner("10.0.0.8", "A", "")["message"])
            self.assertIn(
                "not found", app.edit_miner("10.0.0.7", "A", "10.0.0.7")["message"]
            )
            self.assertIn(
                "already exists", app.edit_miner("10.0.0.8", "A", "10.0.0.9")["message"]
            )
            with mock.patch("dashboard.get_system_info", return_value="No reply"):
                self.assertEqual(
                    app.edit_miner("10.0.0.8", "A", "10.0.0.5")["message"], "No reply"
                )
            with mock.patch("dashboard.modify_config", return_value=False):
                result = app.edit_miner("10.0.0.8", "A", "10.0.0.8")
            self.assertEqual(result["notice"]["title"], "Config file damaged")

    def test_address_edit_rechecks_the_saved_list_after_the_probe(self):
        old, peer, target = "192.0.2.1", "192.0.2.2", "192.0.2.3"
        for action, message in (
            ("discover", "already exists"),
            ("remove", "not found"),
            ("rename", "changed"),
        ):
            with self.subTest(action=action), temp_config([_gamma(old), _gamma(peer)]):
                app = TunerDashboard()
                stop = app._miner_stops[old] = threading.Event()
                saved = []

                def probe(ip, action=action, saved=saved):
                    if action == "discover":
                        config.add_miner("BM1370 601", ip, "New")
                    elif action == "remove":
                        config.remove_miner(old)
                    else:
                        config.update_miner(old, {"nickname": "Renamed"})
                    saved.extend(config.get_miners())
                    return GAMMA_INFO

                with (
                    mock.patch("dashboard.get_system_info", side_effect=probe),
                    mock.patch.object(app, "_start_miners_if_running") as start,
                ):
                    result = app.edit_miner(old, "Late", target)
                self.assertFalse(result["ok"])
                self.assertIn(message, result["message"])
                self.assertEqual(config.get_miners(), saved)
                self.assertFalse(stop.is_set())
                start.assert_not_called()

    def test_an_identical_replacement_invalidates_an_in_flight_address_probe(self):
        old, away, target = "192.0.2.1", "192.0.2.2", "192.0.2.3"
        for replacement in ("move back", "re-add"):
            with self.subTest(replacement=replacement), temp_config([_gamma(old)]):
                app = TunerDashboard()
                original = config.get_miners()[0]
                new_stop = threading.Event()

                def probe(
                    ip,
                    replacement=replacement,
                    app=app,
                    original=original,
                    new_stop=new_stop,
                ):
                    if replacement == "move back":
                        with mock.patch(
                            "dashboard.get_system_info", return_value=GAMMA_INFO
                        ):
                            self.assertTrue(
                                app.edit_miner(old, original["nickname"], away)["ok"]
                            )
                            self.assertTrue(
                                app.edit_miner(away, original["nickname"], old)["ok"]
                            )
                    else:
                        config.remove_miner(old)
                        config.modify_config(
                            lambda saved: saved["miners"].append(original)
                        )
                    self.assertEqual(config.get_miners(), [original])
                    app._miner_stops[old] = new_stop
                    return GAMMA_INFO

                with (
                    mock.patch("dashboard.get_system_info", side_effect=probe),
                    mock.patch.object(app, "_start_miners_if_running") as start,
                ):
                    result = app.edit_miner(old, "Late", target)
                self.assertFalse(result["ok"])
                self.assertIn("changed", result["message"])
                self.assertEqual(config.get_miners(), [original])
                self.assertFalse(new_stop.is_set())
                self.assertNotIn(mock.call([target]), start.call_args_list)

    def test_only_the_first_edit_to_claim_an_address_starts_its_worker(self):
        first, second, target = "192.0.2.1", "192.0.2.2", "192.0.2.3"
        with temp_config([_gamma(first), _gamma(second)]):
            app = TunerDashboard()
            app._miner_stops = {ip: threading.Event() for ip in (first, second)}

            def probe(ip):
                with mock.patch("dashboard.get_system_info", return_value=GAMMA_INFO):
                    self.assertTrue(app.edit_miner(second, "Winner", ip)["ok"])
                return GAMMA_INFO

            with (
                mock.patch("dashboard.get_system_info", side_effect=probe),
                mock.patch.object(app, "_start_miners_if_running") as start,
            ):
                result = app.edit_miner(first, "Late", target)
            self.assertFalse(result["ok"])
            self.assertIn("already exists", result["message"])
            self.assertEqual([m["ip"] for m in config.get_miners()], [first, target])
            self.assertEqual(config.get_miner_defaults(target)["nickname"], "Winner")
            self.assertFalse(app._miner_stops[first].is_set())
            self.assertTrue(app._miner_stops[second].is_set())
            start.assert_called_once_with([target])

    def test_an_unrelated_address_change_does_not_invalidate_the_probe(self):
        old, peer, target, moved = (f"192.0.2.{i}" for i in range(1, 5))
        with temp_config([_gamma(old), _gamma(peer)]):
            app = TunerDashboard()

            def probe(ip):
                with mock.patch("dashboard.get_system_info", return_value=GAMMA_INFO):
                    self.assertTrue(app.edit_miner(peer, "Peer", moved)["ok"])
                return GAMMA_INFO

            with mock.patch("dashboard.get_system_info", side_effect=probe):
                self.assertTrue(app.edit_miner(old, "Moved", target)["ok"])
            self.assertEqual(
                [miner["ip"] for miner in config.get_miners()], [target, moved]
            )

    def test_reusing_an_address_waits_for_the_previous_worker_to_be_signaled(self):
        old, peer, target = "192.0.2.1", "192.0.2.2", "192.0.2.3"
        with temp_config([_gamma(old), _gamma(peer)]):
            app = TunerDashboard()
            app.running = True
            app.threads = [_Thread(old), _Thread(peer)]
            app._miner_stops = {ip: threading.Event() for ip in (old, peer)}
            old_stop = app._miner_stops[old]
            first_saved = threading.Event()
            first_signaled = threading.Event()
            second_probed = threading.Event()
            allow_signal = threading.Event()
            allow_start = threading.Event()
            signal = app._signal_miner_stop
            start = app._start_miners_if_running
            results = []

            def probe(ip):
                if ip == old:
                    second_probed.set()
                return GAMMA_INFO

            def pause_stop(ip):
                if ip == old:
                    first_saved.set()
                    allow_signal.wait()
                signal(ip)

            def pause_start(ips):
                if ips == [target]:
                    first_signaled.set()
                    allow_start.wait()
                start(ips)

            def worker(miner, *args, **kwargs):
                return threading.Event(), _Thread(miner["ip"])

            def move(ip, destination):
                results.append(app.edit_miner(ip, "Moved", destination))

            with (
                mock.patch("dashboard.get_system_info", side_effect=probe),
                mock.patch.object(app, "_signal_miner_stop", side_effect=pause_stop),
                mock.patch.object(
                    app, "_start_miners_if_running", side_effect=pause_start
                ),
                mock.patch.object(app, "_miner_thread", side_effect=worker),
            ):
                first = threading.Thread(target=move, args=(old, target))
                second = threading.Thread(target=move, args=(peer, old))
                first.start()
                try:
                    self.assertTrue(first_saved.wait(2))
                    # A settings reader must either wait or still see the old row.
                    if config._config_lock.acquire(blocking=False):
                        try:
                            self.assertTrue(
                                config.get_miner_defaults(old) or old_stop.is_set()
                            )
                        finally:
                            config._config_lock.release()
                    allow_signal.set()
                    self.assertTrue(first_signaled.wait(2))
                    self.assertTrue(old_stop.is_set())
                    second.start()
                    self.assertTrue(second_probed.wait(2))
                finally:
                    allow_signal.set()
                    allow_start.set()
                    first.join(timeout=2)
                    if second.ident is not None:
                        second.join(timeout=2)
            self.assertEqual([r["ok"] for r in results], [True, True])
            self.assertTrue(old_stop.is_set())
            self.assertFalse(app._miner_stops[old].is_set())
            self.assertFalse(app._miner_stops[target].is_set())
            self.assertTrue(app._miner_stops[peer].is_set())

    def test_a_refused_address_save_keeps_the_old_worker(self):
        old = "192.0.2.1"
        with temp_config([_gamma(old)]):
            app = TunerDashboard()
            stop = app._miner_stops[old] = threading.Event()
            before = config.load_config()
            with (
                mock.patch("dashboard.get_system_info", return_value=GAMMA_INFO),
                mock.patch("config.save_config", return_value=False),
                mock.patch.object(app, "_start_miners_if_running") as start,
            ):
                result = app.edit_miner(old, "New", "192.0.2.2")
            self.assertFalse(result["ok"])
            self.assertEqual(result["notice"]["title"], "Config file damaged")
            self.assertEqual(config.load_config(), before)
            self.assertFalse(stop.is_set())
            start.assert_not_called()

    def test_edit_reports_file_errors_without_stopping_or_moving_the_miner(self):
        old = "192.0.2.1"
        for operation in ("dashboard.get_miners", "config.os.replace"):
            with self.subTest(operation=operation), temp_config([_gamma(old)]):
                app = TunerDashboard()
                app.load_rows()
                row_id = app.get_snapshot()["miners"][0]["row_id"]
                stop = app._miner_stops[old] = threading.Event()
                before = config.load_config()
                with (
                    mock.patch("dashboard.get_system_info", return_value=GAMMA_INFO),
                    mock.patch(operation, side_effect=PermissionError("file in use")),
                    mock.patch.object(app, "_start_miners_if_running") as start,
                ):
                    result = DashboardApi(app).edit_miner(
                        old, "New", "192.0.2.2", None, row_id
                    )
                self.assertFalse(result["ok"])
                self.assertIn("config.json", result["message"])
                self.assertEqual(config.load_config(), before)
                self.assertFalse(stop.is_set())
                start.assert_not_called()

    def test_a_miner_without_a_name_keeps_its_address_in_the_log(self):
        with temp_config([_gamma(nickname="")]):
            self.assertEqual(TunerDashboard()._miner_names(), {})

    def test_a_placeholder_name_takes_the_hostname(self):
        with temp_config([_gamma(nickname="Miner-10.0.0.8")]):
            app = TunerDashboard()
            row = {"name": "Miner-10.0.0.8"}
            app._maybe_adopt_hostname("10.0.0.8", GAMMA_INFO, row)
            self.assertEqual(row["name"], "goose")
            self.assertEqual(config.get_miner_defaults("10.0.0.8")["nickname"], "goose")


class RestartTests(unittest.TestCase):
    def test_restart_needs_a_selection_and_reports_success(self):
        app = TunerDashboard()
        self.assertEqual(app.restart_miner("")["notice"]["title"], "No Selection")
        with (
            temp_config([_gamma()]),
            mock.patch(
                "dashboard.restart_bitaxe", return_value="10.0.0.8 -> Restarting"
            ),
        ):
            result = app.restart_miner("10.0.0.8")
        self.assertTrue(result["ok"])
        self.assertEqual(result["notice"]["title"], "Restart Triggered")


class SettingsTests(unittest.TestCase):
    def test_global_settings_refuse_odd_input(self):
        with temp_config():
            app = TunerDashboard()
            self.assertFalse(app.save_global_settings(None)["ok"])
            settings = app.get_global_settings()["settings"]
            del settings["voltage_step"]
            self.assertFalse(app.save_global_settings(settings)["ok"])

    def test_a_page_without_mode_or_switches_keeps_them(self):
        with temp_config():
            app = TunerDashboard()
            settings = app.get_global_settings()["settings"]
            settings["default_mode"] = "unknown"
            for key in config.INTERNET_SWITCHES:
                settings.pop(key)
            config.modify_config(lambda saved: saved.update(pool_check_enabled=True))
            self.assertTrue(app.save_global_settings(settings)["ok"])
            saved = config.load_config()
            self.assertEqual(
                saved["default_mode"], config.get_default_config()["default_mode"]
            )
            self.assertTrue(saved["pool_check_enabled"])

    def test_autotuner_settings_refuse_odd_rows(self):
        app = TunerDashboard()
        with temp_config():
            self.assertEqual(
                app.get_autotuner_settings()["notice"]["title"], "No Miners Found"
            )
        self.assertFalse(app.save_autotuner_settings(None)["ok"])
        self.assertFalse(app.save_autotuner_settings(["row"])["ok"])

    def test_a_row_for_an_unknown_miner_or_the_same_mode_is_skipped(self):
        miner = _gamma()
        fields = {field: str(miner[field]) for field in ALL_AUTOTUNE_FIELDS}
        with temp_config([miner]):
            app = TunerDashboard()
            rows = [
                {
                    "ip": "10.0.0.8",
                    "enabled": True,
                    "fields": fields,
                    "mode": miner["mode"],
                },
                {"ip": "10.0.0.9", "enabled": True, "fields": fields},
            ]
            self.assertTrue(app.save_autotuner_settings(rows)["ok"])
            self.assertEqual(
                [m["ip"] for m in config.load_config()["miners"]], ["10.0.0.8"]
            )
            with mock.patch("dashboard.modify_config", return_value=False):
                result = app.save_autotuner_settings(rows)
            self.assertEqual(result["notice"]["title"], "Config file damaged")


class BackgroundTests(unittest.TestCase):
    def test_a_removed_miner_loses_its_alert(self):
        with temp_config([_gamma()]):
            app = TunerDashboard()
            app._alerts = {"10.0.0.8": "offline", "10.0.0.9": "offline"}
            app.load_rows()
        self.assertNotIn("10.0.0.9", app._alerts)
        self.assertEqual(app._alerts["10.0.0.8"], "offline")

    def test_an_unknown_log_level_is_info(self):
        app = TunerDashboard()
        app.log_message("hello", "loud")
        self.assertEqual(app._log[-1]["level"], "info")

    def test_a_notification_failure_is_quiet(self):
        with mock.patch("dashboard.notify", side_effect=RuntimeError):
            TunerDashboard()._deliver_alerts(["Alpha is offline."])

    def test_monitor_never_clears_a_trip_without_this_miners_active_session(self):
        ip = "10.0.0.8"
        app = TunerDashboard()
        app._rows = [blank_miner_row("Alpha", ip)]
        reply = {
            "ASICModel": "BM1370",
            "boardVersion": "601",
            "version": "v2.15.3",
            "temp": 44,
            "vrTemp": 40,
            "power": 12,
            "overheat_mode": 1,
        }
        stored = _gamma()
        with (
            mock.patch("dashboard.get_miner_defaults", return_value=stored),
            mock.patch("dashboard.patch_system", return_value=(True, "")) as patch,
        ):

            def check(**changes):
                app._clear_cooled_overheat([(ip, dict(reply, **changes))])

            check()
            app.running = True
            check()
            event = app._miner_stops[ip] = threading.Event()
            check()
            worker = _Thread(ip)
            app.threads = [worker]
            check(power_fault="UV")
            check(miningPaused=True)
            check(boardVersion="402")
            check(version="v2.0.0")
            stored["enabled"] = False
            check()
            stored["enabled"] = True
            patch.assert_not_called()
            check()
            patch.assert_called_once_with(ip, {"overheat_mode": 0})
            patch.reset_mock()
            event.set()
            check()
            patch.assert_not_called()

    def test_overheat_recovery_stops_as_soon_as_close_is_requested(self):
        ip = "192.0.2.1"
        reply = dict(
            GAMMA_INFO,
            version="v2.15.3",
            temp=44,
            vrTemp=40,
            power=12,
            overheat_mode=1,
        )
        with (
            temp_config([_gamma(ip)]),
            mock.patch("dashboard.local_ipv4", return_value=None),
            mock.patch("dashboard.patch_system", return_value=(True, "")) as patch,
        ):
            app = TunerDashboard()
            app.load_rows()
            app.running = True
            stop = app._miner_stops[ip] = threading.Event()
            app.threads = [_Thread(ip)]
            results = [(ip, reply)]
            app._clear_cooled_overheat(results)
            patch.assert_called_once_with(ip, {"overheat_mode": 0})
            patch.reset_mock()

            close = threading.Thread(target=app._on_closing)
            try:
                # Let the poll take the recovery guard while Close is still
                # waiting for the same lock to stop the worker.
                with app._lock:
                    close.start()
                    self.assertTrue(app._close_requested.wait(2))
                    self.assertFalse(app._closed.is_set())
                    self.assertFalse(stop.is_set())
                    app._clear_cooled_overheat(results)
                    patch.assert_not_called()
            finally:
                close.join(2)
            self.assertFalse(close.is_alive())
            self.assertTrue(app._closed.is_set())
            self.assertTrue(stop.is_set())

    def test_a_miner_removed_while_its_flag_is_checked_is_left_alone(self):
        app = TunerDashboard()
        app._rows = [blank_miner_row("Alpha", "10.0.0.8")]
        app.running = True
        app._miner_stops["10.0.0.8"] = threading.Event()
        app.threads = [_Thread("10.0.0.8")]
        reply = {
            "ASICModel": "BM1370",
            "boardVersion": "601",
            "version": "v2.15.3",
            "overheat_mode": 1,
            "temp": 40,
            "vrTemp": 40,
            "power": 12,
        }

        def defaults(ip):
            app._rows = []
            return _gamma()

        with (
            mock.patch("dashboard.get_miner_defaults", side_effect=defaults),
            mock.patch("dashboard.overheat_ready_to_clear", return_value=True),
            mock.patch("dashboard.patch_system") as patch,
        ):
            app._clear_cooled_overheat([("10.0.0.8", reply)])
        patch.assert_not_called()

    def test_threads_for_miners_enabled_mid_session(self):
        live = _gamma("10.0.0.7", "Live", enabled=True)
        off = _gamma("10.0.0.8", "Off", enabled=False)
        incomplete = _gamma("10.0.0.9", "Bare", enabled=True, max_freq="")
        with temp_config([live, off, incomplete]):
            app = TunerDashboard()
            app.running = True
            app.threads = [_Thread("10.0.0.7")]
            with mock.patch.object(app, "_miner_thread") as make:
                app._start_miners_if_running(["10.0.0.7", "10.0.0.8", "10.0.0.9"])
            make.assert_not_called()

    def test_a_stop_while_threads_start_is_honoured(self):
        with temp_config([_gamma(enabled=True)]):
            app = TunerDashboard()
            app.running = True
            app.stop_event = threading.Event()
            app.stop_event.set()
            with mock.patch.object(
                app,
                "_miner_thread",
                return_value=(threading.Event(), _Thread("10.0.0.8")),
            ):
                app._start_miners_if_running(["10.0.0.8"])
            self.assertEqual(app.threads, [])

            app.stop_event = threading.Event()
            event = threading.Event()
            thread = _Thread("10.0.0.8")
            thread.start = app.stop_event.set
            with mock.patch.object(app, "_miner_thread", return_value=(event, thread)):
                app._start_miners_if_running(["10.0.0.8"])
            self.assertTrue(event.is_set())

    def test_stop_signals_without_a_shared_event(self):
        app = TunerDashboard()
        event = threading.Event()
        app._miner_stops = {"10.0.0.8": event}
        app._signal_all_stops()
        self.assertTrue(event.is_set())

    def test_a_newer_tuner_keeps_its_status(self):
        app = TunerDashboard()
        app.threads = [_Thread("10.0.0.8")]
        with mock.patch("dashboard._publish_status") as publish:
            app._publish_stopped_phases(
                [_Thread("10.0.0.8", False), _Thread("", False)]
            )
        publish.assert_not_called()


class PageApiTests(unittest.TestCase):
    def test_every_page_call_reaches_the_dashboard(self):
        inner = mock.Mock()
        api = DashboardApi(inner)
        calls = {
            "start_autotuner": (True,),
            "stop_autotuner": (),
            "reset_baseline": (["row-a"],),
            "restart_all_miners": (["row-a"],),
            "get_setup_state": (),
            "complete_setup": ({"a": 1},),
            "start_scan": ("10.0.0.1", "10.0.0.2"),
            "cancel_scan": (),
            "remove_miner_address": ("10.0.0.8", "row-a"),
            "edit_miner": (
                "192.0.2.8",
                "A",
                "192.0.2.8",
                "2026-10-01",
                "row-a",
                ["B", ""],
            ),
            "restart_miner": ("10.0.0.8", "row-a"),
            "reset_miner_baseline": ("10.0.0.8", "row-a"),
            "get_global_settings": (),
            "save_global_settings": ({"x": 1},),
            "get_autotuner_settings": (),
            "save_autotuner_settings": ([], "draft-id"),
            "set_fullscreen": (True,),
        }
        for name, args in calls.items():
            with self.subTest(name):
                getattr(api, name)(*args)
                getattr(inner, name).assert_called_once_with(*args)


if __name__ == "__main__":
    unittest.main()
