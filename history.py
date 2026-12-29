"""Ten-minute miner samples for the History screen.

Samples live in `history.db` next to `config.json`. A baseline reset is kept as
an event, so the screen can show a miner since its fresh start. A repaste date
is saved on the miner in `config.json`, and the screen can start there too.
"""

import datetime
import itertools
import math
import os
import sqlite3
import statistics
import threading
import time
from contextlib import closing, contextmanager

import config
from boards import asic_temp, axeos_flag_set, power_fault_set

SAMPLE_SECONDS = 10 * 60
# A sample is settled when its setpoint and the miner's uptime are at least this
# old, so its 10-minute hashrate belongs to that setpoint.
SETTLED_SECONDS = 10 * 60
MAX_SERIES_POINTS = 360

PERIODS = {
    "24h": 24 * 3600,
    "7d": 7 * 86400,
    "30d": 30 * 86400,
    "90d": 90 * 86400,
    "all": None,
    "reset": None,
    "repaste": None,
}
METRICS = {
    "good_hashrate": {
        "label": "Good hashrate",
        "unit": "GH/s",
        "higher_is_better": True,
        "digits": 1,
    },
    "efficiency": {
        "label": "Efficiency",
        "unit": "J/TH",
        "higher_is_better": False,
        "digits": 2,
    },
    "frequency": {
        "label": "Clock",
        "unit": "MHz",
        "higher_is_better": True,
        "digits": 0,
    },
}

SAMPLE_COLUMNS = (
    "ts",
    "ip",
    "name",
    "frequency",
    "voltage",
    "hashrate",
    "good_hashrate",
    "error_pct",
    "asic_temp",
    "vr_temp",
    "power",
    "settled",
    "phase",
)
_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS samples (
        ts INTEGER NOT NULL,
        ip TEXT NOT NULL,
        name TEXT,
        frequency INTEGER,
        voltage INTEGER,
        hashrate REAL,
        good_hashrate REAL,
        error_pct REAL,
        asic_temp REAL,
        vr_temp REAL,
        power REAL,
        settled INTEGER NOT NULL DEFAULT 0,
        phase TEXT,
        PRIMARY KEY (ip, ts)
    )
    """,
    "CREATE INDEX IF NOT EXISTS samples_ts ON samples (ts)",
    """
    CREATE TABLE IF NOT EXISTS events (
        ts INTEGER NOT NULL,
        ip TEXT NOT NULL,
        kind TEXT NOT NULL
    )
    """,
)

_db_lock = threading.Lock()


def history_path():
    """`history.db` beside `config.json`."""
    return os.path.join(
        os.path.dirname(os.path.abspath(config.CONFIG_FILE)), "history.db"
    )


@contextmanager
def _connect(path):
    """Close the database before releasing the lock, even if setup fails."""
    with _db_lock, closing(sqlite3.connect(path, timeout=10)) as connection:
        connection.row_factory = sqlite3.Row
        for statement in _SCHEMA:
            connection.execute(statement)
        yield connection


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def _positive(value):
    number = _number(value)
    return number if number is not None and number > 0 else None


def _clock_value(value):
    # Keep fractional steps for comparison, but only store values that
    # round to a positive SQLite INTEGER. One bad miner must not lose a poll.
    number = _number(value)
    return number if number is not None and 0 < round(number) < 2**63 else None


def _whole(value):
    number = _clock_value(value)
    return None if number is None else round(number)


def _running_setpoint(info):
    """An observed interruption invalidates the rolling window, even between writes."""
    frequency = _clock_value(info.get("frequency"))
    voltage = _clock_value(info.get("coreVoltage"))
    if (
        frequency is None
        or voltage is None
        or axeos_flag_set(info.get("miningPaused"))
        or axeos_flag_set(info.get("overheat_mode"))
        or power_fault_set(info.get("power_fault"))
    ):
        return None
    # A reported stop takes precedence over stale averages. Missing or
    # null readings fall back to the next available rate.
    for key in ("hashRate", "hashRate_1m", "hashRate_10m"):
        rate = info.get(key)
        if rate is not None:
            return (frequency, voltage) if _positive(rate) is not None else None
    return None


def sample_hashrate(info):
    """GH/s for a sample: the 10-minute rate, then the 1-minute rate, then live."""
    for key in ("hashRate_10m", "hashRate_1m", "hashRate"):
        rate = _positive(info.get(key))
        if rate is not None:
            return rate
    return None


def sample_from_info(ip, name, info, phase, settled, now):
    """One history row from an AxeOS reading."""
    hashrate = sample_hashrate(info)
    error = _number(info.get("errorPercentage"))
    good = None
    if hashrate is not None and error is not None and 0 <= error <= 100:
        good = hashrate * (1 - error / 100.0)
    sample = {
        "ts": int(now),
        "ip": ip,
        "name": name,
        "frequency": _whole(info.get("frequency")),
        "voltage": _whole(info.get("coreVoltage")),
        "hashrate": hashrate,
        "good_hashrate": good,
        "error_pct": error,
        "asic_temp": _positive(asic_temp(info)),
        "vr_temp": _positive(info.get("vrTemp")),
        "power": _positive(info.get("power")),
        "settled": 1 if settled and hashrate is not None else 0,
        "phase": str(phase or ""),
    }
    return sample


def record_samples(samples, path=None):
    """Save samples. A second sample for the same miner and second replaces the first."""
    if not samples:
        return
    path = path or history_path()
    placeholders = ", ".join("?" for _ in SAMPLE_COLUMNS)
    # Leave unused columns in older databases untouched, even on a conflict.
    updates = ", ".join(
        f"{column} = excluded.{column}" for column in SAMPLE_COLUMNS[2:]
    )
    statement = (
        f"INSERT INTO samples ({', '.join(SAMPLE_COLUMNS)}) VALUES ({placeholders}) "
        f"ON CONFLICT (ip, ts) DO UPDATE SET {updates}"
    )
    rows = [
        tuple(sample.get(column) for column in SAMPLE_COLUMNS) for sample in samples
    ]
    with _connect(path) as connection, connection:
        connection.executemany(statement, rows)


def record_event(ip, kind, ts=None, path=None):
    """Keep a dated event, such as `reset`, for one miner."""
    path = path or history_path()
    moment = int(time.time() if ts is None else ts)
    with _connect(path) as connection, connection:
        connection.execute(
            "INSERT INTO events (ts, ip, kind) VALUES (?, ?, ?)", (moment, ip, kind)
        )


def last_events(kind, path=None):
    """{ip: unix seconds} of the newest event of this kind for each miner."""
    path = path or history_path()
    if not os.path.exists(path):
        return {}
    with _connect(path) as connection:
        rows = connection.execute(
            "SELECT ip, MAX(ts) AS ts FROM events WHERE kind = ? GROUP BY ip", (kind,)
        ).fetchall()
    return {row["ip"]: int(row["ts"]) for row in rows}


def load_samples(since=None, path=None, ip=None):
    """Samples at or after `since`, oldest first, for one miner or all.

    Empty before the first one is saved.
    """
    path = path or history_path()
    if not os.path.exists(path):
        return []
    query = f"SELECT {', '.join(SAMPLE_COLUMNS)} FROM samples"
    clauses = []
    params = []
    if since is not None:
        clauses.append("ts >= ?")
        params.append(int(since))
    if ip:
        clauses.append("ip = ?")
        params.append(ip)
    if clauses:
        query += " WHERE " + " AND ".join(clauses)
    query += " ORDER BY ts, ip"
    with _connect(path) as connection:
        return [dict(row) for row in connection.execute(query, params).fetchall()]


class HistoryRecorder:
    """Save every miner the window reads, once per SAMPLE_SECONDS.

    The window reads each miner every few seconds. The recorder tracks how long
    each setpoint has held, and writes all miners together so a fleet total
    belongs to one moment. The first write waits a full interval.
    """

    def __init__(self, path_fn=history_path, interval=SAMPLE_SECONDS, clock=None):
        self._path_fn = path_fn
        self._interval = interval
        self._clock = clock or time.time
        self._setpoints = {}
        self._next_write = None

    def forget(self, ip):
        """Start the settle clock again, as after a baseline reset."""
        self._setpoints.pop(ip, None)

    def observe(self, readings):
        """`readings` is `[(ip, name, info, phase), ...]`. Returns how many rows were saved."""
        now = self._clock()
        live = []
        for ip, name, info, phase in readings:
            if not isinstance(info, dict):
                continue
            setpoint = _running_setpoint(info)
            known = self._setpoints.get(ip)
            if setpoint is None:
                self.forget(ip)
            elif known is None or known[0] != setpoint:
                self._setpoints[ip] = (setpoint, now)
            live.append((ip, name, info, phase))
        if self._next_write is None:
            self._next_write = now + self._interval
        if now < self._next_write or not live:
            return 0
        self._next_write = now + self._interval
        samples = []
        for ip, name, info, phase in live:
            known = self._setpoints.get(ip)
            uptime = _number(info.get("uptimeSeconds"))
            settled = (
                known is not None
                and now - known[1] >= SETTLED_SECONDS
                and uptime is not None
                and uptime >= SETTLED_SECONDS
            )
            samples.append(sample_from_info(ip, name, info, phase, settled, now))
        record_samples(samples, self._path_fn())
        return len(samples)


def metric_value(sample, metric):
    """The chosen metric for one sample, or None."""
    if metric == "efficiency":
        power = _positive(sample.get("power"))
        rate = _positive(sample.get("hashrate"))
        if power is None or rate is None:
            return None
        terahashes = rate / 1000.0
        return _positive(power / terahashes) if terahashes else None
    if metric == "frequency":
        return _positive(sample.get("frequency"))
    return _positive(sample.get("good_hashrate"))


def _mean(values):
    kept = [value for value in values if value is not None]
    return sum(kept) / len(kept) if kept else None


def fleet_points(samples, metric, fleet=None):
    """Rank only complete rounds; the recorder gives every row in a poll one ts."""
    if fleet is None:
        fleet = {sample["ip"] for sample in samples}
    rounds = {}
    for sample in samples:
        rounds.setdefault(int(sample["ts"]), []).append(sample)
    points = []
    for ts, group in sorted(rounds.items()):
        values = [metric_value(item, metric) for item in group]
        if None in values or {item["ip"] for item in group} != fleet:
            value = None
        elif metric == "efficiency":
            # Pool watts and rates from the same miners, not individual J/TH.
            power = sum(float(item["power"]) for item in group)
            rate = sum(float(item["hashrate"]) for item in group)
            value = _positive(power / (rate / 1000.0))
        elif metric == "frequency":
            value = _positive(_mean(values))
        else:
            value = _positive(sum(values))
        point = {
            "ts": ts,
            "value": value,
            "settled": value is not None and all(item.get("settled") for item in group),
            "asic_temp": _mean(_positive(item.get("asic_temp")) for item in group),
            "frequency": _mean(_positive(item.get("frequency")) for item in group),
            "voltage": _mean(_positive(item.get("voltage")) for item in group),
            "miners": len(group),
        }
        points.append(point)
    return points


def miner_points(samples, metric):
    points = []
    for sample in samples:
        point = dict(sample)
        point["value"] = metric_value(sample, metric)
        point["settled"] = bool(sample.get("settled"))
        point["miners"] = 1
        points.append(point)
    return points


def _better(value, other, higher_is_better):
    return value > other if higher_is_better else value < other


def _downsample(rows, span):
    """Average (ts, value) rows into at most MAX_SERIES_POINTS buckets."""
    if not rows:
        return []
    width = max(SAMPLE_SECONDS, math.ceil(span / MAX_SERIES_POINTS))
    buckets = {}
    for ts, value in rows:
        if value is None:
            continue
        buckets.setdefault(int(ts) // width, []).append((int(ts), value))
    points = []
    for key in sorted(buckets):
        group = buckets[key]
        points.append(
            [
                int(sum(ts for ts, _value in group) / len(group)),
                sum(value for _ts, value in group) / len(group),
            ]
        )
    return points


def summarize(samples, metric, ip=None, *, fleet=None):
    """Everything the History screen draws for one miner or the whole fleet.

    `samples` are already limited to the chosen period. Best and typical use
    settled samples only. The time series shows every sample.
    """
    if metric not in METRICS:
        metric = "good_hashrate"
    meta = METRICS[metric]
    higher = meta["higher_is_better"]
    if ip:
        samples = [sample for sample in samples if sample["ip"] == ip]
        points = miner_points(samples, metric)
    else:
        points = fleet_points(samples, metric, fleet)
    settled = [
        point for point in points if point["settled"] and point["value"] is not None
    ]
    first = min((int(sample["ts"]) for sample in samples), default=None)
    last = max((int(sample["ts"]) for sample in samples), default=None)
    span = (last - first) if first is not None else 0

    series = {}
    by_ip = {}
    for sample in samples:
        by_ip.setdefault(sample["ip"], []).append(
            (sample["ts"], metric_value(sample, metric))
        )
    if ip:
        series[ip] = _downsample(by_ip.get(ip, []), span)
    else:
        for miner_ip, rows in by_ip.items():
            series[miner_ip] = _downsample(rows, span)

    best = None
    for point in settled:
        if best is None or _better(point["value"], best["value"], higher):
            best = point
    values = [point["value"] for point in settled]

    return {
        "metric": metric,
        "meta": dict(meta),
        "first": first,
        "last": last,
        "sample_count": len(points),
        "settled_count": len(settled),
        "hours": len(points) * SAMPLE_SECONDS / 3600,
        "best": (
            None
            if best is None
            else {
                "value": best["value"],
                "ip": best.get("ip") if ip else None,
                "ts": int(best["ts"]),
                "asic_temp": best.get("asic_temp"),
                "frequency": best.get("frequency"),
                "voltage": best.get("voltage"),
            }
        ),
        "typical": statistics.median(values) if values else None,
        "series": series,
    }


def day_start(date_text):
    """Unix seconds at the start of a local `YYYY-MM-DD` date, or None."""
    try:
        day = datetime.date.fromisoformat(str(date_text or "").strip())
        # The default fold (0) selects the first of two midnights.
        midnight = datetime.datetime.combine(day, datetime.time.min)
        start = int(midnight.timestamp())
        if datetime.datetime.fromtimestamp(start) == midnight:
            return start

        # For a missing midnight the two folds bracket the forward jump.
        # Find the transition, not midnight shifted by the size of the gap.
        earlier = int(midnight.replace(fold=1).timestamp())
        while earlier < start:
            middle = (earlier + start) // 2
            if datetime.datetime.fromtimestamp(middle) < midnight:
                earlier = middle + 1
            else:
                start = middle
        return start if datetime.datetime.fromtimestamp(start).date() == day else None
    except (ValueError, OverflowError, OSError):
        return None


def _local_date(ts):
    try:
        return datetime.datetime.fromtimestamp(ts).date()
    except (ValueError, OverflowError, OSError):
        return None


def repaste_moments(days, path=None):
    """{ip: unix seconds} for repaste days, moved to when each miner came back.

    `days` is `{ip: start of local date}`. The first sample after the longest
    gap of at least two sample intervals marks the new paste if it is on that
    date; the preceding sample can be in the lookback before the date starts.
    Without a qualifying gap, keep the start of the date.
    """
    moments = dict(days)
    path = path or history_path()
    if not days or not os.path.exists(path):
        return moments
    with _connect(path) as connection:
        for ip, start in days.items():
            day = _local_date(start)
            if day is None:
                continue
            # Bound the (ip, ts) seek: wall times within one date differ by
            # less than 24h, and each UTC offset is less than 24h in magnitude.
            # A rollback across midnight can make that date non-contiguous.
            rows = connection.execute(
                "SELECT ts FROM samples WHERE ip = ? AND ts >= ? AND ts < ? "
                "ORDER BY ts",
                (ip, start - 2 * SAMPLE_SECONDS, start + 3 * 86400),
            ).fetchall()
            stamps = [int(row["ts"]) for row in rows]
            longest = 2 * SAMPLE_SECONDS - 1
            for before, after in itertools.pairwise(stamps):
                if (
                    after >= start
                    and after - before > longest
                    and _local_date(after) == day
                ):
                    longest = after - before
                    moments[ip] = after
    return moments


def period_samples(
    period, now, ip=None, path=None, repastes=None, *, fleet=None, resets=None
):
    """Samples for a period key, optionally limited to the saved fleet.

    `reset` starts each miner at its last baseline reset, and `repaste` at its
    repaste. `repastes` is `{ip: unix seconds}` from `repaste_moments`.
    """
    seconds = PERIODS.get(period, PERIODS["7d"])
    since = None if seconds is None else int(now - seconds)
    starts = {}
    if period == "reset":
        starts = last_events("reset", path) if resets is None else resets
    elif period == "repaste":
        starts = repastes or {}
    if ip:
        return load_samples(starts.get(ip, since), path, ip)
    if fleet is None:
        return [
            sample
            for sample in load_samples(since, path)
            if sample["ts"] >= starts.get(sample["ip"], 0)
        ]

    # Seek directly to each miner's first eligible row via the (ip, ts) key.
    # A recent reset shouldn't require loading years of discarded samples.
    path = path or history_path()
    if not fleet or not os.path.exists(path):
        return []
    query = f"SELECT {', '.join(SAMPLE_COLUMNS)} FROM samples WHERE ip = ? AND ts >= ?"
    with _connect(path) as connection:
        samples = [
            dict(row)
            for address in fleet
            for row in connection.execute(
                query, (address, starts.get(address, since or 0))
            )
        ]
    return sorted(samples, key=lambda row: (row["ts"], row["ip"]))
