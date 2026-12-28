---
name: Board report
about: Tell us how the tuner ran on your board, so an experimental board can be verified
title: "Board report: <family> <board version>"
---

**Board:** <!-- for example Supra 402 -->
**AxeOS version:** <!-- the version the miner shows -->
**Mode:** <!-- Max hashrate, Balanced, or Efficiency -->
**Cooling:** <!-- stock / upgraded / custom: what you changed -->
**Supply:** <!-- the brand and rating, and how it connects -->
**Room temperature:** <!-- about -->

### How it went

- Clocks it settled at (MHz / mV):
- Good hashrate and power:
- Did AxeOS ever trip (overheat mode, a power fault, or a regulator shutdown)?
- Anything the tuner did that looked wrong:

### Miner readings

This issue is public. **Do not paste the full API reply or your config.** From `http://<miner-ip>/api/system/info`, copy only these readings if available:

- `boardVersion`, `ASICModel`, `version`:
- `frequency`, `coreVoltage`, `coreVoltageActual`:
- `temp`, `temp2`, `vrTemp`, `power`, `errorPercentage`:

### Log

Include only relevant startup, trip or step-down lines. Remove names, IP and MAC addresses, Wi-Fi details, pool and wallet information, and any other identifiers before posting.

```text

```
