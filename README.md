# Groundhog Tuner

<p align="center">
  <img src="web/logo.png" alt="Groundhog Tuner" width="360">
</p>

Groundhog Tuner is a desktop app for Bitaxe miners running official AxeOS. It adjusts frequency and voltage for more hashrate, better energy efficiency, or a balance of the two. It runs on Windows, macOS, and Linux.

**No account, analytics, or telemetry.** Settings and history stay on your computer. Internet features are optional and off on a fresh install. See [Privacy](#privacy).

**Before you start:** check each miner's limits against your cooling, power supply, connectors, and wiring. The tuner reacts to readings, not every component has a sensor, and a limit can be exceeded between checks. Read the [safety notes](#disclaimer) before tuning.

It started as one owner's tuner for six repasted, custom-cooled Gamma 601s on an oversized 5 V supply. That upgraded setup is the only hardware it has run on so far. A stock Gamma 601, and every other board, has not been tested yet; [Support the project](#support-the-project) says how to help with that. [docs/decisions.md](docs/decisions.md) lists every choice made for the author's fleet and what other boards get instead, and [docs/roadmap.md](docs/roadmap.md) lists what comes next.

Until October 2026 it was called Groundhog Gamma Tuner. It was renamed when it grew past the Gamma.

![Dashboard with example miners](docs/dashboard.png)

*Both screenshots use [example data](docs/readme-mock.json), not measured performance.*

## Privacy

The app sends no analytics, crash reports, settings, or miner data to the author.

- **Local files:** `config.json` holds settings, miner addresses and tuning limits. `history.db` holds readings and events. Updates can also leave `config.backup-v<N>.json` files. Keep all of them private. To remove the stored data, quit the app and remove those files, including the backups.
- **Your miners:** scans and AxeOS commands use unencrypted HTTP. Use only trusted local addresses and scan ranges.
- **The window:** the dashboard uses bundled files. With pywebview 6.2.1, the window loads them through a temporary HTTP listener on `127.0.0.1` (this computer only), not a dashboard accessible from other devices.

These background checks are off on a fresh install. Choose them at first start or in **Global Settings > Internet**:

| Feature | Service | What it sends | How often |
| --- | --- | --- | --- |
| Network difficulty | [mempool.space](https://mempool.space/) | Difficulty request | Every minute |
| Pool status | Primary and fallback pools reported by miners | A brief TCP connection, no login | Every minute |
| AxeOS update notice | GitHub | Request for ESP-Miner releases | At startup and daily while enabled |

Each service can see your public IP address.

**Upgrading?** Configs that predate the internet switches keep the old background checks enabled. Existing choices are preserved. Check **Global Settings > Internet** after upgrading, especially if you copied an old example config.

## Supported boards

The tuner recognizes 25 board versions from the official AxeOS v2.15.3 list. It checks the reported board version and ASIC model. Unknown boards and mismatched models are refused. **Forks are unsupported**; these checks cannot distinguish firmware that reports the same identifiers.

| Family | Board versions | ASIC | Input | Status |
| --- | --- | --- | --- | --- |
| Gamma | 601 | BM1370 | 5 V | Verified |
| Gamma | 600, 602, 603 | BM1370 | 5 V | Experimental |
| Gamma Duo | 650 | 2 × BM1370 | 5 V | Experimental |
| Gamma Turbo | 801 | 2 × BM1370 | 12 V | Experimental |
| Gamma Hex | 1300 | 6 × BM1370 | 12 V | Experimental |
| Supra | 400, 401, 402, 403 | BM1368 | 5 V | Experimental |
| Supra Hex | 701, 702 | 6 × BM1368 | 12 V | Experimental |
| Ultra | 0.11, 201–205, 207 | BM1366 | 5 V | Experimental |
| Hex | 302, 303 | 6 × BM1366 | 12 V | Experimental |
| Naja Duo | 1201 | 2 × BM1373 | 12 V | Experimental |
| Max | 2.2, 102 | BM1397 | 5 V | Experimental |

**Verified** means it has run on the author's upgraded Gamma 601s: repasted, custom cooling, and a supply with room to spare. A 601 with its stock cooler has not run this tuner yet.

**Experimental** means the project has no verified run on that board:

- Voltage is capped at the ASIC's highest AxeOS preset (1250 mV on a BM1370). **Frequency can exceed the highest preset**, even in Balanced and Efficiency. The hard ceiling is 1.5 × the highest frequency preset, rounded to the nearest 5 MHz.
- The first Start asks you to confirm, once per miner.
- Boards without a regulator sensor (Max, Ultra 0.11–205, Supra 400/401) are judged on the ASIC alone, and their core-current limit is off. Their `current` reading is input current.
- If you run one, please [report how it went](https://github.com/Huldoser/groundhog-tuner/issues/new?template=board-report.md) so it can be marked verified. You can also [send one](#send-a-board) to be tested.

**Firmware:** official AxeOS v2.11.0 or newer. Older firmware uses a different fan setting and is refused. Versions newer than v2.15.x tune with a warning in the log.

## Modes

Each miner has a mode. You pick one for new miners on first start (or in **Global Settings**), and per miner in **AutoTuner Settings**. Picking a mode fills in its limits; you can still change any of them, and the form then says "Custom limits".

| Mode | Goal | Fan | Voltage ceiling | Default caps |
| --- | --- | --- | --- | --- |
| **Max hashrate** | Most hashrate | Manual 100% | The board's hard cap (1500 mV on a Gamma 601) | 68 °C ASIC, 95 °C regulator |
| **Balanced** | More hashrate inside stock-cooler temperatures | AxeOS auto | The top AxeOS preset | 65 °C ASIC, 85 °C regulator, regulator warning current |
| **Efficiency** | Lowest J/TH | AxeOS auto | Stock voltage | 65 °C ASIC, 85 °C regulator |

- **Max hashrate** is for custom cooling and a supply that can take it. It climbs until heat, chip errors, power, or core current stops it. It is not for a stock cooler.
- **Balanced** uses the same climbing logic with stock-cooler limits. AxeOS's own fan control aims 5 °C under the ASIC cap.
- **Efficiency** starts with a stock-voltage ceiling. It responds to chip errors by lowering frequency rather than adding voltage. It also tries voltage reductions at a heat limit. If a trim costs more energy per good hash, it can retry the lower voltage two frequency steps down.

The table shows presets, not permanent restrictions. Custom settings can override them within the board's hard range. Regulator limits apply only where the board reports those readings.

`tools/simulate.py` runs the real tuner against a simulated Gamma 601 on a fast clock, so you can compare the modes in seconds:

```bash
python tools/simulate.py --cooling stock --ambient 24 --hours 8
```

## Install

### Download

There is no published [release](https://github.com/Huldoser/groundhog-tuner/releases) yet. Run from source using Python 3.13, the version tested in CI.

### From source

Choose **Code > Download ZIP** on GitHub and extract the archive, or clone the repository:

```bash
git clone https://github.com/Huldoser/groundhog-tuner.git
cd groundhog-tuner
```

Follow the steps for your system below. Let the app create `config.json` on first start. [config.example.json](config.example.json) shows the defaults; you don't need to copy it.

Source installs keep `config.json` and `history.db` next to the scripts. Packaged builds use a separate directory:

- Windows: `%APPDATA%\Groundhog Tuner`
- macOS: `~/Library/Application Support/Groundhog Tuner`
- Linux: `$XDG_CONFIG_HOME/groundhog-tuner` or `~/.config/groundhog-tuner`

#### Windows

Windows 10 or 11, on a regular (x64) PC or a Windows on ARM machine.

- **Python:** the **Windows installer (64-bit)** from [python.org](https://www.python.org/downloads/windows/). On a regular PC that is the usual download. On a Windows on ARM machine, use it rather than the ARM64 installer: the x64 build runs under emulation, but the ARM64 build cannot open the window because pywebview's .NET helper does not load in it. If the ARM64 build is the `python` on PATH, `main.py` restarts itself in the x64 one.
- **WebView2:** Windows 11 includes the Edge WebView2 runtime, and most Windows 10 PCs have it through Edge. If the window does not open on Windows 10, install the [Evergreen WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) from Microsoft.

Open Command Prompt in this folder:

```bat
python -m pip install -U -r requirements.txt
python main.py
```

On a Windows on ARM machine, `pip` on PATH may be the ARM64 one. `py -0p` lists the interpreters; install with the one whose folder does not end in `-arm64`, for example `"%LocalAppData%\Programs\Python\Python313\python.exe" -m pip install -U -r requirements.txt`.

- **Desktop shortcut:** double-click `install-shortcut.bat`. The shortcut runs `run.bat`, which starts the window with no console.
- **Start at logon:** in Task Scheduler (`taskschd.msc`), create a basic task that runs `run.bat` when you log on. On the **Conditions** tab, clear **Start the task only if the computer is on AC power**.

#### macOS

Install Python 3.13 from [python.org](https://www.python.org/downloads/macos/) or Homebrew, then:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -U -r requirements.txt
./run.sh
```

- **Open from Finder:** double-click `Groundhog Tuner.command`.
- **Start at login:** add that file under System Settings > General > Login Items.

#### Linux

The window uses GTK and WebKit from your distribution:

| Distribution | Packages |
| --- | --- |
| Debian, Ubuntu | `sudo apt install python3-venv python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1` |
| Fedora | `sudo dnf install python3-gobject webkit2gtk4.1` |
| Arch | `sudo pacman -S python-gobject webkit2gtk-4.1` |

Then make a virtual environment that can see those packages, and run:

```bash
python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install -U -r requirements.txt
./run.sh
```

- **No GTK:** `.venv/bin/python -m pip install "pywebview[qt]"` uses Qt instead.
- **Application menu:** `./install-shortcut.sh` adds the app. `./install-shortcut.sh --autostart` also opens it when you log in.

### Updating

1. Quit the app and back up `config.json` and `history.db` outside the installation folder. Before the first release, file formats can change without a migration.
2. For a clean Git checkout on `main`, run `git pull --ff-only`. For a ZIP install or a diverged checkout, install a fresh copy in a new folder instead. Copy your settings and history into the new folder before starting it. Keep the old folder until you've checked the new install.
3. Refresh dependencies in the interpreter that runs the app: `python -m pip install -U -r requirements.txt` on Windows (x64 Python) or `.venv/bin/python -m pip install -U -r requirements.txt` on macOS and Linux.
4. Check your saved limits and [privacy settings](#privacy) before resuming. New presets don't replace existing limits. When upgrading an older config, the app tries to keep one `config.backup-v<N>.json` per saved version. This does not back up history.

**Upgrading to settings format 4:** The app no longer collects weather or looks up locations. It drops those settings from the active configuration. Old backups can still contain a location, and older databases can retain unused weather readings. Your miner samples, reset markers and hardware change dates remain available.

## First start

On first start the app asks four questions:

1. **Cooling:** stock, upgraded, or custom.
2. **What you want most:** the most hashrate, a balance, or the lowest J/TH. Together with cooling this picks the mode for new miners. **Max hashrate** needs custom cooling and an explicit OK; otherwise "most hashrate" gives Balanced.
3. **Watts per miner:** enter a positive value to override the power preset for each miner. Blank uses the family's AxeOS maximum (40 W on a Gamma), except for Gamma 601 Max hashrate (47 W). This is not a shared power budget.
4. **Privacy:** which internet features to switch on, each with what it is for. All of them start off (see [Privacy](#privacy)).

After setup, **Scan Network** finds the miners on your subnet. To check just one miner, enter its address as both the starting and ending IP. **AutoTuner Settings** shows each miner's mode and limits. **Start Autotuner** starts tuning.

If a miner changes IP, right-click its row and choose **Edit Miner Settings**. The app checks the board at the new address. If a scan or another edit has already added that address, the change won't be saved. If you're switching boards, pause tuning first. The saved limits carry over, so review them before resuming. A different experimental board version needs confirmation on the next Start.

If the saved address changes or the miner is removed while an edit or confirmation is open, the app won't apply the action to a replacement at the old address. Select the miner again to edit, restart, reset or delete it. If the list changes while **Restart All Miners** or **Reset All to Baseline** is open, review the updated list and confirm again.

In **Edit Miner Settings** and **AutoTuner Settings**, the fields lock while the app saves. **Close** dismisses the dialog without canceling the submitted change. If the app can't confirm the save, reopen the settings to check the values before trying again.

### Monitor or tune

Opening the dashboard starts **read-only monitoring**. It reports an overheat trip without clearing it. **Start Autotuner** lets the tuner adjust and recover selected miners. **Pause tuning** stops further adjustments but leaves the current clocks and fan settings in place. Restart and Reset to Baseline are separate commands.

If **Start Autotuner** or **Pause tuning** stays disabled after a change and **Check status** appears, click **Check status** to refresh the dashboard. It won't start or pause tuning or resend the previous command.

Pause tuning before restarting or resetting the whole list. You can restart or reset a single miner that isn't being tuned while the others keep running. Wait for the command to finish before starting, editing or deleting miners, or saving AutoTuner Settings. If the app says a miner is busy, your changes weren't saved. Try again when the command finishes.

- **Best** sorts by all-time best difficulty, highest first. Hover for the full value. Sorting uses the full integer, not the rounded display.
- **Odds/yr** estimates the chance of finding a solo block over a year at constant hashrate and network difficulty. Enable **Network difficulty** to see the estimate. A past best share doesn't change the odds.
- **Activity** shows detailed tuning decisions. Click inside the log or focus it with Tab to scroll with the keyboard.

![AutoTuner settings](docs/autotuner.png)

*Scroll down in AutoTuner Settings for the remaining limits and save controls.*

## How it tunes

1. **Opening.** The app checks the live board and firmware, enables overclocking, and sets the fan for the mode. Nothing learned in an earlier session is saved; cooling and voltage can change between runs. A miner already hashing inside its limits continues from the clocks it runs now. A miner that is off, in overheat mode, faulted, or outside its limits starts from its start clocks (its board's stock clocks unless you change them). To start from your configured clocks instead, turn off **Continue from current clocks** in Global Settings.
2. **Fast start** (off on new installations; existing choices are kept). The tuner uses the power and temperatures it sees to estimate the next jump in frequency and voltage. It aims for 6 °C below the temperature caps in Max mode, 8 °C below with auto fan. These are targets, not guarantees.
3. **Steps down.** Heat, power, core current, low input voltage or excessive core-voltage droop can bring the frequency down. Hover over **Phase** to see what held the miner back. For example, low input voltage points to the supply or wiring.
   - The trip guard starts at 72 °C ASIC or 102 °C regulator, 3 °C below the AxeOS cutoffs. It requests at least four frequency steps and one voltage step down, subject to the configured minimums. With default steps that's 20 MHz and 10 mV, with a 30-second settling interval.
   - If AxeOS leaves a cooled chip off in overheat mode during tuning, the tuner can write minimum clocks, clear the flag and restart the miner. It restores auto fan in Balanced and Efficiency.
4. **Steps up.** A cool chip can climb up to four frequency steps at a time. Max and Balanced can add voltage for excess chip errors, low hashrate, repeated above-target share rejects or a failed climb. The default chip-error budget is 2.5% for Gamma 601 Max and 2% otherwise. The tuner judges changes by good hashrate, or by energy per good hash in Efficiency. When a miner reports core current, voltage retries after a failed climb use the same current projection as a regular voltage step. This is an estimate, not a hardware cutoff.
5. **Holds.** At the frequency ceiling the tuner can trim voltage. If more frequency stopped helping, it can retry after the chip cools by 2 °C or after two hours. Errors must be at most half the budget and the chip must be at least one temperature tolerance band below its cap.
6. **Recovers during tuning.**
   - After three consecutive polls showing a stalled chip section, the tuner can restart at stock clocks and work back toward a ceiling 15 MHz below the failed clock, subject to the minimum. It allows two such restarts per session.
   - High settled errors can trigger one restart. The threshold is the greater of 10% and five times the error budget (12.5% for Gamma 601 Max).
   - Flatline detection, on by default for new installs, can restart a miner whose hashrate reading stays frozen for at least a minute. If problems persist, stop tuning and check cooling and power. Switch off the supply before handling connections.

The **Limits** screen shows each board's firmware, regulator, and chip limits, the tuner's hard range, and every mode's preset.

## History

The **History** tab shows how each miner ran. If a read fails or takes longer than 15 seconds, choose **Retry** to read the saved samples again. Previous results stay visible only if they match the selected filters.

- Every 10 minutes while the window is open, History saves a sample for each miner that replies. Samples go in `history.db` next to `config.json`. Each sample records the clock, temperatures (the hotter ASIC sensor if there are two), power and hashrate. Good hashrate subtracts the reported error share from the 10-minute average, falling back to the one-minute or live rate. If the error share is missing, good hashrate is unavailable.
- A settled sample needs at least 10 minutes of uptime at the same clock and core voltage. A reported stop, pause, power fault or overheat starts that wait over for the affected miner. An older rolling average can still appear on the chart.
- The filters pick one miner or the whole fleet, a period (24 hours to everything, **Since reset**, or **Since change**), and a measure: good hashrate, efficiency (J/TH, lower is better), or clock.
- **Best** and **Typical** use settled samples. For **All miners**, each saved miner must have a settled reading for the selected measure in the same poll. The chart still shows individual readings from incomplete polls. Removing a miner takes it out of the fleet results without deleting its history. Hover a point to see the readings, or click a miner's name in the legend to show just that miner.

### Reset to baseline

Double-click a miner to inspect its tuning limits. Clearing a field won't switch tuning off. To disable a miner, uncheck **Tune this miner**. You can copy limits between miners with the same board and mode. The app previews pasted values and asks for confirmation before saving higher limits. Review the changes: even identical boards can have different cooling and power supplies. If a miner is replaced, its tuning settings change, or the mode presets shown in the form change while it is open, the app rejects the whole save. Close and reopen **AutoTuner Settings** to review the current values.

Right-click a miner and choose **Reset to Baseline** to write its board's stock clocks and make them its start clocks. **Settings > Reset All to Baseline** does the same for every miner. Both ask first.

If a reset is interrupted, **Since reset** moves only for miners whose stock start clocks were saved. A miner can reject the live change even when its start clocks were saved. Check **Activity** and the miner's readings before starting the tuner again.

For new paste, a new cooler, or a new supply, set the date under **Edit Miner** ("Hardware changed on"). **Since change** looks for gaps of at least 20 minutes where the first reading after the gap is on the selected local date. The gap can begin the previous day: the search looks back 20 minutes before the date starts. **Since change** starts at the first reading after the longest qualifying gap, or at the beginning of the selected date if none qualifies.

A miner shows as offline after three missed reads in a row (about 15 seconds). One missed read shows "no reply" under its phase. A reboot or a Wi-Fi blip looks like that.

## The author's fleet

The Gamma 601 limits come from six repasted, custom-cooled boards on one Mean Well RSP-320-5 (5 V, 60 A):

- **Gamma 601 Max preset:** 68 °C ASIC, 95 °C regulator, up to 1500 mV and 1250 MHz, 29 A core current and a 2.5% chip-error budget. These are limits, not measured performance or recommended targets for other setups.
- **Power:** 47 W per miner by default. Gamma's AxeOS estimate is regulator output plus 5 W, not power measured at the plug. Individual caps do not guarantee that a shared supply or its wiring can handle the load.
- **Input floor:** 4.9 V, because the 5 V input sags in the wiring.

These numbers are for that cooling and that supply. A stock Gamma, a weaker supply, or a warm room needs other limits, which is what Balanced and Efficiency are for. [docs/decisions.md](docs/decisions.md) has every choice with its reason.

## Development

Use an active Python 3.13 virtual environment with both sets of dependencies. To install the local pre-push hook in a Git checkout:

```bash
python -m pip install -r requirements.txt -r requirements-dev.txt
pre-commit install
```

The hook runs `ruff check`, `ruff format --check`, and `python -m unittest`. GitHub Actions checks Windows, macOS, and Linux on pull requests and pushes to `main`. The Linux job requires 100% statement and branch coverage for the Python modules in the coverage configuration. It also runs the local page in Chrome with temporary settings and no live miners. For those browser tests, install Chrome and `playwright>=1.66.1`, set `GROUNDHOG_UI_TESTS=1`, and run `python -m unittest test_ui`.

To run the standard checks locally:

```bash
pre-commit run --all-files --hook-stage pre-push
python -m coverage run -m unittest
python -m coverage report --fail-under=100
```

- **Updates keep saved values:** `test_upgrade.py` loads `config.json` as each earlier version saved it, from the original upstream app on, and checks that supported values survive, retired settings are removed, the old file is backed up, and the next start changes nothing.
- **Rare tuner paths:** `test_autotune_session_paths.py` drives real tuning sessions against a scripted miner: silent replies, refused writes, trips, and a stop at each wait.
- **Releases:** until the first release, `config.json` and `history.db` may change shape without a migration. Before tagging a release, run `python tools/snapshot_release.py vX.Y.Z` on the code being released and commit `test_fixtures/released/vX.Y.Z`. The release build refuses a tag without a matching snapshot. From then on, `test_upgrade.py` loads every released snapshot with the current code. A change that breaks one needs a migration (a `CONFIG_VERSION` step in `config.py`, or a schema step in `history.py`). Never edit or regenerate a released snapshot.

- **The author's fleet:** `test_fleet.py` compares decisions for a fixed grid of Gamma 601 Max readings against a fingerprint updated for the 2026-12-27 preset. A change that moves it changes that fleet's tuning.
- **Every board and mode:** `test_modes.py` checks that each preset stays inside its board's limits, and that randomized readings never push a decision past them.
- **A board AxeOS adds later:** copy its row from that release's `main/device_config.h` into `boards.py`. A board someone has verified gets its own entry in `VERIFIED_LIMITS`.
- **Modes and their presets** live in `modes.py`.
- **OS-specific code** (notifications, the clock format, window placement) lives in `desktop.py`.
- **Packaging:** install PyInstaller and Pillow in the build environment, plus `pywebview[qt]` and the [required system libraries](.github/workflows/release.yml) on Linux. `pyinstaller --noconfirm packaging/groundhog-tuner.spec` builds for the current OS. The release workflow builds all three packages and creates a draft on a `v*` tag.

## Support the project

The tuner has only run on the author's own upgraded Gamma 601s. Every other board, and every stock setup, needs a real unit to test on.

Sponsorships and bitcoin pay for this project only: test boards and other hardware, development costs, and subscriptions.

### Sponsor

[GitHub Sponsors](https://github.com/sponsors/Huldoser) takes one-time or monthly support. GitHub keeps no fee on sponsorships from personal accounts.

### Bitcoin

```text
bc1qukvdcnwacf7v2w3uwedq4hugs4p38f5hwncjmh
```

- On-chain bitcoin only. Do not send Lightning payments or tokens on other chains to it.
- Payments are public on the blockchain but carry no name. To be listed as a supporter, email the transaction ID and the name to use to <huldoser@gmail.com>.

### Send a board

- **Wanted:** any experimental board from [the table above](#supported-boards), or a stock Gamma 601 with its stock cooler, so Balanced and Efficiency get tested on the setup they are made for.
- **How:** open a [hardware offer](https://github.com/Huldoser/groundhog-tuner/issues/new?template=hardware-offer.md) with the board and its setup, or email <huldoser@gmail.com>. Shipping details go by email. Do not post an address in the issue.
- **What happens to it:** the board stays with the author as a test board and is not sent back. It runs with the tuner, the result is posted in its issue, and after a clean run its row in the table says Verified. There is no set date. A board that does not run cleanly stays experimental until the tuner handles it.

### Supporters

Public sponsors and everyone who sent a board are listed here, under the name they choose. Nobody is listed without asking.

None yet.

## Credit

This project began as a fork of [bitaxe-temp-monitor](https://github.com/Hurllz/bitaxe-temp-monitor) by [Hurllz](https://github.com/Hurllz) and is now developed separately at [Huldoser/groundhog-tuner](https://github.com/Huldoser/groundhog-tuner). Copyright in the original work remains with Hurllz. Copyright in these modifications is held by Andrey Rychkov.

The upstream project also includes work by [DeanCollier](https://github.com/DeanCollier), Andrew Kuehne ([andewkuehne](https://github.com/andewkuehne)), [mrv777](https://github.com/mrv777), and GUI work credited to Birdman332. The headless web server and Docker setup from that project are not in this project.

This is an unofficial tool. It is not affiliated with Hurllz, the Bitaxe project, or ESP-Miner.

## Disclaimer

This program writes frequency, voltage, fan, and overclock settings to your miners.

- **Max hashrate** can exceed stock clocks and voltage. Use it only with custom cooling and a supply and wiring rated for the load.
- **Balanced** and **Efficiency** target lower temperatures but can still exceed stock clocks. None of these modes guarantees safe temperatures.
- **Experimental boards** have no verified hardware run with this tuner.

Overclocking can overheat the ASIC, the regulator, the board, the plug, or the wiring. That can damage hardware or start a fire. A stock cooler, a weak supply, a loose plug, or a warm room makes that more likely. You are responsible for the cooling, power, and limits on your own hardware. Read the settings before you start, and lower them if you are not sure.

The software is provided as is, without warranty. Andrey Rychkov and the other authors are not responsible for damaged hardware, injury, fire, lost mining, or any other loss from using it. The legal warranty disclaimer is in the [MIT License](LICENSE).

## License

MIT. Copyright (c) 2025 Hurllz and Copyright (c) 2026 Andrey Rychkov. See [LICENSE](LICENSE).
