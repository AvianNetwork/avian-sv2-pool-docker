#!/usr/bin/env python3
"""The stats history behind the page's charts.

The pool keeps none. Its counters start at zero every time it starts, which
its own payload says out loud in "counters_since", and nothing else was
recording either: the page polls live and this service held no state, so if
nobody had the page open then nothing was observed. A chart needs a past, so
something has to watch whether or not anyone is looking.

This samples the pool on a timer and keeps the samples in sqlite on a named
volume, so they outlive a restart of either service. Python's standard
library only, sqlite3 included: no package index at build time and no
dependency to go stale.

What is stored, and why it is not the raw counters
--------------------------------------------------
Everything chartable here is a cumulative counter, so a rate has to come from
the difference between two samples. The differences are taken once, here,
where the previous sample is in hand, and stored. Each row also carries
"span", the seconds its differences
cover, because a rate is delta/span and span is not the nominal interval
whenever the pool was unreachable for a while. Samples are skipped rather
than zero-filled when the pool cannot be read: a gap in a chart is true, and
a zero is not.

Counters go backwards for two unrelated reasons, and the difference matters:

    the pool restarted     uptime_seconds drops, and every series is back at
                           zero together.
    a miner reconnected    that channel's counters drop on their own, while
                           the pool's uptime keeps climbing.

Either way the new value *is* the difference, because the counter has only
been counting since the reset, and "span" becomes how long that has been -
from uptime_seconds, or from the channel's connected_seconds. Without that,
the first sample after a restart smears a few seconds of shares across a
whole interval and reads as a collapse in hashrate that never happened.

Hashrate, and why the pool's own figure is not charted
------------------------------------------------------
The pool reports estimated_hashrate as accepted x hashes_per_share divided by
how long the channel has been connected: an average over the whole
connection. That is the right number for the table, where the question is
what a miner is worth over its life, and the wrong one for a chart. It is a
running mean, so its denominator only grows: after a day connected, an hour
at double speed moves it by a twentieth, and the line goes flat and stays
flat whatever the miner does. A chart of it is a chart of its own age.

So the row stores "hashes", the work actually done inside that span: each
channel's accepted difference times what one of its shares is worth, summed.
Divided by span at query time, that is a hashrate over the bucket and
nothing else, and it moves when the miner does. The pool's gauge is still
stored beside it, both because the rows written before this have nothing
else in them and because the two disagreeing is itself worth being able to
see.

Per channel and not per worker, because what a share is worth is the
channel's own share target: two channels behind one worker label can be
aimed at targets a thousand apart, and an average share would belong to
neither of them.

An algorithm's share counts are summed from its channels' differences, and
never from a difference of its channels' sums, which is not the same thing.
The pool reports no algorithm-wide share counter, and a sum over whoever is
connected right now falls every time somebody disconnects. Summing the
differences charges a departure zero, which is what happened, rather than
reading it as a reset.

Identity, and its one honest limit
----------------------------------
Stratum v2 gives a miner no identity beyond the worker label it declares in
--sv2-user, and channel ids are reassigned on reconnect, so a channel id
cannot key a series meant to outlive a disconnect. The label can, and is what
is keyed on here. Two machines both calling themselves worker1 therefore
share one series; each row's channel count records how many contributed,
which is how you can tell that is what you are looking at.
"""

import math
import os
import sqlite3
import threading
import time

# Empty disables history. The page and the live stats do not depend on it.
HISTORY_DB = os.environ.get("HISTORY_DB", "/data/history.sqlite3")
HISTORY_INTERVAL = max(1.0, float(os.environ.get("HISTORY_INTERVAL", "15")))
HISTORY_RETENTION_DAYS = float(os.environ.get("HISTORY_RETENTION_DAYS", "7"))
# A cap on points per series in one response, so a week-long request comes
# back as a chart and not as forty thousand points nobody can see.
HISTORY_MAX_POINTS = max(1, int(os.environ.get("HISTORY_MAX_POINTS", "480")))

PRUNE_INTERVAL = 3600.0

# Blocks are kept for longer than samples, and by default forever. A sample is
# one point on a chart and a week of them is plenty; a block is the thing the
# whole stack exists to find, and there are a few a day at most. Zero means no
# pruning, which is the default for this and not for the samples.
BLOCK_RETENTION_DAYS = float(os.environ.get("BLOCK_RETENTION_DAYS", "0"))
# A cap on how many are returned, newest first. Independent of the sample
# window: asking for an hour of charts should still show the last block found,
# whenever that was.
BLOCK_MAX_ROWS = max(1, int(os.environ.get("BLOCK_MAX_ROWS", "50")))

# The depth at which a coinbase can be spent, which on Avian is 100 and is
# the only depth that means anything for a block this stack found. Learned
# from the resolver, which stops asking about a block there, rather than
# configured here: two copies of a number this page prints next to somebody's
# reward are two numbers that can disagree. None until the first sample.
_MATURITY = None

# The node's height when the resolver last looked, from the same place and
# for the same reason: with it the page works out how deep a block is by
# subtracting its height, instead of printing the confirmations a row
# stopped at when it settled.
_TIP_HEIGHT = None

# Which node software the resolver last said it was talking to, as the
# (name, version) it read out of the node's user agent. Kept here because the
# sampler already reads the resolver on a timer, so the page can print it
# without a request of its own to a service it otherwise asks about blocks.
# None until the first sample, and from a resolver too old to say.
_NODE = None

# Two tables rather than one with a scope column, because the obvious sentinel
# for "the whole algorithm" is an empty worker label, and an empty worker
# label is a real thing: --sv2-user takes a bare address, and then there is
# no label at all.
SCHEMA = """
CREATE TABLE IF NOT EXISTS algo_samples (
    ts        INTEGER NOT NULL,
    algorithm TEXT    NOT NULL,
    accepted  INTEGER NOT NULL,
    rejected  INTEGER NOT NULL,
    blocks    INTEGER NOT NULL,
    hashrate  REAL    NOT NULL,
    channels  INTEGER NOT NULL,
    span      INTEGER NOT NULL,
    -- The work behind this row's accepted shares, in hashes: each channel's
    -- own share target decides what one of its shares was worth. Summed over
    -- a bucket and divided by the span, this is the hashrate the charts
    -- draw. Zero on a row written before the column existed, which is why
    -- the query falls back to the gauge rather than drawing a floor.
    hashes    REAL    NOT NULL DEFAULT 0,
    -- Submissions against a job the channel no longer held. Refused, but
    -- deliberately not counted as invalid by the pool, which reissues work
    -- instead: a miner that was a job behind has done nothing wrong. Kept
    -- apart from rejected here for the same reason.
    desync    INTEGER NOT NULL DEFAULT 0,
    -- Blocks whose hash the pool later saw as the tip. The weaker number,
    -- blocks, is what it forwarded. Both are sampled because the gap between
    -- them is the thing the resolver explains, and both start again at zero
    -- when the pool restarts, so neither survives anywhere but here.
    confirmed INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS algo_samples_key
    ON algo_samples (algorithm, ts);
CREATE INDEX IF NOT EXISTS algo_samples_ts ON algo_samples (ts);

CREATE TABLE IF NOT EXISTS worker_samples (
    ts        INTEGER NOT NULL,
    algorithm TEXT    NOT NULL,
    worker    TEXT    NOT NULL,
    accepted  INTEGER NOT NULL,
    rejected  INTEGER NOT NULL,
    blocks    INTEGER NOT NULL,
    hashrate  REAL    NOT NULL,
    channels  INTEGER NOT NULL,
    span      INTEGER NOT NULL,
    desync    INTEGER NOT NULL DEFAULT 0,
    hashes    REAL    NOT NULL DEFAULT 0,
    -- Which miner, as opposed to which label. A worker name is whatever a
    -- miner typed, so two strangers both calling their rig "cpu" are one
    -- label and are not one miner. The payout address is what actually
    -- tells them apart, and the prefix of it is already on the page in the
    -- PAYS column, so storing it here discloses nothing new.
    --
    -- Three values, and the difference between the last two matters. The
    -- prefix is a row the pool named. Empty is a row it declined to name,
    -- which no released pool does, since the stats endpoint always carries
    -- one. Null is a row written before this column existed, and those
    -- cannot be attributed to either of two miners sharing a label; the
    -- query below credits them only where the label has one claimant.
    payout    TEXT
);
-- The unique index is in _migrate, not here: it names the payout column,
-- which an old database does not have until _migrate has added it.
CREATE INDEX IF NOT EXISTS worker_samples_ts ON worker_samples (ts);

-- One row per block hash the pool has ever reported as unconfirmed, with
-- what the resolver made of it. Keyed by the hash and not by a timestamp,
-- because the verdict changes and the block does not: a hash arrives
-- pending, becomes on chain or lost, and the row is the same row throughout.
--
-- This is the durable half of the feature. The pool holds sixteen hashes and
-- drops the oldest, and the resolver holds a bounded cache in memory, so
-- neither of them can be asked what happened last week. Nothing else in the
-- stack records it.
CREATE TABLE IF NOT EXISTS blocks (
    hash          TEXT    NOT NULL PRIMARY KEY,
    algorithm     TEXT    NOT NULL,
    first_seen    INTEGER NOT NULL,
    updated       INTEGER NOT NULL,
    verdict       TEXT    NOT NULL,
    height        INTEGER,
    confirmations INTEGER,
    -- Who the block was for. The worker label comes from the pool and from
    -- nowhere else, because no worker label is written into a chain; the
    -- address is a prefix, and comes from whichever of the chain and the
    -- pool the resolver had. Null where nothing said, which is every row
    -- written before this column existed and is not the same as nobody.
    worker        TEXT,
    payout        TEXT
);
CREATE INDEX IF NOT EXISTS blocks_first_seen ON blocks (first_seen);
"""

COUNTERS = ("accepted", "rejected", "desync", "blocks")
# The algorithm-wide counters, which are not the same set: the pool reports no
# algorithm-wide share counts, and reports confirmations only per algorithm
# and never per channel.
ALGO_COUNTERS = ("blocks", "confirmed")

# A verdict that has been resolved, as opposed to one that is only the absence
# of an answer. Stored verdicts never go back to one of these, because a
# resolver that restarts asks every listed hash again from scratch and its
# first answer about a hash it has just met is "pending".
UNRESOLVED = ("pending", "unknown")

# The one verdict that means the chain took it. Spelled here because both
# queries below ask for it by name and the resolver owns the word.
ONCHAIN = "onchain"

# Verdicts the Blocks found filter calls off the chain. A block still waiting
# for a verdict counts as on it, so one found a moment ago is not hidden.
OFF_CHAIN = ("lost", "unseen")


def _migrate(connection):
    """Adds what an older database is missing. Cheap, and runs every open.

    A deployment that has been sampling for a week has a populated
    algo_samples without the confirmed column, and CREATE TABLE IF NOT EXISTS
    will not add it. Dropping the table would throw away the only copy of
    that week.
    """
    columns = {row[1] for row in
               connection.execute("PRAGMA table_info(algo_samples)")}
    if "confirmed" not in columns:
        # The rows written before this existed did not record it, and zero is
        # the honest value for them: not "no blocks were confirmed", but "this
        # column's difference was not being counted", which sums to the same
        # chart.
        connection.execute("ALTER TABLE algo_samples"
                           " ADD COLUMN confirmed INTEGER NOT NULL DEFAULT 0")
        print("web: history, added the confirmed column to algo_samples",
              flush=True)
    for table in ("algo_samples", "worker_samples"):
        columns = {row[1] for row in
                   connection.execute("PRAGMA table_info(%s)" % table)}
        # No columns at all is a table that does not exist, which SCHEMA has
        # just created in every real call and which only a test can arrange.
        if columns and "hashes" not in columns:
            # Zero means "this row did not record the work", and the query
            # below reads a bucket of zeros as "fall back to the gauge"
            # rather than as an idle pool.
            connection.execute("ALTER TABLE %s"
                               " ADD COLUMN hashes REAL NOT NULL DEFAULT 0"
                               % table)
            print("web: history, added the hashes column to %s" % table,
                  flush=True)
        if columns and "desync" not in columns:
            # Same reasoning as above, and the pool only started reporting
            # this number in 712d8d8: zero on the older rows means it was not
            # being counted, not that no miner was ever a job behind.
            connection.execute("ALTER TABLE %s"
                               " ADD COLUMN desync INTEGER NOT NULL DEFAULT 0"
                               % table)
            print("web: history, added the desync column to %s" % table,
                  flush=True)


    columns = {row[1] for row in
               connection.execute("PRAGMA table_info(worker_samples)")}
    if columns and "payout" not in columns:
        # Null, and deliberately not empty: see the column's note in SCHEMA.
        # These rows were written when the label was the only key, so a label
        # two miners shared has their blocks mixed together in them and
        # nothing here can separate them again.
        connection.execute("ALTER TABLE worker_samples ADD COLUMN payout TEXT")
        print("web: history, added the payout column to worker_samples",
              flush=True)
    if columns:
        # The old key was (algorithm, worker, ts), which is one row per label
        # per second: with two miners sharing a label it would now drop one
        # of the two rows a sample writes. Retired by name, once, and the
        # replacement is created here rather than in SCHEMA because the
        # column it names has only just been added.
        connection.execute("DROP INDEX IF EXISTS worker_samples_key")
        connection.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS worker_samples_payout_key"
            " ON worker_samples (algorithm, worker, payout, ts)")

    columns = {row[1] for row in connection.execute("PRAGMA table_info(blocks)")}
    for column in ("worker", "payout"):
        if columns and column not in columns:
            # Null rather than empty, and the difference is the point: a
            # block found before the pool could say whose it was has no
            # answer here, where a block found after it has one, and the
            # page says those two things differently.
            connection.execute("ALTER TABLE blocks ADD COLUMN %s TEXT"
                               % column)
            print("web: history, added the %s column to blocks" % column,
                  flush=True)


def _text(value):
    """A string worth storing, or None. Empty is nothing, not an answer."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    # NaN and the infinities are not values a chart can place, and json.dumps
    # writes them as bare NaN and Infinity, which is not JSON and which the
    # page's JSON.parse rejects outright.
    if number != number or number in (float("inf"), float("-inf")):
        return 0.0
    return number


# A share target is 32 bytes of little-endian hex, the same way the pool
# prints it, and the work behind a share that meets it is 2^256 over the
# number of hashes at or below it.
_TWO_256 = 1 << 256


def _hashes_per_share(target_hex):
    """How many hashes one accepted share on this target stands for.

    Zero for anything unreadable, which costs that channel its contribution
    to the chart rather than inventing one. A pool too old to report the
    target reports nothing here, and the query falls back to the gauge.
    """
    try:
        raw = bytes.fromhex(str(target_hex))
    except (TypeError, ValueError):
        return 0.0
    if len(raw) != 32:
        return 0.0
    target = int.from_bytes(raw, "little")
    # A target of all ones is every hash, and the pool uses an unset target
    # to mean it has not sized the channel yet.
    if target <= 0 or target >= _TWO_256 - 1:
        return 0.0
    return _TWO_256 / (target + 1)


def _cumulative(stats):
    """The cumulative counters in one payload, keyed by series.

    Returns (algorithms, workers, channels). A worker key is (algorithm,
    label, payout), and gathers every channel declaring that label on behalf
    of that address. The payout is in the key because the label alone is not
    an identity: a worker name is whatever a miner typed, and two strangers
    who both call their rig "cpu" would otherwise be one series, each of them
    shown the other's blocks. The third is per channel rather than per
    worker, keyed by (worker key, id), and carries what the differencing
    needs to turn shares into work.
    """
    algorithms = {}
    workers = {}
    channel_work = {}
    for entry in stats.get("algorithms") or []:
        if not isinstance(entry, dict):
            continue
        algorithm = str(entry.get("algorithm") or "")
        if not algorithm:
            continue
        channels = [c for c in (entry.get("channels") or [])
                    if isinstance(c, dict)]
        algorithms[algorithm] = {
            # The two algorithm-wide counters the pool does report. Shares are
            # not among them; see the module docstring.
            "blocks": _int(entry.get("blocks_submitted")),
            "confirmed": _int(entry.get("blocks_confirmed")),
            "hashrate": sum(_float(c.get("estimated_hashrate"))
                            for c in channels),
            "channels": len(channels),
        }
        for channel in channels:
            # Empty rather than None for a pool that names nobody, so that
            # the unique index still separates two rows: SQLite holds two
            # NULLs to be distinct and would keep both. No released pool
            # takes this branch; the stats endpoint always carries a prefix.
            key = (algorithm, str(channel.get("worker") or ""),
                   str(channel.get("payout_prefix") or ""))
            row = workers.setdefault(key, {
                "accepted": 0, "rejected": 0, "desync": 0, "blocks": 0,
                "hashrate": 0.0, "channels": 0, "connected": 0,
            })
            row["accepted"] += _int(channel.get("accepted"))
            row["rejected"] += _int(channel.get("rejected"))
            # Absent from a pool older than 712d8d8, which reads as zero and
            # is the right answer for one: it was counting these and not
            # saying so, and nothing here can recover what it did not say.
            row["desync"] += _int(channel.get("desync"))
            row["blocks"] += _int(channel.get("blocks_submitted"))
            row["hashrate"] += _float(channel.get("estimated_hashrate"))
            row["channels"] += 1
            row["connected"] = max(row["connected"],
                                   _int(channel.get("connected_seconds")))
            # Keyed by the pool's own channel id, which is what stays the
            # same across two samples. A reconnecting miner gets a new one,
            # and a new id is a new channel here, which is the truth: its
            # counters started again.
            channel_work[(key, _int(channel.get("id")))] = (
                _int(channel.get("accepted")),
                _hashes_per_share(channel.get("share_target")),
            )
    return algorithms, workers, channel_work


def _advance(previous, current, names, elapsed, counting_for,
             force_reset=False):
    """Differences for one series, or None when there is no baseline yet.

    counting_for is how long the source has been counting. It is consulted
    only on a reset: then the new value is the difference, and it covers that
    long rather than the whole elapsed interval.
    """
    if previous is None and not force_reset:
        # First sighting. Nothing to difference against, so nothing is
        # claimed; the next sample has a baseline.
        return None
    reset = (force_reset or previous is None
             or any(current[name] < previous[name] for name in names))
    if not reset:
        return {name: current[name] - previous[name] for name in names}, elapsed
    span = counting_for if 0 < counting_for < elapsed else elapsed
    return {name: current[name] for name in names}, max(1, span)


class History:
    """The sampler: one writer thread, and readers who open their own.

    A sqlite connection belongs to the thread that created it and raises if
    used from another, so the connection the sampler writes through is opened
    by the sampler, inside _run, and never handed to it. Reads go through the
    module-level query(), which opens a short-lived read-only connection of
    its own; in WAL mode those block neither the writer nor each other.
    """

    def __init__(self, path=None, interval=None, retention_days=None,
                 fetch=None, fetch_blocks=None):
        self.path = HISTORY_DB if path is None else path
        self.interval = HISTORY_INTERVAL if interval is None else interval
        self.retention_days = (HISTORY_RETENTION_DAYS if retention_days is None
                               else retention_days)
        self.block_retention_days = BLOCK_RETENTION_DAYS
        self.fetch = fetch
        # The resolver's verdicts. Optional: without it the samples and the
        # charts are exactly what they were, and the blocks table stays empty.
        self.fetch_blocks = fetch_blocks
        self.enabled = False
        self._prev_algos = {}
        self._prev_workers = {}
        self._prev_channels = {}
        self._prev_ts = None
        self._prev_uptime = None
        self._pruned_at = 0.0

    # -- lifecycle ---------------------------------------------------------

    def open(self):
        """Creates the database, or explains why there will be no history.

        Not fatal either way. A page without charts still serves the live
        stats, which is what people came for, and a stats service that
        refuses to start because a volume is missing is worse than one that
        says so and carries on.
        """
        if not self.path:
            print("web: HISTORY_DB is empty, so no history is recorded",
                  flush=True)
            return None
        try:
            connection = sqlite3.connect(self.path, timeout=10.0)
            # WAL, so a reader never sees a half-written sample and never
            # blocks the writer. NORMAL, because losing the last sample to a
            # power cut costs one point on a chart.
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=NORMAL")
            connection.executescript(SCHEMA)
            _migrate(connection)
            connection.commit()
        except (sqlite3.Error, OSError) as exc:
            print("web: no history, %s is unusable: %s" % (self.path, exc),
                  flush=True)
            return None
        self.enabled = True
        return connection

    def start(self):
        """Starts sampling in the background. Returns whether it will.

        This opens the database once and closes it again without sampling,
        only so that an unwritable volume is one line at startup rather than
        a line every interval forever. The connection the sampler uses is a
        different one, opened on the sampler's own thread, because a sqlite
        connection cannot be used from a thread other than the one that made
        it. Creating the schema twice is free: it is CREATE IF NOT EXISTS.
        """
        probe = self.open()
        if probe is None:
            return False
        probe.close()
        threading.Thread(target=self._run, name="history", daemon=True).start()
        print("web: sampling the pool every %gs into %s, keeping %g days"
              % (self.interval, self.path, self.retention_days), flush=True)
        return True

    def _run(self):
        connection = self.open()
        if connection is None:
            return
        while True:
            try:
                self.sample(connection)
            except Exception as exc:
                # A sampler that dies takes every future chart with it, and
                # does it silently, so this catches wider than it would like.
                print("web: history sample failed: %r" % (exc,), flush=True)
            time.sleep(self.interval)

    # -- sampling ----------------------------------------------------------

    def sample(self, connection, stats=None, now=None):
        """Takes one sample. Returns the rows written, which the tests check."""
        if stats is None:
            stats = self.fetch() if self.fetch else None
        now = time.time() if now is None else now
        # Before the early return below, because an unreachable pool says
        # nothing about the resolver: the verdict on a block found an hour ago
        # is still worth recording while the pool's stats port is down.
        self.record_blocks(connection, now=now)
        if not isinstance(stats, dict):
            # Unreachable, or not JSON this understands. No row: the gap is
            # the honest record, and the previous timestamp is left alone so
            # the next sample's span covers the whole outage.
            return [], []
        algo_rows, worker_rows = self._rows(stats, now)
        self._write(connection, algo_rows, worker_rows, now)
        return algo_rows, worker_rows

    def _rows(self, stats, now):
        uptime = _int(stats.get("uptime_seconds"))
        restarted = (self._prev_uptime is not None
                     and uptime < self._prev_uptime)
        algos, workers, channel_work = _cumulative(stats)
        # Rounded, not truncated. The sampler fires a shade early as often
        # as not, so int() turned a 14.98 second interval into 14 and every
        # rate drawn from it came out 7% high. Measured on a live stack
        # before the fix: half the samples stored a span of 14 while their
        # timestamps were a clean 15 apart.
        elapsed = max(1, round(now - self._prev_ts) if self._prev_ts else 0)
        stamp = int(now)

        # The work behind this interval's shares, per worker, from each
        # channel's own accepted difference and its own share target. Done
        # here rather than inside the worker loop because a worker's channels
        # are only a sum by the time they reach it, and a sum of shares
        # cannot be turned back into work.
        hashes = {}
        for (key, channel_id), (accepted, per_share) in channel_work.items():
            before = self._prev_channels.get((key, channel_id))
            if before is None:
                # First sighting of this channel. Its shares so far were
                # earned before this service was watching, and charging them
                # to this one bucket would draw a spike that never happened.
                continue
            # The same two resets as everywhere else, and the same answer:
            # the counter has only been counting since it went back to zero,
            # so the new value is the difference.
            gained = accepted if (restarted or accepted < before) \
                else accepted - before
            hashes[key] = hashes.get(key, 0.0) + gained * per_share

        worker_rows = []
        shares = {}
        for key, current in workers.items():
            algorithm, worker, payout = key
            # A channel cannot have been connected for longer than the pool
            # has been up, whatever it reports.
            connected = (min(current["connected"], uptime) if uptime
                         else current["connected"])
            advanced = _advance(self._prev_workers.get(key), current, COUNTERS,
                                elapsed, connected, force_reset=restarted)
            if advanced is None:
                continue
            delta, span = advanced
            worked = hashes.get(key, 0.0)
            worker_rows.append((stamp, algorithm, worker, delta["accepted"],
                                delta["rejected"], delta["blocks"],
                                current["hashrate"], current["channels"],
                                span, delta["desync"], worked, payout))
            total = shares.setdefault(algorithm, {"accepted": 0, "rejected": 0,
                                                  "desync": 0, "hashes": 0.0})
            total["accepted"] += delta["accepted"]
            total["rejected"] += delta["rejected"]
            total["desync"] += delta["desync"]
            total["hashes"] += worked

        algo_rows = []
        for algorithm, current in algos.items():
            advanced = _advance(self._prev_algos.get(algorithm), current,
                                ALGO_COUNTERS, elapsed, uptime,
                                force_reset=restarted)
            if advanced is None:
                continue
            delta, span = advanced
            total = (shares.get(algorithm)
                     or {"accepted": 0, "rejected": 0, "desync": 0,
                         "hashes": 0.0})
            algo_rows.append((stamp, algorithm, total["accepted"],
                              total["rejected"], delta["blocks"],
                              current["hashrate"], current["channels"], span,
                              delta["confirmed"], total["desync"],
                              total["hashes"]))

        self._prev_algos = algos
        self._prev_workers = workers
        self._prev_channels = {k: accepted
                               for k, (accepted, _) in channel_work.items()}
        self._prev_uptime = uptime
        self._prev_ts = now
        return algo_rows, worker_rows

    def record_blocks(self, connection, payload=None, now=None):
        """Stores the resolver's verdicts. Returns the rows written.

        The resolver is a cache and this is the record. It holds its verdicts
        in memory and bounded, and the pool's own list is sixteen long, so
        without this a block that lost a race is forgotten by the whole stack
        within a few more submissions.
        """
        if payload is None:
            payload = self.fetch_blocks() if self.fetch_blocks else None
        if not isinstance(payload, dict):
            # No resolver, or it could not be read. Not an error: the samples
            # and the charts do not depend on it.
            return []
        settle = payload.get("settle_confirmations")
        if isinstance(settle, int) and settle > 0:
            global _MATURITY
            _MATURITY = settle
        tip = payload.get("tip_height")
        if isinstance(tip, int) and tip > 0:
            global _TIP_HEIGHT
            _TIP_HEIGHT = tip
        # Replaced only by an answer, like the two above. The resolver keeps
        # its last good reading, so a missing one here is a resolver that has
        # not asked yet and not a node that stopped having a version.
        network = payload.get("network")
        seen = network.get("node") if isinstance(network, dict) else None
        if (isinstance(seen, dict) and isinstance(seen.get("name"), str)
                and isinstance(seen.get("version"), str)):
            global _NODE
            _NODE = (seen["name"], seen["version"])
        now = time.time() if now is None else now
        stamp = int(now)
        rows = []
        for entry in payload.get("blocks") or []:
            if not isinstance(entry, dict):
                continue
            block_hash = str(entry.get("hash") or "").lower()
            if len(block_hash) != 64 or set(block_hash) - set("0123456789abcdef"):
                continue
            verdict = str(entry.get("verdict") or "unknown")
            first_seen = _int(entry.get("first_seen")) or stamp
            height = entry.get("height")
            confirmations = entry.get("confirmations")
            rows.append((
                block_hash,
                str(entry.get("algorithm") or ""),
                first_seen,
                stamp,
                verdict,
                height if isinstance(height, int) else None,
                confirmations if isinstance(confirmations, int) else None,
                _text(entry.get("worker")),
                _text(entry.get("payout")),
            ))
        if not rows:
            return []
        unresolved = ", ".join("'%s'" % v for v in UNRESOLVED)
        with connection:
            connection.executemany(
                "INSERT INTO blocks (hash, algorithm, first_seen, updated,"
                " verdict, height, confirmations, worker, payout)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(hash) DO UPDATE SET"
                "   algorithm = excluded.algorithm,"
                # The earliest sighting, not the latest. A resolver that
                # restarts meets every still-listed hash again and reports
                # first seeing it just now, which would otherwise rewrite the
                # one timestamp here that cannot be recovered from anywhere.
                "   first_seen = min(blocks.first_seen, excluded.first_seen),"
                "   updated = excluded.updated,"
                # A verdict never goes back to the absence of one, for the
                # same reason: after a restart the first answer about a hash
                # is "pending", and overwriting "lost" with it would undo the
                # only record of what happened.
                "   verdict = CASE WHEN excluded.verdict IN (%s)"
                "                   AND blocks.verdict NOT IN (%s)"
                "                  THEN blocks.verdict"
                "                  ELSE excluded.verdict END,"
                "   height = COALESCE(excluded.height, blocks.height),"
                "   confirmations = CASE WHEN excluded.verdict IN (%s)"
                "                        THEN blocks.confirmations"
                "                        ELSE excluded.confirmations END,"
                # Attribution is remembered here and only cached upstream.
                # The resolver holds it in memory and bounded, and the pool
                # it came from holds a few dozen blocks and forgets them on
                # a restart, so a row that has an answer keeps it rather
                # than letting a later silence take it away.
                "   worker = COALESCE(excluded.worker, blocks.worker),"
                "   payout = COALESCE(excluded.payout, blocks.payout)"
                % (unresolved, unresolved, unresolved), rows)
        return rows

    def _write(self, connection, algo_rows, worker_rows, now):
        # REPLACE rather than INSERT, because the unique index is on
        # (series, ts) and ts has a one-second resolution: a clock step, or a
        # very short interval, can land two samples on the same second, and
        # the later one is the better record of it.
        with connection:
            if algo_rows:
                connection.executemany(
                    "REPLACE INTO algo_samples (ts, algorithm, accepted,"
                    " rejected, blocks, hashrate, channels, span, confirmed,"
                    " desync, hashes)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", algo_rows)
            if worker_rows:
                connection.executemany(
                    "REPLACE INTO worker_samples (ts, algorithm, worker,"
                    " accepted, rejected, blocks, hashrate, channels, span,"
                    " desync, hashes, payout)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    worker_rows)
        if now - self._pruned_at >= PRUNE_INTERVAL:
            self.prune(connection, now)

    def prune(self, connection, now=None):
        """Drops samples past the retention window."""
        now = time.time() if now is None else now
        self._pruned_at = now
        if self.retention_days > 0:
            cutoff = int(now - self.retention_days * 86400)
            with connection:
                connection.execute("DELETE FROM algo_samples WHERE ts < ?",
                                   (cutoff,))
                connection.execute("DELETE FROM worker_samples WHERE ts < ?",
                                   (cutoff,))
        # Separately, and off by default. A sample is one point on a chart and
        # a week of them is plenty. A block is what the stack is for.
        if self.block_retention_days > 0:
            cutoff = int(now - self.block_retention_days * 86400)
            with connection:
                connection.execute("DELETE FROM blocks WHERE first_seen < ?",
                                   (cutoff,))


# -- reading ---------------------------------------------------------------

def _bucket(hours, max_points):
    """Seconds per point, so that a long window is still a readable chart."""
    span = max(1.0, hours * 3600.0)
    return max(int(HISTORY_INTERVAL), int(math.ceil(span / max_points)), 1)


def _found(cursor):
    """Blocks per miner, as a lookup over (algorithm, label, payout).

    Keyed on the payout and not only on the label, because a worker name is
    whatever a miner typed and two strangers may have typed the same one. The
    page puts this figure beside a channel, so getting it wrong credits one
    miner with another's block, which on a solo pool is the worst thing this
    column could say.

    Rows written before the payout column existed are null, and those are the
    ones with no answer: they were recorded when the label was the only key,
    so a label two miners shared has both of their blocks mixed into them
    beyond separating. They are credited to a label that has exactly one
    claimant, where there is no one else they could belong to, and dropped
    for a label that has more than one, where crediting them would be a
    guess. That loses a count rather than misattributing it, which is the
    right way round.

    Not windowed. The chart selector asks about rates, and an hour of charts
    should not retire a block found yesterday. Still bounded by what the
    sampler has kept.
    """
    attributed = {}
    legacy = {}
    claimants = {}
    for algorithm, label, payout, blocks in cursor.execute(
            "SELECT algorithm, worker, payout, SUM(blocks)"
            " FROM worker_samples GROUP BY algorithm, worker, payout"):
        blocks = int(blocks or 0)
        if payout is None:
            legacy[(algorithm, label)] =                 legacy.get((algorithm, label), 0) + blocks
            continue
        attributed[(algorithm, label, payout)] = blocks
        # An empty payout is a pool that named nobody, which is not a
        # claimant: it cannot be the one miner a legacy row belongs to.
        if payout:
            claimants.setdefault((algorithm, label), set()).add(payout)

    def blocks_for(algorithm, label, payout):
        if payout is None:
            # Asking about the unattributed rows themselves, which is only
            # reachable from a database whose newest rows predate the column.
            return legacy.get((algorithm, label), 0)
        total = attributed.get((algorithm, label, payout), 0)
        if claimants.get((algorithm, label)) == {payout}:
            total += legacy.get((algorithm, label), 0)
        return total

    return blocks_for


def _series(cursor, sql, params, bucket, extras=()):
    series = {}
    for row in cursor.execute(sql, params):
        key, stamp, accepted, rejected, blocks, hashrate, channels, span = row[:8]
        point = {
            "ts": int(stamp),
            "accepted": int(accepted or 0),
            "rejected": int(rejected or 0),
            "blocks": int(blocks or 0),
            # Averaged over the bucket, because it is a gauge. Summing it
            # would multiply the hashrate by the number of samples in a point.
            "hashrate": round(float(hashrate or 0.0), 3),
            "channels": int(channels or 0),
            # None, not falsy: a span of zero should be impossible, and
            # "or bucket" would quietly rewrite it to a plausible number
            # instead of letting it be seen.
            "span": bucket if span is None else int(span),
        }
        # Whatever the caller selected after the eighth column, named in
        # the order it asked for them. Not every series has the same ones:
        # only the algorithm series has confirmations, because the pool
        # reports those per algorithm and never per channel, and a worker
        # point carrying one would be inventing a number.
        for offset, name in enumerate(extras):
            if len(row) > 8 + offset:
                point[name] = int(row[8 + offset] or 0)
        series.setdefault(key, []).append(point)
    return series


def _blocks(cursor, where="", params=(), limit=None, offset=0):
    """Blocks the resolver has had a verdict on, newest sighting first."""
    return [
        {"hash": block_hash, "algorithm": algorithm,
         "first_seen": int(first_seen), "updated": int(updated),
         "verdict": verdict,
         "height": None if height is None else int(height),
         "confirmations": None if confirmations is None else int(confirmations),
         # Null and not an empty string, so the page can say "nobody recorded
         # this" rather than printing a blank cell that reads as nobody.
         "worker": worker or None, "payout": payout or None}
        for (block_hash, algorithm, first_seen, updated, verdict, height,
             confirmations, worker, payout) in cursor.execute(
            "SELECT hash, algorithm, first_seen, updated, verdict,"
            " height, confirmations, worker, payout FROM blocks" + where +
            # Height breaks the tie, because a block's timestamp is set by
            # whoever found it and two in the same second are ordered by the
            # chain and not by a hash.
            " ORDER BY first_seen DESC, height DESC, hash LIMIT ? OFFSET ?",
            tuple(params) + (BLOCK_MAX_ROWS if limit is None else limit,
                             offset))
    ]


def node():
    """The node's (name, version) as last heard, or None. See _NODE."""
    return _NODE


def blocks(path=None, page=1, size=50, show="all"):
    """One page of the stored verdicts, newest first; page 1 is the newest.

    show is "chain" (in the chain or still waiting), "off" (lost its race or
    never reached the node) or "all". counts has all three, for the filter's
    labels. newest is the latest blocks in the chain whatever the page, so the
    page can celebrate a new one while it shows an older page.
    """
    path = HISTORY_DB if path is None else path
    if show not in ("chain", "off", "all"):
        show = "all"
    size = max(1, int(size))
    answer = {"blocks": [], "page": 1, "pages": 1, "size": size, "total": 0,
              "show": show, "counts": {"all": 0, "chain": 0, "off": 0},
              "newest": [], "retention_days": BLOCK_RETENTION_DAYS,
              "maturity": _MATURITY, "tip_height": _TIP_HEIGHT}
    if not path or not os.path.exists(path):
        return answer
    try:
        connection = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                                     timeout=5.0)
    except sqlite3.Error:
        return answer
    try:
        cursor = connection.cursor()
        marks = ", ".join("?" * len(OFF_CHAIN))
        every, off = cursor.execute(
            "SELECT COUNT(*), SUM(CASE WHEN verdict IN (%s) THEN 1 ELSE 0 END)"
            " FROM blocks" % marks, OFF_CHAIN).fetchone()
        counts = {"all": every, "off": off or 0, "chain": every - (off or 0)}
        total = counts[show]
        pages = max(1, -(-total // size))
        page = min(max(1, int(page)), pages)
        where, params = {
            "all": ("", ()),
            "chain": (" WHERE verdict NOT IN (%s)" % marks, OFF_CHAIN),
            "off": (" WHERE verdict IN (%s)" % marks, OFF_CHAIN),
        }[show]
        answer.update(
            blocks=_blocks(cursor, where, params, size, (page - 1) * size),
            page=page, pages=pages, total=total, counts=counts,
            newest=_blocks(cursor, " WHERE verdict = ?", (ONCHAIN,), 10))
    except sqlite3.Error as exc:
        print("web: blocks query failed: %s" % exc, flush=True)
    finally:
        connection.close()
    return answer


def found(since, path=None):
    """What the pool has found, per algorithm, out of the stored verdicts.

    `{algorithm: {"total": n, "recent": n, "last": {...} or None}}`, counting
    only blocks the resolver placed on the chain: a submission that lost its
    race is not a block anyone found, and one still pending is not one yet.

    "total" is as far back as this record goes and not since the chain
    began. The walk reads SCAN_BACK blocks on its first pass and the rows are
    pruned at BLOCK_RETENTION_DAYS, so a consumer that wants a figure with a
    defined meaning should read "recent", which covers exactly the window it
    asked for.

    None, not an empty mapping, when there is no record to read. A pool that
    has found nothing and a pool whose record cannot be opened are different
    facts, and the caller publishes them differently: the first is a zero and
    the second is a silence.
    """
    path = HISTORY_DB if path is None else path
    answer = {}
    if not path or not os.path.exists(path):
        return None
    try:
        connection = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                                     timeout=5.0)
    except sqlite3.Error:
        return None
    try:
        # One pass, and the bare columns beside MAX() are the newest row's
        # own: SQLite defines that for a single min or max aggregate, which
        # is why this is one query and not a second one per algorithm.
        for (algorithm, total, recent, stamp, block_hash,
             height) in connection.cursor().execute(
                "SELECT algorithm, COUNT(*),"
                " SUM(CASE WHEN first_seen >= ? THEN 1 ELSE 0 END),"
                " MAX(first_seen), hash, height"
                " FROM blocks WHERE verdict = ? GROUP BY algorithm",
                (int(since), ONCHAIN)):
            answer[algorithm] = {
                "total": int(total),
                "recent": int(recent or 0),
                "last": {"hash": block_hash, "time": int(stamp),
                         "height": None if height is None else int(height)},
            }
    except sqlite3.Error as exc:
        print("web: block counts failed: %s" % exc, flush=True)
    finally:
        connection.close()
    return answer


def _mature(height, confirmations, tip, maturity):
    """Whether an on-chain block is deep enough for its coinbase to be spent.

    The same arithmetic the page does, and deliberately the same one: the
    depth from the tip where the tip is known, and the stored confirmations
    where it is not, because the resolver stops asking about a row once it
    settles and the number it stopped at is a floor rather than a reading.
    What it settled at is the maturity depth, so that floor answers this
    question even though it is too stale to print.

    False when the maturity depth is not known, which is every call before
    the first sample of a deployment and every call made while the resolver
    has never once been reachable. That is a claim this cannot support rather
    than one worth guessing at, and the direction matters: a mature block
    listed as pending for one sampling interval corrects itself, and an
    immature one listed as spendable is the error a reader acts on.
    """
    if not maturity:
        return False
    depth = tip - height + 1 if tip and height else confirmations
    return depth is not None and depth >= maturity


def listed(limit, path=None, tip=None, maturity=None):
    """The blocks a pool listing asks for, per algorithm, newest first.

    `{algorithm: {"pending": [...], "confirmed": [...]}}`, each entry
    `{"time": seconds, "height": n or None}`.

    "confirmed" is a block that has matured, and not merely one the chain
    took. A listing reader takes the word for the reward being there to
    spend, and on this chain a coinbase is not spendable until it is a
    hundred deep, so a block accepted a minute ago belongs with the ones
    that have no verdict yet. The two kinds of pending are different facts,
    and the page tells them apart, but neither of them is money anybody can
    spend and this format has one list for them.

    `tip` and `maturity` default to what the sampler last learned from the
    resolver, which is where every other depth on this service comes from:
    the maturity depth is the resolver's own settling threshold rather than a
    number configured here, because two copies of it are two numbers that can
    disagree about somebody's reward.

    A block that lost its race is in neither list. It is not pending, because
    there is an answer, and it is not found, because somebody else found that
    height.

    Both lists are capped at `limit` per algorithm. The format caps only the
    confirmed one, but pending now holds the newest blocks rather than only
    the unresolved ones, and a block stays unresolved for as long as the
    resolver is down, so an uncapped pending list is one outage away from
    holding every block found during it.

    None when there is no record to read, for the reason found() gives.
    """
    path = HISTORY_DB if path is None else path
    tip = _TIP_HEIGHT if tip is None else tip
    maturity = _MATURITY if maturity is None else maturity
    if not path or not os.path.exists(path):
        return None
    try:
        connection = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                                     timeout=5.0)
    except sqlite3.Error:
        return None
    answer = {}
    try:
        # One ordered pass, discarding what is past the cap, which is the same
        # scan found() does. Rows the cap drops are read and thrown away; with
        # a table this size that costs less than the four indexed queries it
        # would take to avoid, and if the table ever grows enough to matter
        # then found() has the same problem in the same place.
        for (algorithm, verdict, stamp, height,
             confirmations) in connection.cursor().execute(
                "SELECT algorithm, verdict, first_seen, height, confirmations"
                " FROM blocks"
                " WHERE verdict IN (?, ?, ?)"
                # Height breaks the tie, as in _blocks: two blocks in the
                # same second are ordered by the chain, not by a hash.
                " ORDER BY first_seen DESC, height DESC, hash",
                (ONCHAIN,) + UNRESOLVED):
            lists = answer.setdefault(
                algorithm, {"pending": [], "confirmed": []})
            which = ("confirmed"
                     if verdict == ONCHAIN
                     and _mature(height, confirmations, tip, maturity)
                     else "pending")
            if len(lists[which]) >= limit:
                continue
            lists[which].append({
                "time": int(stamp),
                "height": None if height is None else int(height),
            })
    except sqlite3.Error as exc:
        print("web: block list failed: %s" % exc, flush=True)
    finally:
        connection.close()
    return answer


def query(hours=24.0, worker=None, max_points=None, path=None):
    """The recorded history, bucketed, ready to serialise.

    Returns the algorithm series always, the labels seen in the window, and
    one worker's series when asked for. Never raises: a missing or unreadable
    database is an empty history rather than an error page.
    """
    path = HISTORY_DB if path is None else path
    max_points = HISTORY_MAX_POINTS if max_points is None else max(1, max_points)
    hours = min(max(0.0, float(hours)), max(1.0, HISTORY_RETENTION_DAYS * 24.0))
    bucket = _bucket(hours, max_points)
    since = int(time.time() - hours * 3600.0)
    answer = {
        "interval_seconds": HISTORY_INTERVAL,
        "retention_days": HISTORY_RETENTION_DAYS,
        "bucket_seconds": bucket,
        "since": since,
        "hours": hours,
        "algorithms": {},
        "workers": [],
        # Not windowed by "hours", and deliberately. Asking for an hour of
        # charts should still show the last block found, whenever that was.
        "blocks": [],
    }
    if not path or not os.path.exists(path):
        return answer
    try:
        # Read-only, so a mistake in a query here can never damage the record
        # and the sampler stays the only writer.
        connection = sqlite3.connect("file:%s?mode=ro" % path, uri=True,
                                     timeout=5.0)
    except sqlite3.Error:
        return answer
    try:
        cursor = connection.cursor()
        answer["algorithms"] = _series(cursor, (
            "SELECT algorithm, (ts / ?) * ?, SUM(accepted), SUM(rejected),"
            " SUM(blocks),"
            # The work done inside the bucket over the time it covers, which
            # is a hashrate and nothing else. A bucket of rows written before
            # the hashes column existed sums to zero, and falls back to the
            # pool's own running mean, which is what those rows do carry.
            " CASE WHEN SUM(hashes) > 0 AND SUM(span) > 0"
            "      THEN SUM(hashes) / SUM(span) ELSE AVG(hashrate) END,"
            " MAX(channels), SUM(span),"
            " SUM(confirmed), SUM(desync)"
            " FROM algo_samples WHERE ts >= ?"
            " GROUP BY algorithm, ts / ? ORDER BY algorithm, 2"
        ), (bucket, bucket, since, bucket), bucket,
            extras=("confirmed", "desync"))
        answer["blocks"] = _blocks(cursor)
        # Every block a label has found, over the whole record and not the
        # window the charts are drawing.
        #
        # The pool counts blocks per channel, and a channel is one connection.
        # A miner that reconnects gets a new channel starting at zero, so the
        # pool's per-channel figure is the current connection's share of a
        # worker's blocks and was being read as the worker's total: a rig on
        # its forty-sixth channel showed four of the twelve it had found, and
        # showed six an hour earlier, which looks like a count going
        # backwards. These differences are what survives a reconnect, because
        # _advance() reads a counter that went backwards as a reset and takes
        # the new value whole.
        #
        # Unwindowed for the same reason the blocks list is: asking for an
        # hour of charts should not retire a block found yesterday. Still
        # bounded by what the sampler has kept, so it is a total over the
        # retention rather than over all time, which is the strongest claim
        # this record supports.
        found = _found(cursor)
        answer["workers"] = [
            {"algorithm": algorithm, "worker": label, "payout": payout,
             "channels": int(channels),
             "blocks": found(algorithm, label, payout)}
            for algorithm, label, payout, channels in cursor.execute(
                "SELECT algorithm, worker, payout, MAX(channels)"
                " FROM worker_samples WHERE ts >= ?"
                " GROUP BY algorithm, worker, payout"
                " ORDER BY algorithm, worker, payout", (since,))
        ]
        if worker is not None:
            answer["worker"] = worker
            answer["worker_series"] = _series(cursor, (
                "SELECT algorithm, (ts / ?) * ?, SUM(accepted), SUM(rejected),"
                " SUM(blocks),"
                " CASE WHEN SUM(hashes) > 0 AND SUM(span) > 0"
                "      THEN SUM(hashes) / SUM(span) ELSE AVG(hashrate) END,"
                " MAX(channels), SUM(span),"
                " SUM(desync)"
                " FROM worker_samples WHERE ts >= ? AND worker = ?"
                " GROUP BY algorithm, ts / ? ORDER BY algorithm, 2"
            ), (bucket, bucket, since, worker, bucket), bucket,
                extras=("desync",))
    except sqlite3.Error as exc:
        print("web: history query failed: %s" % exc, flush=True)
    finally:
        connection.close()
    return answer
