# Tuning decisions

This tuner started on six repasted, custom-cooled Bitaxe Gamma 601 boards sharing a 5 V supply (Mean Well RSP-320-5). The tables explain which choices apply to that setup, which depend on the board or mode, and which you can change. They describe presets, not a guarantee that a particular board or power connection can sustain them.

The hardware reference is ESP-Miner (AxeOS) **v2.15.3**, the version recorded in `boards.AXEOS_SOURCE`. The app's current hard limits are in `boards.py`; `config.board_limits` applies the mode and setup choices to new miners.

## How to read the "For others" column

- **Keep**: fine for everyone as it is.
- **Board**: comes from the board table below.
- **Mode**: comes from the tuning mode (Max hashrate, Balanced, or Efficiency).
- **Option**: a user setting or a first-run question.
- **Rework**: how an original fleet-specific choice was adapted. **Done** means implemented, not hardware-tested.

## Mode and board defaults

These are the starting values for new miners. Saved limits take precedence within the board's hard range.

1. **Balanced and Efficiency caps**: 65 °C ASIC, 85 °C regulator, and the core-current cap at the regulator's warning level (25 A on a Gamma) (rows 14, 15, 24).
2. **Voltage ceilings by mode**:
   - Max: the board's hard cap (1500 mV on the verified Gamma 601, the highest AxeOS preset on experimental boards).
   - Balanced: the top AxeOS preset (1250 mV on a Gamma).
   - Efficiency: the stock voltage.
   - (row 10)
3. **Experimental boards** (every board except the 601):
   - Voltage stops at the top AxeOS preset and frequency at 1.5 × the top frequency preset.
   - The first Start asks for a confirmation, once per miner.
   - A board is promoted once an owner reports a clean run.
   - (rows 8, 10)
4. **Input floor**: 0.98 × the nominal input, so 4.9 V on 5 V boards and 11.76 V on 12 V boards (row 23).

Fresh settings default to Balanced. Setup picks the mode for new miners. On experimental boards, the frequency ceiling can exceed the highest AxeOS preset in **all three modes**. The voltage ceiling cannot. Frequency ceilings are rounded to the nearest 5 MHz.

## Implementation milestones

| Milestone | What it does |
| --- | --- |
| M0 | This record. |
| M1 | `boards.py`: every board in AxeOS v2.15.3, with limits from its ASIC presets. The verified 601 has separate limits (see rows 10–24). |
| M2 | Every board tunes. A board with no regulator sensor is judged on the ASIC alone. Input current is never read as core current. The tuner reads the hotter of `temp` and `temp2`, counts voltage domains in core-current math, and scales the input floor and fast-start headroom to the board. Unverified boards ask for a confirmation once. |
| M3 | Modes (`modes.py`): Max hashrate, Balanced, and Efficiency, each with a preset per board, a fan policy (manual 100% or AxeOS auto fan), and fast-start headroom. Efficiency judges steps on energy per good hash. |
| M4 | Windows, macOS, and Linux. `desktop.py` holds notifications and window placement, plus the `run.sh` / `.command` / `install-shortcut.sh` launchers, CI on all three, and a per-user data folder for packaged builds. |
| M5 | The first-run setup (cooling, goal, supply watts, and privacy). Pools come from what the miners report. "Repasted" is now "Hardware changed". |
| M6 | The firmware range (v2.11.0 and up, warning past v2.15.x), the README, the agent rules (`AGENTS.md`), and a board-report issue template. |
| M7 | `packaging/groundhog-tuner.spec` and a release workflow that builds all three systems and opens a draft release. |

`config._record_boards` migrates old files in stages. Pre-v1 miners without a board get `601`. Pre-v2 miners without a valid mode get Max hashrate on a 601 and Balanced otherwise. Pre-v2 files default to setup complete, Max hashrate for new miners. Pre-v3 files default to the three internet checks on. Version 4 retires the location and weather settings. Existing switch choices and saved limits are preserved. A fresh install instead starts with setup pending and all three checks off.

## Efficiency mode design

Power is about P0 + k·f·V², so energy per hash is about P0/f + k·V². On a Gamma at 600 MHz / 1150 mV, 10 mV more costs about 1.3% more J/TH, and 5 MHz less costs about 0.2%. So Efficiency:

- presets the voltage ceiling to stock and answers chip errors with a lower clock while there is one
- keeps each step only when energy per good hash held (`efficiency_step_paid`)
- trims voltage at a heat wall instead of only waiting
- tries a trim that lost once more two clock steps lower, because a lower voltage also lowers the clock the chip can run

`tools/simulate.py` runs the real session against a simulated Gamma 601 (power 5 + 0.022·f·V² W, thermal lag, a chip that runs 560 MHz at 1150 mV). Averages over the last of 8 hours at 24 °C ambient:

| Cooling | Mode | Clocks | Good GH/s | J/TH | Peak ASIC |
| --- | --- | --- | --- | --- | --- |
| Stock | Max hashrate | 590 MHz / 1170 mV | 1177 | 19.3 | 67.3 °C |
| Stock | Balanced | 515 MHz / 1140 mV | 1047 | 18.8 | 64 °C |
| Stock | Efficiency | 395 MHz / 1000 mV | 797 | 17.2 | 61 °C |
| Custom | Max hashrate | 995 MHz / 1320 mV | 2027 | 21.3 | 63 °C |
| Custom | Balanced | 585 MHz / 1160 mV | 1177 | 19.0 | 58 °C |
| Custom | Efficiency | 430 MHz / 1000 mV | 865 | 16.7 | 46 °C |

The model is not a measurement. It shows that each mode does what its name says, and `test_simulation.py` keeps it that way.

## Boards AxeOS supports

From `main/device_config.h`, `main/power/TPS546.c`, and `main/power/power.c`.

| Family | Board versions | ASIC × count | Input | Regulator / power sensor | Board share of power | Regulator current warning / shutdown |
| --- | --- | --- | --- | --- | --- | --- |
| Max | 2.2, 102 | BM1397 × 1 | 5 V | DS4432U / INA260 | measured at the input | none reported |
| Ultra | 0.11, 201–205 | BM1366 × 1 | 5 V | DS4432U / INA260 | measured at the input | none reported |
| Ultra | 207 | BM1366 × 1 | 5 V | TPS546 | 5 W | 25 A / 30 A |
| Hex | 302, 303 | BM1366 × 6, 3 voltage domains | 12 V | TPS546 | 12 W | 25 A / 30 A |
| Supra | 400, 401 | BM1368 × 1 | 5 V | DS4432U / INA260 | measured at the input | none reported |
| Supra | 402, 403 | BM1368 × 1 | 5 V | TPS546 | 5 W | 25 A / 30 A |
| Gamma | 600–603 | BM1370 × 1 | 5 V | TPS546 | 5 W | 25 A / 30 A |
| GammaDuo | 650 | BM1370 (XP clocks) × 2 | 5 V | TPS546 | 5 W | 25 A / 30 A |
| SupraHex | 701, 702 | BM1368 × 6, 3 voltage domains | 12 V | TPS546 | 25 W | 25 A / 30 A |
| GammaTurbo | 801 | BM1370 × 2 | 12 V | TPS546 (dual phase) | 10 W | 50 A / 55 A |
| NajaDuo | 1201 | BM1373 × 2, 2 voltage domains | 12 V | TPS546 (dual phase) | 0 W | 50 A / 55 A |
| GammaHex | 1300 | BM1370 × 6, 2 voltage domains | 12 V | TPS546 (four phase) | 25 W | 150 A / 160 A |

| ASIC | Stock clocks | Frequency presets (MHz) | Voltage presets (mV) | Small cores | Self-test pass |
| --- | --- | --- | --- | --- | --- |
| BM1397 | 425 MHz / 1400 mV | 400–600 | 1100–1500 | 672 | 85% |
| BM1366 | 485 MHz / 1200 mV | 400–575 | 1100–1300 | 894 | 85% |
| BM1368 | 490 MHz / 1166 mV | 400–575 | 1100–1300 | 1276 | 80% |
| BM1370 | 525 MHz / 1150 mV | 400–690 | 1000–1250 | 2040 | 85% |
| BM1370 on GammaDuo | 400 MHz / 1150 mV | 350–410 | 1000–1250 | 2040 | 85% |
| BM1370 on GammaHex | 690 MHz / 1200 mV | 400–690 | 1000–1250 | 2040 | 85% |
| BM1373 (reports "BM1372/BM1373") | 327 MHz / 1000 mV | 327–410 | 1000–1250 | 6725 | 85% |

What these mean for the tuner:

- **DS4432U boards** (Max, Ultra 0.11–205, Supra 400/401):
  - `current` is the 5 V **input** current, not core current, so the core-current cap must be skipped.
  - `power` is input power with no board share added.
  - `vrTemp` reads 0, because there is no regulator sensor.
  - The tuner judges these boards on the ASIC alone and leaves the regulator and core-current limits blank.
- **Multiple voltage domains:** the regulator outputs `coreVoltage × domains`, and `coreVoltageActual` is reported per domain (`main/power/vcore.c`). The tuner's core-current math uses the regulator voltage.
- **Multi-chip boards:** they report a second ASIC temperature as `temp2`. AxeOS trips when either `temp` or `temp2` passes 75 °C, so the tuner reads the hotter one.
- **ASIC count:** `/api/system/info` has no `asicCount` field. The count comes from the board table, keyed by `boardVersion` and checked against `ASICModel`.
- **Fan:** auto-fan PATCH keys are `autofanspeed` and `temptarget` (35–66 °C, default 60). On an overheat trip, AxeOS turns auto fan off and sets the fan to 100% (`main/tasks/power_management_task.c`). A mode that uses auto fan has to turn it back on after a trip.
- **Low input:** AxeOS shows "Danger: Low Voltage" under 0.949 × `nominalVoltage` on every board.

## Scope and platform

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 1 | Supported boards | BM1370 on board 601 | The only board tested with custom cooling | **Board:** `board_for_info` matches board version and ASIC. 601 verified, the rest experimental. |
| 2 | Firmware | Official AxeOS | Trip behavior and fan keys depend on firmware | **Keep:** v2.11.0 or later. A newer major/minor series than v2.15.x triggers a warning, not a refusal. Forks are unsupported; matching identifiers do not prove origin. |
| 3 | Operating system | Windows on ARM, 64-bit (x64) Python under emulation | pywebview's .NET helper does not load in ARM64 Python | **Keep** the relaunch on Windows ARM. Regular x64 Windows, macOS and Linux start directly. |
| 4 | No remote dashboard, Docker, Pi, or headless mode | Bundled files in a desktop window | pywebview 6.2.1 serves the page on loopback only | **Keep** |
| 5 | Where data lives | `config.json` and `history.db` beside the scripts | One portable folder | **Keep** for a source checkout. A packaged app uses the per-user data folder (done) |
| 6 | Dependencies | Latest PyPI release, no upper bound, no pywebview GUI extras | Windows WebView2 is all the window needs | **Rework:** allow the Linux GTK or Qt backend (done) |

## Clock and voltage ranges

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 7 | Lowest frequency | 350 MHz | The lowest BM1370 preset, taken from the GammaDuo list; the Gamma list starts at 400 | **Board:** the ASIC's lowest preset |
| 8 | Highest frequency | 1250 MHz, both hard cap and default | Heat, current or errors may stop the climb earlier | **Board:** 1.5 × the highest frequency preset on experimental boards, rounded to 5 MHz |
| 9 | Lowest voltage | 1000 mV | The lowest BM1370 preset, and the regulator refuses less | **Board:** the ASIC's lowest preset |
| 10 | Highest voltage | 1500 mV, both hard cap and Max default | Custom cooling | **Mode:** Max uses the board's hard cap. Balanced uses the highest preset. Efficiency starts at stock voltage. |
| 11 | Stock and start clocks | 525 MHz / 1150 mV | Gamma factory clocks | **Board:** the ASIC table above |
| 12 | Voltage reductions | Trim at the ceiling, shed voltage during thermal retreats or trip protection, or step it down at the frequency floor | Lower voltage can reduce heat but increase errors | **Mode:** Efficiency also tries trimming at a heat wall. A quality retreat at the frequency floor holds voltage. |
| 13 | Step sizes | 5 MHz and 10 mV | Fine enough for the BM1370 | **Keep** |

## Temperature

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 14 | ASIC cap | 68 °C (lowered from 71 °C on 2026-12-28) | 4 °C under the trip guard and 7 °C under AxeOS's 75 °C cutoff. At 71 °C the 1 °C gap let the trip guard fire | **Mode**: Max 68, Balanced 65, Efficiency 65 (done) |
| 15 | Regulator cap | 95 °C (lowered from 100 °C on 2026-12-28) | 7 °C under the trip guard, 10 °C under AxeOS's 105 °C cutoff and far under the TPS546's 145 °C fault | **Mode**: Max 95, others 85. Skipped on boards with no regulator sensor (done) |
| 16 | Firmware trip and margin | 75 °C ASIC / 105 °C regulator, 3 °C margin (tightened from 4 °C on 2026-12-27), so caps stay at or under 72 / 102 | AxeOS cuts power, then restarts 100 MHz and 100 mV lower, with no floor | **Keep:** the same thresholds on every board in v2.15.3 |
| 17 | Trip guard | Request at least four frequency steps and one voltage step down, subject to floors (default 20 MHz / 10 mV); settle for 30 s | Get ahead of the firmware's own cut | **Keep** |
| 18 | Hysteresis | 2 °C on the ASIC and the regulator (tightened from 3 °C on 2026-12-27) | Stops flapping while staying closer to the thermal cap | **Keep** |
| 19 | Size of a heat retreat | One step per 2 °C over (per tolerance band), plus one voltage step while errors are at most half the budget | A hot afternoon needs a bigger cut | **Keep** |
| 20 | Climbing again after a wall | Once 2 °C cooler, or after 2 hours (tightened from 3 °C / 6 h on 2026-12-27) | The room temperature changes between day and night | **Keep** |
| 21 | One-off raises of saved caps | Step 2 (repaste: 70 °C / 95 °C / 1500 mV) and step 3 (29 A) raised saved caps on load | This fleet's history | **Removed:** new preset limits do not replace saved ones. On upgrade the app tries to retain a `config.backup-vN.json` copy for each saved version. |

## Power and wiring

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 22 | Watt cap | 47 W for 601 Max (lowered from 50 W on 2026-12-27) | Gamma power is an estimate (row 26), not measured supply draw. Individual caps cannot protect a shared supply. | **Option:** a positive watts-per-miner setting overrides the preset. Otherwise use 47 W for 601 Max and the family's AxeOS `maxPower` elsewhere (Gamma 40 W, Hex 90 W, GammaHex 180 W). |
| 23 | Input floor | 4.9 V | 5 V supply with loss in the wiring | **Board:** 0.98 × nominal, so 4.9 V on 5 V boards and 11.76 V on 12 V boards (done) |
| 24 | Core current cap | 29 A cap and 29 A hard limit | The regulator shuts down with no retry at 30 A | **Board:** hard limit = 29/30 of the regulator's shutdown, rounded down to 0.5 A: 29 A on 30 A regulators, 53 A on 55 A, 154.5 A on 160 A. A flat −1 A margin would leave a 160 A regulator 0.6% of room. **Mode**: Max at the hard limit, others at the regulator's warning level. None on DS4432U boards (done) |
| 25 | Droop limit | 40 mV, flagged after 3 reads | The rail lags right after a voltage change | **Keep.** Check it on DS4432U boards |
| 26 | Board share of power | 5 W added to the regulator's output | How AxeOS reports Gamma power | **Board:** the family's offset; 0 where power is measured at the input (done) |
| 27 | ASIC-off detection | Power at or under 5.5 W | A Gamma reads 5 W with the ASIC off | **Board:** on TPS546 boards, the family's offset + 0.5 W. On DS4432U boards power alone cannot tell, because input power includes the ESP32, so the tuner relies on the hashrate and overheat signals there (done) |
| 28 | Supply and wiring notes on the Limits screen | Barrel plug and cable ratings; estimated board power before conversion losses | One 5 V supply feeding six boards | **Board:** text for each family; 12 V boards use other connectors (done for the Gamma family; other families show no wiring notes yet) |

## Quality signals

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 29 | Error budget | 2.5% on the 601 Max preset (2% default elsewhere) | A balance between noisy error spikes and clocks; `good_hashrate_held` still rejects steps that lose good GH/s | **Keep** 2% for Balanced/Efficiency and other boards |
| 30 | Rejected shares | Over 1% of at least 100 judged shares; above-target has to hold for 2 windows | One reject must not move the clocks | **Keep** |
| 31 | Hashrate shortfall | Under 85% of expected | The BM1370 self-test threshold | **Board:** 80% on the BM1368, 85% on the others (done) |
| 32 | Restart on high errors | One restart at the greater of 10% and 5× the error budget (12.5% for 601 Max) | AxeOS can leave the ASIC broken after a trip | **Keep** |
| 33 | Flatline detection | On by default (enabled on 2026-12-27) | Recovers from AxeOS flatlines on pushed overclocks | **Keep** (on by default for new configs) |
| 34 | `errorPercentage` required | A miner without it is skipped | v2.15.1 always reports it on a Gamma | **Keep:** every ASIC driver in v2.15.3 reads its error-count register (0x4C), so every board reports a real `errorPercentage`. Only older firmware is skipped |

## Session behavior

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 35 | Nothing learned is saved | Every session starts fresh | Cooling, paste, and voltage change between runs | **Keep** |
| 36 | Continue from the live clocks | On | A restart does not drop a healthy miner to stock | **Keep** |
| 37 | Fast start | Off by default. When enabled, aims 6 °C, 2 W, 1.5 A, and 0.05 V under the caps; adds 0.3 mV per MHz | The mV-per-MHz figure was measured on these miners at 525–955 MHz | **Board** for mV per MHz. **Mode** for the headroom, which grows with auto fan (done) |
| 37a | Stalled chip section | Under 15% of the best section for 3 polls: restart at stock clocks, come back 15 MHz lower, and stay under that clock for the session | Seen on three 601s after 50–100 MHz jumps: 0% errors, hashrate at 75% or 50%, and voltage only added heat | **Keep** |
| 38 | Multi-step climb | Up to 4 steps (20 MHz) at once | Reaches the ceiling faster while the chip is cool | **Keep** |
| 39 | Fan | Manual 100% for the whole session | The room decides the clocks; maximum cooling | **Mode:** Max 100%. Balanced and Efficiency use AxeOS auto fan, and turn it back on after a trip (done) |
| 40 | Timing | Reads every 5 s, tunes every 180 s, 3 s between miners at start | Fast enough; the stagger avoids writing to every miner at once | **Keep** |
| 41 | Overheat-latch recovery | Write the floor clocks, clear the flag, restart once | AxeOS saves under 1000 mV after a trip from under 1100 mV | **Keep.** Check the floor for each ASIC |
| 42 | Restart when the ASIC is off | Once, after 5 minutes | A failed start would otherwise hold forever | **Keep** |
| 43 | Reset to baseline | Stock clocks; right-click a row and choose Reset to Baseline | A clean start after a change | **Keep**, with stock clocks from the board |

## Dashboard and extras

| # | Decision | This fleet | Why | For others |
| --- | --- | --- | --- | --- |
| 44 | Pool status | Primary and fallback pools reported by miners | Check reachability without a login | **Option:** its own Internet switch, off in a new install (done) |
| 45 | Network difficulty and block odds | mempool.space every 60 s | Solo-mining odds | **Option:** its own Internet switch, off in a new install (done) |
| 46 | Firmware update notice | Stable ESP-Miner tags on GitHub | Stay on official releases | **Option:** its own Internet switch, off in a new install (done) |
| 49 | History sampling | Every 10 minutes, settled after 10 minutes at the same setpoint and uptime | Compare stable readings without losing the full time series | **Keep** |
| 50 | Hardware change date per miner | Drives "Since change" | Compare results after a paste, cooler or supply change | **Keep:** "Since reset" starts at a baseline reset instead. |
| 51 | Notifications | Windows, macOS and Linux | Notify users outside the window | **Keep:** platform-specific delivery in `desktop.py`. |
| 52 | Window | Opens maximized, Windows fullscreen snapping | The window stays open on one screen | **Keep** on Windows. Plain maximize elsewhere (done) |
| 53 | Alerts | Offline after 3 missed reads, weak Wi-Fi at −70 dBm, current shown amber within 1 A of the cap | Matches this network | **Keep** |
| 54 | Network scan | Up to 1024 addresses, 32 at a time, starting from the local /24 | Home network | **Keep** |
| 55 | Units and language | °C, English | The owner's preference | **Keep** for now. °F could be an option later |
| 56 | How changes land | Pull requests into `main` | Check every supported OS before merging | **Keep:** local pre-push checks, CI on Windows, macOS and Linux, and a 100% Python coverage gate on Linux. |
