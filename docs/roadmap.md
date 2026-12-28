# Roadmap

Items are grouped by priority. S, M, and L indicate relative effort; Hardware means we need a board to test. To suggest something, [open an issue](https://github.com/Huldoser/groundhog-tuner/issues/new).

## Scope

The app supports **official AxeOS** on the [listed Bitaxe boards](../README.md#supported-boards). It checks the board and ASIC, not the firmware's origin. Forks and clones are unsupported. The first board outside that family to consider is the NerdQAxe++ (see [Later](#later)), once several Bitaxe boards are verified.

## Now

| Item | Size | Why |
| --- | --- | --- |
| **Flatline watchdog** | M | Detection is on by default for new installs. During tuning, a frozen hashrate can trigger a restart ([ESP-Miner #1053](https://github.com/bitaxeorg/ESP-Miner/issues/1053)). Any future watchdog outside tuning sessions must be explicitly enabled. Ordinary monitoring stays read-only. |
| **First release** | M | Test the Windows, macOS, and Linux packages on each system before the first tagged release. Until then, [run from source](../README.md#from-source). |
| **Board report export** | M | Only the Gamma 601 is verified out of 25 board versions. Copy the readings requested in the [board report](../.github/ISSUE_TEMPLATE/board-report.md) in one click, without including network, user or pool identifiers. |

## Next

| Item | Size | Why |
| --- | --- | --- |
| **Electricity cost** | S | A price per kWh that you type in, giving cost per day and per TH on the dashboard and in History. Nothing is looked up online. |
| **Fan cap per miner** | M | Fan noise is a common reason people stop mining at home, and NerdQAxe firmware added a temperature target to run quietly. In Balanced and Efficiency, you pick a top fan speed and the tuner treats the heat as a limit, lowering clocks instead of spinning the fan up. Max hashrate keeps the fan at 100%. |
| **Schedules** | M | A different mode by time of day: Efficiency at night, during peak electricity prices, or outside solar hours. AxeOS owners ask for the same in [ESP-Miner #601](https://github.com/bitaxeorg/ESP-Miner/issues/601) (scheduled display off). |
| **More verified boards, starting with a stock Gamma 601** | Hardware | Every board except the author's upgraded 601s is experimental. This needs [reports](../.github/ISSUE_TEMPLATE/board-report.md) or [donated boards](../README.md#send-a-board). |

## Later

| Item | Size | Why |
| --- | --- | --- |
| **Notice for a new best difficulty** | S | Alert the user when a miner beats the best difficulty shown on the dashboard. |
| **History export to CSV** | S | So people can chart and share their own data. The file stays on your computer. |
| **Code-signed builds** | M | Let users verify the publisher and reduce installation warnings. Signing costs may require [sponsorship](../README.md#support-the-project). |
| **NerdQAxe++ support** | L | Its firmware is a fork with its own fan control, four BM1370 chips, and a 12 V input, so the tuner needs a separate board model and an owner to test it. |

## Not planned

- **A network server, Docker, Umbrel, Home Assistant, or a headless mode.** The dashboard is a desktop window. Its local webview is not a remote monitoring service.
- **Closed clones and other forks** (for example Lucky Miner firmware). Their safety behavior differs from official AxeOS.
- **Telemetry, or any internet feature that starts switched on.** See [Privacy](../README.md#privacy).
- **Phone apps.** Maybe some day; not planned.
