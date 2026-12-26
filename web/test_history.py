#!/usr/bin/env python3
"""Checks the sampler's differencing, which is where the sharp edges are.

Nothing here needs a pool, a node or a network: the payloads are shaped by
hand, and the clock is passed in, so a pool restart and a week of retention
both happen in a few microseconds and in the right order every time.

Run it on the host, or inside the container against the deployed copy, which
needs no mount because history.py is already in the image:

    python3 web/test_history.py
    docker compose exec -T web python3 - < web/test_history.py

scripts/verify.sh runs the second form. The cases that earn their keep are
the four ways a counter can go backwards or stand still - a pool restart, a
miner reconnecting, a miner leaving, and an unreachable pool - because every
one of them is a difference that reads as negative or as a collapse in
hashrate if it is taken literally, and none of them is convenient to stage
against a live stack.
"""

import os
import sys
import tempfile
import time

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    # Piped in as stdin, which is how it runs inside the container: there is
    # no __file__, and the working directory is where history.py lives.
    HERE = os.getcwd()
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "web"))

import history  # noqa: E402

FAILED = []


def check(name, got, want):
    if got == want:
        print("ok   %s" % name)
    else:
        FAILED.append("%s\n       got  %r\n       want %r" % (name, got, want))
        print("FAIL %s" % name)


def stats(uptime, channels, blocks=0, algorithm="x16rt", confirmed=0):
    """A payload shaped like the pool's."""
    return {
        "uptime_seconds": uptime,
        "algorithms": [{
            "algorithm": algorithm,
            "upstream_connected": True,
            "blocks_submitted": blocks,
            "blocks_confirmed": confirmed,
            "unconfirmed": [],
            "channels": [dict(c) for c in channels],
        }],
    }


def verdicts(*rows):
    """A payload shaped like the resolver's."""
    return {"generated": 0, "polled_at": 0, "pool_reachable": True,
            "blocks": [dict(r) for r in rows]}


def block(n, verdict="pending", first_seen=1000, algorithm="x16rt",
          height=None, confirmations=None, worker=None, payout=None):
    return {"hash": "%064x" % n, "algorithm": algorithm,
            "first_seen": first_seen, "verdict": verdict, "height": height,
            "confirmations": confirmations, "worker": worker,
            "payout": payout}


def target(hashes_per_share):
    """A share target whose shares are worth that many hashes.

    Little-endian hex, the way the pool prints one. Exact for a power of
    two, which is what the cases below use.
    """
    value = ((1 << 256) // int(hashes_per_share)) - 1
    return value.to_bytes(32, "little").hex()


def channel(worker, accepted, rejected=0, blocks=0, hashrate=0.0, connected=0,
            desync=None, cid=1, share_target=None, payout="avn1aaaa"):
    row = {"id": cid, "worker": worker, "accepted": accepted,
           "rejected": rejected, "blocks_submitted": blocks,
           "estimated_hashrate": hashrate, "connected_seconds": connected,
           "payout_prefix": payout}
    # Left out by default for the same reason as desync: a pool that does
    # not report it is a case the sampler has to survive, and most of the
    # cases below are about the share counters rather than the work.
    if share_target is not None:
        row["share_target"] = share_target
    # Left out entirely by default, which is what a pool older than 712d8d8
    # sends and the case the sampler has to survive.
    if desync is not None:
        row["desync"] = desync
    return row


WORK = tempfile.mkdtemp()


def fresh(name):
    sampler = history.History(path=os.path.join(WORK, name), interval=15,
                              retention_days=7)
    return sampler, sampler.open()


# -- the ordinary case ------------------------------------------------------

h, conn = fresh("plain.sqlite3")

a, w = h.sample(conn, stats(100, [channel("w1", 50, hashrate=1000.0,
                                          connected=100)], blocks=3),
                now=1000)
check("the first sample claims nothing", (a, w), ([], []))

a, w = h.sample(conn, stats(115, [channel("w1", 60, hashrate=1100.0,
                                          connected=115)], blocks=3),
                now=1015)
check("the difference is the difference", w[0][3], 10)
check("the span is the interval", w[0][8], 15)
check("an algorithm's shares come from its workers' differences", a[0][2], 10)
check("a block counter that did not move reports zero", a[0][4], 0)
check("hashrate is stored as the gauge it is", a[0][5], 1100.0)

# A sampler on a timer does not fire on the second, and the span is what
# every rate on the page is divided by. Truncating a 14.98 second interval
# to 14 drew every rate 7% high.

h1b, conn1b = fresh("fractional.sqlite3")
h1b.sample(conn1b, stats(100, [channel("w1", 50)]), now=1000.0)
_, w = h1b.sample(conn1b, stats(115, [channel("w1", 60)]), now=1014.98)
check("a span is rounded to the interval, not truncated below it",
      w[0][8], 15)
_, w = h1b.sample(conn1b, stats(130, [channel("w1", 70)]), now=1029.2)
check("and rounded down when that is nearer", w[0][8], 14)


# -- the pool restarted -----------------------------------------------------

a, w = h.sample(conn, stats(4, [channel("w1", 2, hashrate=900.0,
                                        connected=4)], blocks=0), now=1030)
check("a restart does not produce a negative difference", w[0][3] >= 0, True)
check("after a restart the new value is the difference", w[0][3], 2)
check("after a restart the span is how long it has been up", w[0][8], 4)
check("a block counter back at zero reports zero, not minus three",
      a[0][4], 0)

# -- a miner reconnected, while the pool stayed up --------------------------

h2, conn2 = fresh("reconnect.sqlite3")
h2.sample(conn2, stats(500, [channel("w1", 400, connected=500)]), now=2000)
a, w = h2.sample(conn2, stats(515, [channel("w1", 7, connected=7)]), now=2015)
check("a reconnect does not produce a negative difference", w[0][3] >= 0, True)
check("after a reconnect the new value is the difference", w[0][3], 7)
check("after a reconnect the span is the channel's connected time",
      w[0][8], 7)

# -- the pool was unreachable -----------------------------------------------

a, w = h2.sample(conn2, None, now=2030)
check("an unreachable pool writes no row", (a, w), ([], []))
a, w = h2.sample(conn2, stats(575, [channel("w1", 27, connected=67)]),
                 now=2075)
check("the span after a gap covers the whole gap", w[0][8], 60)
check("the difference after a gap covers the whole gap", w[0][3], 20)

# -- two machines claiming one label ---------------------------------------

h3, conn3 = fresh("shared.sqlite3")
h3.sample(conn3, stats(60, [channel("w1", 10, hashrate=100.0, connected=60),
                            channel("w1", 20, hashrate=200.0, connected=60)]),
          now=3000)
a, w = h3.sample(conn3, stats(75, [channel("w1", 15, hashrate=100.0,
                                           connected=75),
                                   channel("w1", 30, hashrate=200.0,
                                           connected=75)]), now=3015)
check("one label is one series", len(w), 1)
check("one label sums its channels' shares", w[0][3], 15)
check("the row records how many channels that was", w[0][7], 2)

# -- a miner left -----------------------------------------------------------

a, w = h3.sample(conn3, stats(90, [channel("w1", 15, hashrate=100.0,
                                           connected=90)]), now=3030)
check("a departure does not produce a negative difference",
      w[0][3] >= 0, True)
check("nor does it make an algorithm's shares negative", a[0][2] >= 0, True)

# -- a bare address, which has no worker label -----------------------------

h4, conn4 = fresh("bare.sqlite3")
h4.sample(conn4, stats(60, [channel("", 10, connected=60)]), now=4000)
a, w = h4.sample(conn4, stats(75, [channel("", 18, connected=75)]), now=4015)
check("an empty label is a series of its own, not a sentinel",
      (w[0][2], w[0][3]), ("", 8))

# -- retention --------------------------------------------------------------

h5, conn5 = fresh("retention.sqlite3")
NOW = 1000000.0
OLD = NOW - 8 * 86400
# A write prunes at most hourly, so the clock is held still long enough to
# watch the row land, then moved past the window to watch a write drop it.
h5._pruned_at = OLD
h5.sample(conn5, stats(60, [channel("w1", 1, connected=60)]), now=OLD)
h5.sample(conn5, stats(120, [channel("w1", 2, connected=120)]), now=OLD + 15)
check("the old sample landed",
      conn5.execute("SELECT ts FROM worker_samples").fetchall(),
      [(int(OLD + 15),)])
h5.sample(conn5, stats(180, [channel("w1", 3, connected=180)]), now=NOW)
check("a write past the window prunes what fell out of it",
      conn5.execute("SELECT ts FROM worker_samples ORDER BY ts").fetchall(),
      [(int(NOW),)])

h5b, conn5b = fresh("forever.sqlite3")
h5b.retention_days = 0
h5b.sample(conn5b, stats(60, [channel("w1", 1, connected=60)]), now=OLD)
h5b.sample(conn5b, stats(120, [channel("w1", 2, connected=120)]), now=OLD + 15)
h5b.sample(conn5b, stats(180, [channel("w1", 3, connected=180)]), now=NOW)
check("a retention of zero keeps everything",
      conn5b.execute("SELECT COUNT(*) FROM worker_samples").fetchone()[0], 2)

# -- bucketing and reading --------------------------------------------------

check("a bucket is never finer than the sampling interval",
      history._bucket(0.001, 480), 15)
check("a bucket grows with the window", history._bucket(168, 480), 1260)

check("a database that is not there is an empty history, not an error",
      history.query(hours=1, path=os.path.join(WORK, "absent.sqlite3"))
      ["algorithms"], {})

h6, conn6 = fresh("read.sqlite3")
BASE = time.time() - 300
h6.sample(conn6, stats(100, [channel("w1", 0, hashrate=500.0,
                                     connected=100)]), now=BASE)
for step in range(1, 6):
    h6.sample(conn6, stats(100 + 15 * step,
                           [channel("w1", 10 * step, hashrate=500.0,
                                    connected=100 + 15 * step)]),
              now=BASE + 15 * step)
got = history.query(hours=1, worker="w1",
                    path=os.path.join(WORK, "read.sqlite3"))
check("the query returns the algorithm series",
      "x16rt" in got["algorithms"], True)
check("a bucket sums the differences",
      sum(p["accepted"] for p in got["algorithms"]["x16rt"]), 50)
check("a bucket averages the gauge",
      got["algorithms"]["x16rt"][0]["hashrate"], 500.0)
check("the query lists the labels it has seen",
      [row["worker"] for row in got["workers"]], ["w1"])
check("the query returns one worker's series when asked",
      sum(p["accepted"] for p in got["worker_series"]["x16rt"]), 50)

# A regression. These rows cannot be produced by the sampler, which is the
# point: scripts/verify.sh asserts that nothing negative and no zero span is
# ever served, and a reader that quietly rounded them into something
# plausible would make that assertion unfalsifiable. "span or bucket" did
# exactly that, because zero is falsy.
h7, conn7 = fresh("impossible.sqlite3")
STAMP = int(time.time())
conn7.executemany(
    "REPLACE INTO algo_samples (ts, algorithm, accepted, rejected, blocks,"
    " hashrate, channels, span) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
    [(STAMP - 30, "x16rt", 5, 0, 0, 100.0, 1, 15),
     (STAMP - 15, "x16rt", -7, 0, 0, 100.0, 1, 15),
     (STAMP, "x16rt", 3, 0, 0, 100.0, 1, 0)])
conn7.commit()
served = [p for rows in history.query(
    hours=1, path=os.path.join(WORK, "impossible.sqlite3"))
    ["algorithms"].values() for p in rows]
check("a negative difference is served as it is, not hidden",
      sorted(p["accepted"] for p in served), [-7, 3, 5])
check("a zero span is served as zero, not as the bucket size",
      sorted(p["span"] for p in served), [0, 15, 15])

# -- the confirmed counter --------------------------------------------------
#
# The pool reports what it forwarded and what it later saw as the tip, and
# both start again at zero when it restarts, so neither survives anywhere but
# here. The gap between them is what the resolver explains, and a gap nobody
# recorded cannot be explained after the fact.

h6, conn6 = fresh("confirmed.sqlite3")
# The real clock here, unlike everywhere above, because query() windows on it.
NOW6 = time.time()
h6.sample(conn6, stats(100, [channel("w1", 10)], blocks=2, confirmed=1),
          now=NOW6 - 30)
a, _ = h6.sample(conn6, stats(115, [channel("w1", 10)], blocks=3, confirmed=2),
                 now=NOW6 - 15)
check("a confirmation is differenced like a submission", a[0][8], 1)
a, _ = h6.sample(conn6, stats(5, [channel("w1", 1)], blocks=0, confirmed=0),
                 now=NOW6)
check("a restart does not make confirmations negative", a[0][8], 0)
served = history.query(hours=1.0, path=h6.path)["algorithms"]["x16rt"]
check("the series carries confirmations",
      sum(point["confirmed"] for point in served), 1)
check("a worker point does not, because the pool does not report it",
      "confirmed" in history.query(hours=1.0, worker="w1", path=h6.path)
      ["worker_series"]["x16rt"][0], False)

# A database written before that column existed is migrated, not discarded.
import sqlite3 as _sqlite3  # noqa: E402

old_path = os.path.join(WORK, "old.sqlite3")
old = _sqlite3.connect(old_path)
old.executescript("""
CREATE TABLE algo_samples (
    ts INTEGER NOT NULL, algorithm TEXT NOT NULL, accepted INTEGER NOT NULL,
    rejected INTEGER NOT NULL, blocks INTEGER NOT NULL, hashrate REAL NOT NULL,
    channels INTEGER NOT NULL, span INTEGER NOT NULL);
INSERT INTO algo_samples VALUES (4000, 'x16rt', 7, 0, 1, 500.0, 1, 15);
""")
old.commit()
old.close()
migrated = history.History(path=old_path, interval=15, retention_days=7).open()
check("an older database gains the column",
      "confirmed" in {row[1] for row in
                      migrated.execute("PRAGMA table_info(algo_samples)")},
      True)
check("and keeps the week it already recorded",
      migrated.execute("SELECT accepted FROM algo_samples").fetchone()[0], 7)
migrated.close()

# And the same for the blocks table, where the stakes are higher: a sample is
# one point on a chart and a block is what the stack is for.
blocks_path = os.path.join(WORK, "oldblocks.sqlite3")
old = _sqlite3.connect(blocks_path)
old.executescript("""
CREATE TABLE blocks (
    hash TEXT NOT NULL PRIMARY KEY, algorithm TEXT NOT NULL,
    first_seen INTEGER NOT NULL, updated INTEGER NOT NULL,
    verdict TEXT NOT NULL, height INTEGER, confirmations INTEGER);
INSERT INTO blocks VALUES ('%064x', 'x16rt', 500, 500, 'onchain', 4000, 50);
""" % 77)
old.commit()
old.close()
migrated = history.History(path=blocks_path, interval=15, retention_days=7)
connection = migrated.open()
columns = {row[1] for row in connection.execute("PRAGMA table_info(blocks)")}
check("an older blocks table gains both columns",
      ("worker" in columns, "payout" in columns), (True, True))
check("and the blocks already in it are still there",
      len(history.query(path=blocks_path)["blocks"]), 1)
check("with nothing claimed about who found them",
      history.query(path=blocks_path)["blocks"][0]["worker"], None)

# The point of migrating rather than recreating: the row that was already
# there can still be attributed later, if the pool is still saying so.
migrated.record_blocks(connection,
                       verdicts(block(77, "onchain", first_seen=500,
                                      height=4000, confirmations=60,
                                      worker="rig-z", payout="RXp2d4zz")),
                       now=900)
check("and a row from before the column can still be told whose it was",
      history.query(path=blocks_path)["blocks"][0]["worker"], "rig-z")
connection.close()


# -- shares the pool refused without blaming anyone -------------------------
#
# A submission against a job the channel no longer holds is refused with
# invalid-job-id, and the pool deliberately does not count it as invalid:
# work is reissued instead, because a miner that was one job behind has done
# nothing wrong. It is counted separately as desync, and until the pool
# published that number a miner who watched a refusal happen saw rejected: 0
# and nothing anywhere to explain it.

h7, conn7 = fresh("desync.sqlite3")
NOW7 = time.time()
h7.sample(conn7, stats(100, [channel("w1", 10, desync=0)]), now=NOW7 - 30)
a, w = h7.sample(conn7, stats(115, [channel("w1", 12, desync=2)]),
                 now=NOW7 - 15)
check("a stale submission is differenced like any other counter", w[0][9], 2)
check("and it is not counted as a rejection", w[0][4], 0)
check("the algorithm sums its workers' stale submissions", a[0][9], 2)
served = history.query(hours=1.0, path=h7.path)
check("the series carries it",
      sum(p["desync"] for p in served["algorithms"]["x16rt"]), 2)
check("and so does a worker's own series",
      sum(p["desync"] for p in
          history.query(hours=1.0, worker="w1", path=h7.path)
          ["worker_series"]["x16rt"]), 2)

# A pool that does not report the number at all. Zero, and nothing breaks:
# the field was added to /stats in avian-sv2 712d8d8 and an older pool is a
# perfectly good pool.
h8, conn8 = fresh("no-desync.sqlite3")
h8.sample(conn8, stats(100, [channel("w1", 10)]), now=1000)
a, w = h8.sample(conn8, stats(115, [channel("w1", 20)]), now=1015)
check("a pool that does not report it reports zero", w[0][9], 0)
check("and its shares are still counted", w[0][3], 10)

# Both sample tables gain the column, because both carry the counter.
older_path = os.path.join(WORK, "older.sqlite3")
older = _sqlite3.connect(older_path)
older.executescript("""
CREATE TABLE algo_samples (
    ts INTEGER NOT NULL, algorithm TEXT NOT NULL, accepted INTEGER NOT NULL,
    rejected INTEGER NOT NULL, blocks INTEGER NOT NULL, hashrate REAL NOT NULL,
    channels INTEGER NOT NULL, span INTEGER NOT NULL);
CREATE TABLE worker_samples (
    ts INTEGER NOT NULL, algorithm TEXT NOT NULL, worker TEXT NOT NULL,
    accepted INTEGER NOT NULL, rejected INTEGER NOT NULL,
    blocks INTEGER NOT NULL, hashrate REAL NOT NULL, channels INTEGER NOT NULL,
    span INTEGER NOT NULL);
INSERT INTO worker_samples VALUES (4000, 'x16rt', 'w1', 7, 0, 1, 500.0, 1, 15);
""")
older.commit()
older.close()
moved = history.History(path=older_path, interval=15, retention_days=7).open()
for table in ("algo_samples", "worker_samples"):
    columns = {row[1] for row in
               moved.execute("PRAGMA table_info(%s)" % table)}
    check("an older %s gains the column" % table, "desync" in columns, True)
    check("and the hashes column too" % (), "hashes" in columns, True)
check("and the samples it already had are still there",
      moved.execute("SELECT accepted FROM worker_samples").fetchone()[0], 7)
moved.close()


# -- the hashrate, which is not the pool's own figure -----------------------
#
# The pool divides a channel's whole accepted count by how long it has been
# connected, which is a running mean: after a day its denominator is a day,
# and an hour at twice the speed moves it by a twentieth. Charted, that is a
# flat line whatever the miner does. What these check is the other number,
# the work actually done inside one interval, which is what the chart wants.

check("a share target says what a share is worth",
      history._hashes_per_share(target(65536)), 65536.0)
check("and an unreadable one is worth nothing rather than a guess",
      (history._hashes_per_share(None), history._hashes_per_share("beef"),
       history._hashes_per_share("zz" * 32)), (0.0, 0.0, 0.0))

h11, conn11 = fresh("work.sqlite3")
NOW11 = time.time()
# Connected for an hour already, so the pool's own gauge is an hour's mean
# and nothing this interval does will move it.
h11.sample(conn11, stats(3600, [channel("w1", 1000, hashrate=1.0,
                                        connected=3600,
                                        share_target=target(65536))]),
           now=NOW11 - 30)
a, w = h11.sample(conn11, stats(3615, [channel("w1", 1030, hashrate=1.0,
                                               connected=3615,
                                               share_target=target(65536))]),
                  now=NOW11 - 15)
check("the work is the shares gained times what one is worth",
      w[0][10], 30 * 65536.0)
check("and the algorithm sums its workers' work", a[0][10], 30 * 65536.0)
check("the gauge is still stored beside it", a[0][5], 1.0)

series = history.query(hours=1, path=h11.path)["algorithms"]["x16rt"]
check("the chart divides that work by the span it covers",
      series[-1]["hashrate"], round(30 * 65536.0 / 15, 3))

# A channel nobody has seen before has been earning since before this
# service started. Charging a bucket for all of it draws a spike that never
# happened, so its first sighting claims nothing.
h12, conn12 = fresh("firstwork.sqlite3")
a, w = h12.sample(conn12, stats(3600, [channel("w1", 9000, connected=3600,
                                               share_target=target(1024))]),
                  now=2000)
check("a channel's first sighting claims no work", (a, w), ([], []))
a, w = h12.sample(conn12, stats(3615, [channel("w1", 9010, connected=3615,
                                               share_target=target(1024))]),
                  now=2015)
check("and the next sample charges only what it gained",
      w[0][10], 10 * 1024.0)

# Two channels behind one worker label, aimed a thousand apart. A mean share
# would belong to neither of them.
h13, conn13 = fresh("twochannels.sqlite3")
pair = lambda a1, a2: [  # noqa: E731
    channel("w1", a1, cid=1, share_target=target(1024)),
    channel("w1", a2, cid=2, share_target=target(1048576)),
]
h13.sample(conn13, stats(3600, pair(500, 500)), now=3000)
a, w = h13.sample(conn13, stats(3615, pair(510, 502)), now=3015)
check("each channel's shares are worth its own target",
      w[0][10], 10 * 1024.0 + 2 * 1048576.0)

# A reconnecting channel keeps its id and starts counting again. The new
# value is the work, not a negative number.
h14, conn14 = fresh("reconnect-work.sqlite3")
h14.sample(conn14, stats(3600, [channel("w1", 800, connected=3600,
                                        share_target=target(2048))]),
           now=4000)
a, w = h14.sample(conn14, stats(3615, [channel("w1", 5, connected=5,
                                               share_target=target(2048))]),
                  now=4015)
check("a reconnect charges the new count, not a negative",
      w[0][10], 5 * 2048.0)

# A pool too old to report a target says nothing about what a share cost.
# Zero work is the honest answer, and the query falls back to the gauge
# rather than drawing a floor.
h15, conn15 = fresh("notarget.sqlite3")
NOW15 = time.time()
h15.sample(conn15, stats(3600, [channel("w1", 100, hashrate=777.0,
                                        connected=3600)]), now=NOW15 - 30)
a, w = h15.sample(conn15, stats(3615, [channel("w1", 130, hashrate=777.0,
                                               connected=3615)]),
                  now=NOW15 - 15)
check("no target reported is no work claimed", a[0][10], 0.0)
series = history.query(hours=1, path=h15.path)["algorithms"]["x16rt"]
check("and the chart falls back to the pool's own figure",
      series[-1]["hashrate"], 777.0)


# -- the resolver's verdicts ------------------------------------------------
#
# The pool holds sixteen hashes and drops the oldest, and the resolver holds a
# bounded cache in memory. This table is the only durable copy, so the rules
# about what may overwrite what are the whole point of it.

h7, conn7 = fresh("blocks.sqlite3")
h7.record_blocks(conn7, verdicts(block(1)), now=6000)
stored = history.query(path=h7.path)["blocks"]
check("a listed hash is recorded before anything is known about it",
      (len(stored), stored[0]["verdict"]), (1, "pending"))

h7.record_blocks(conn7, verdicts(block(1, "lost", confirmations=-1)), now=6100)
stored = history.query(path=h7.path)["blocks"]
check("a verdict replaces the absence of one",
      (stored[0]["verdict"], stored[0]["confirmations"]), ("lost", -1))
check("and it is still one row", len(stored), 1)

# A resolver that restarts meets every still-listed hash again, and its first
# answer about one is "pending". That must not undo the verdict.
h7.record_blocks(conn7, verdicts(block(1, "pending", first_seen=9999)),
                 now=6200)
stored = history.query(path=h7.path)["blocks"]
check("a verdict never goes back to pending", stored[0]["verdict"], "lost")
check("nor does the first sighting move forward",
      stored[0]["first_seen"], 1000)
check("and the confirmations behind the verdict are kept",
      stored[0]["confirmations"], -1)

h7.record_blocks(conn7, verdicts(block(2, "onchain", first_seen=6300,
                                       height=4100, confirmations=2)),
                 now=6300)
h7.record_blocks(conn7, verdicts(block(2, "onchain", first_seen=6300,
                                       confirmations=7)), now=6400)
stored = {b["hash"]: b for b in history.query(path=h7.path)["blocks"]}
check("a height is kept when a later answer leaves it out",
      stored["%064x" % 2]["height"], 4100)
check("and the confirmations are the latest",
      stored["%064x" % 2]["confirmations"], 7)

h7.record_blocks(conn7, {"blocks": [{"hash": "nonsense", "verdict": "onchain"},
                                    {"hash": None}, "not even a row"]},
                 now=6500)
check("what is not a block hash is not stored",
      len(history.query(path=h7.path)["blocks"]), 2)

check("no resolver is not an error, it is an empty table",
      h7.record_blocks(conn7, None, now=6600), [])
# charts should still show the last block found, whenever that was.
served = history.query(hours=1.0, path=h7.path)
check("a block older than the window is still listed",
      len(served["blocks"]), 2)
check("newest first", served["blocks"][0]["hash"], "%064x" % 2)

# -- which node it was ------------------------------------------------------
#
# Kept from the same payload, so the page can print it without a request of
# its own. Replaced only by an answer, like the tip height beside it.

check("nothing is known about the node until the resolver says",
      history.node(), None)
h7.record_blocks(conn7, dict(verdicts(), network={
    "node": {"name": "Avian", "version": "5.0.6"}}), now=6610)
check("what the resolver read off the node is kept",
      history.node(), ("Avian", "5.0.6"))
h7.record_blocks(conn7, dict(verdicts(), network={"node": None}), now=6620)
check("a reading without it leaves the last one standing",
      history.node(), ("Avian", "5.0.6"))
h7.record_blocks(conn7, dict(verdicts(), network="not an object"), now=6630)
check("and so does a payload that is not shaped like one",
      history.node(), ("Avian", "5.0.6"))

# -- who found it -----------------------------------------------------------
#
# This is the record and the two services above it are caches. The pool holds
# a few dozen blocks and forgets them when it restarts, the resolver holds
# what it has been told since it started, and neither will still be able to
# answer in a month. This will.

h7.record_blocks(conn7, verdicts(block(3, "onchain", first_seen=6700,
                                       height=4200, confirmations=1,
                                       worker="rig-a", payout="RXp2d4ab")),
                 now=6700)
stored = {b["hash"]: b for b in history.query(path=h7.path)["blocks"]}
check("the worker that found a block is stored with it",
      stored["%064x" % 3]["worker"], "rig-a")
check("and the address it paid", stored["%064x" % 3]["payout"], "RXp2d4ab")

# A pool restart empties its list, so the resolver stops being told, so the
# payload stops carrying it. That is a silence and not a correction.
h7.record_blocks(conn7, verdicts(block(3, "onchain", first_seen=6700,
                                       height=4200, confirmations=9)),
                 now=6800)
stored = {b["hash"]: b for b in history.query(path=h7.path)["blocks"]}
check("a later answer that says nothing does not unsay it",
      (stored["%064x" % 3]["worker"], stored["%064x" % 3]["payout"]),
      ("rig-a", "RXp2d4ab"))
check("and the rest of the row still moves",
      stored["%064x" % 3]["confirmations"], 9)

check("a block nothing attributed says so, rather than saying nobody",
      (stored["%064x" % 1]["worker"], stored["%064x" % 1]["payout"]),
      (None, None))

# An empty string is what a pool with no answer sends, and it is not an
# answer: stored as nothing, so the page can tell the two apart.
h7.record_blocks(conn7, verdicts(block(4, "onchain", first_seen=6900,
                                       worker="", payout="  ")), now=6900)
stored = {b["hash"]: b for b in history.query(path=h7.path)["blocks"]}
check("an empty attribution is stored as none at all",
      (stored["%064x" % 4]["worker"], stored["%064x" % 4]["payout"]),
      (None, None))

# The blocks list is not windowed by the chart's window: asking for an hour of

h7.block_retention_days = 1
h7.prune(conn7, now=6300 + 2 * 86400)
check("blocks are pruned on their own retention, when it is set",
      len(history.query(path=h7.path)["blocks"]), 0)


# -- counting what was found ------------------------------------------------
#
# The table the page reads is capped at fifty rows, so an aggregator asking
# how many blocks this pool found in a day cannot be answered by counting
# them: on this chain fifty rows is a few hours. These are the counts, and
# they are the figure an outside reader is given.

h8, conn8 = fresh("found.sqlite3")
DAY = 86400
h8.record_blocks(conn8, verdicts(
    block(10, "onchain", first_seen=1000, height=10),
    block(11, "onchain", first_seen=1000 + DAY, height=11),
    block(12, "onchain", first_seen=1000 + 2 * DAY, height=12),
    # A race lost and a submission still in the air. Neither is a block
    # anyone found, and counting them would overstate what this pool pays.
    block(13, "lost", first_seen=1000 + 2 * DAY, confirmations=-1),
    block(14, "pending", first_seen=1000 + 2 * DAY),
    # The other algorithm, which has to be counted apart: a pool page shows
    # one line per algorithm and they do not share a difficulty.
    block(20, "onchain", first_seen=1000 + 2 * DAY, height=20,
          algorithm="minotaurx"),
), now=1000 + 2 * DAY)

counted = history.found(1000 + DAY + 1, path=h8.path)
check("only the blocks on the chain are counted",
      counted["x16rt"]["total"], 3)
check("the window counts what fell inside it",
      counted["x16rt"]["recent"], 1)
check("each algorithm is counted on its own",
      counted["minotaurx"]["total"], 1)
check("and the newest block of each is the one reported",
      (counted["x16rt"]["last"]["height"],
       counted["minotaurx"]["last"]["height"]), (12, 20))
check("with the time it was first seen",
      counted["x16rt"]["last"]["time"], 1000 + 2 * DAY)
check("an algorithm that found nothing is absent, not zero",
      "notanalgo" in counted, False)
check("a window with nothing in it counts nothing",
      history.found(1000 + 9 * DAY, path=h8.path)["x16rt"]["recent"], 0)
# The endpoint has to answer before the sampler has ever run, which is the
# first few seconds of every deployment. Nothing read is not nothing found:
# the first is a silence to publish as one, the second is a zero.
check("no database at all is nothing read, not nothing found",
      history.found(0, path=os.path.join(tempfile.mkdtemp(), "none.sqlite3")),
      None)
h9, conn9 = fresh("nothing-found.sqlite3")
h9.record_blocks(conn9, verdicts(block(1, "pending")), now=100)
check("a record with nothing on the chain in it is empty, and readable",
      history.found(0, path=h9.path), {})


print()
print("the blocks a listing asks for")

h10, conn10 = fresh("listed.sqlite3")
h10.record_blocks(conn10, verdicts(
    block(1, "onchain", first_seen=1000, algorithm="minotaurx", height=10),
    block(2, "onchain", first_seen=2000, algorithm="minotaurx", height=11),
    block(3, "lost", first_seen=3000, algorithm="minotaurx", height=12),
    block(4, "pending", first_seen=4000, algorithm="minotaurx"),
    block(5, "onchain", first_seen=1500, algorithm="x16rt", height=99),
), now=5000)
rows = history.listed(10, path=h10.path, tip=200, maturity=100)
check("a matured block is what that format calls confirmed, newest first",
      [e["height"] for e in rows["minotaurx"]["confirmed"]], [11, 10])
check("an unresolved block is pending, with no height to publish yet",
      rows["minotaurx"]["pending"], [{"time": 4000, "height": None}])
# Not pending, because there is an answer, and not found, because somebody
# else found that height.
check("a block that lost its race is in neither list",
      [e["height"] for e in rows["minotaurx"]["confirmed"]
       + rows["minotaurx"]["pending"]].count(12), 0)
check("the algorithms are kept apart",
      [e["height"] for e in rows["x16rt"]["confirmed"]], [99])
# The format caps the confirmed list. This caps both, because a block stays
# unresolved while the resolver is down.
check("each list is capped, newest kept",
      [e["height"] for e in
       history.listed(1, path=h10.path, tip=200,
                      maturity=100)["minotaurx"]["confirmed"]], [11])
# The reader on the other end takes "confirmed" for the reward being there,
# and a coinbase on this chain is not spendable until it is a hundred deep.
shallow = history.listed(10, path=h10.path, tip=20, maturity=100)
check("a block the chain took a moment ago is pending, not confirmed",
      [e["height"] for e in shallow["minotaurx"]["pending"]], [None, 11, 10])
check("and the confirmed list is empty rather than hopeful",
      shallow["minotaurx"]["confirmed"], [])
# The depth of the block at the tip is one, so the hundredth confirmation is
# the tip ninety-nine higher. Exactly the depth the chain spends one at.
edge = history.listed(10, path=h10.path, tip=109, maturity=100)
check("the hundredth confirmation is the one that confirms it",
      [e["height"] for e in edge["minotaurx"]["confirmed"]], [10])
check("and the block one shallower is still pending",
      [e["height"] for e in edge["minotaurx"]["pending"]], [None, 11])

# The depth comes from the tip because a settled row stops being asked about.
# Where there is no tip to subtract from, the number it stopped at is a floor,
# and a row that settled stopped at the maturity depth.
h11, conn11 = fresh("listed-settled.sqlite3")
h11.record_blocks(conn11, verdicts(
    block(1, "onchain", first_seen=1000, height=10, confirmations=100),
    block(2, "onchain", first_seen=2000, height=11, confirmations=4),
), now=5000)
settled = history.listed(10, path=h11.path, tip=0, maturity=100)
check("with no tip to subtract from, the stored confirmations answer it",
      [e["height"] for e in settled["x16rt"]["confirmed"]], [10])
check("and the shallow one is pending on the same reading",
      [e["height"] for e in settled["x16rt"]["pending"]], [11])

# Before the first sample there is no maturity depth to compare against, and
# that is one sampling interval of every deployment.
unknown = history.listed(10, path=h11.path, tip=500, maturity=0)
check("nothing is called confirmed while the maturity depth is unknown",
      unknown["x16rt"]["confirmed"], [])
check("those blocks are pending rather than missing",
      [e["height"] for e in unknown["x16rt"]["pending"]], [11, 10])

check("and no record to read is a silence here too",
      history.listed(10,
                     path=os.path.join(tempfile.mkdtemp(), "none.sqlite3")),
      None)


# A worker's blocks survive its reconnections.
#
# The pool counts them per channel, so a miner that drops and comes back
# starts again at zero and the pool's figure is only what the current
# connection has found. The page prints the sum of the differences instead,
# and this is the case that made the difference visible: six on one channel,
# a reconnect, four on the next, and ten is the number the worker has found.
h12, conn12 = fresh("reconnect.sqlite3")
BASE = time.time() - 600
h12.sample(conn12, stats(100, [channel("w1", 10, blocks=0, cid=1)]),
           now=BASE)
h12.sample(conn12, stats(130, [channel("w1", 20, blocks=6, cid=1)]),
           now=BASE + 30)
# Same label, new channel, counters back to zero: the miner reconnected.
h12.sample(conn12, stats(160, [channel("w1", 5, blocks=0, cid=2)]),
           now=BASE + 60)
h12.sample(conn12, stats(190, [channel("w1", 12, blocks=4, cid=2)]),
           now=BASE + 90)
seen = history.query(hours=1, path=h12.path)
check("a worker's blocks are summed across its channels",
      [row["blocks"] for row in seen["workers"]], [10])
# The number this replaced, from the same payload, to keep the gap on the
# record: what the pool says about the live channel is four.
live = stats(190, [channel("w1", 12, blocks=4, cid=2)])
check("while the pool's own figure for the live channel is only four",
      live["algorithms"][0]["channels"][0]["blocks_submitted"], 4)

# The total is not windowed by the chart selector. Asking for an hour of
# charts is a question about rates, and a block found before that hour began
# is still a block that worker found.
hour = history.query(hours=1, path=h12.path)
check("the total covers the record and not the chart window",
      [row["blocks"] for row in hour["workers"]], [10])


# Two miners, one worker name.
#
# A worker label is whatever somebody typed, so nothing stops two strangers
# both calling their rig "cpu". They are one label and two miners, and the
# page has to credit each of them with their own blocks: a total keyed on the
# name would hand each the other's.
h13, conn13 = fresh("sharedname.sqlite3")
BASE = time.time() - 600
h13.sample(conn13, stats(100, [channel("cpu", 1, blocks=0, cid=1,
                                       payout="avn1aaaa"),
                               channel("cpu", 1, blocks=0, cid=2,
                                       payout="avn1bbbb")]), now=BASE)
h13.sample(conn13, stats(130, [channel("cpu", 5, blocks=3, cid=1,
                                       payout="avn1aaaa"),
                               channel("cpu", 5, blocks=1, cid=2,
                                       payout="avn1bbbb")]), now=BASE + 30)
shared = history.query(hours=1, path=h13.path)
check("two miners sharing a name are two rows",
      [(r["worker"], r["payout"], r["blocks"]) for r in shared["workers"]],
      [("cpu", "avn1aaaa", 3), ("cpu", "avn1bbbb", 1)])

# Rows written before the payout column existed cannot be attributed, so the
# rule is: credit them where the label has one claimant and there is nobody
# else they could belong to, and drop them where it has two.
h14, conn14 = fresh("legacy.sqlite3")
conn14.execute("UPDATE worker_samples SET payout = NULL")
conn14.executemany(
    "INSERT INTO worker_samples (ts, algorithm, worker, accepted, rejected,"
    " blocks, hashrate, channels, span, desync, hashes, payout)"
    " VALUES (?, 'x16rt', ?, 0, 0, ?, 0.0, 1, 15, 0, 0.0, NULL)",
    [(int(BASE), "solo", 7), (int(BASE), "cpu", 5)])
# One claimant for "solo", two for "cpu".
h14.sample(conn14, stats(100, [channel("solo", 1, blocks=0, cid=1,
                                       payout="avn1cccc"),
                               channel("cpu", 1, blocks=0, cid=2,
                                       payout="avn1aaaa"),
                               channel("cpu", 1, blocks=0, cid=3,
                                       payout="avn1bbbb")]), now=BASE)
h14.sample(conn14, stats(130, [channel("solo", 5, blocks=2, cid=1,
                                       payout="avn1cccc"),
                               channel("cpu", 5, blocks=1, cid=2,
                                       payout="avn1aaaa"),
                               channel("cpu", 5, blocks=1, cid=3,
                                       payout="avn1bbbb")]), now=BASE + 30)
legacy = history.query(hours=1, path=h14.path)
totals = {(r["worker"], r["payout"]): r["blocks"] for r in legacy["workers"]}
check("an unattributed row goes to the label's only claimant",
      totals[("solo", "avn1cccc")], 9)
check("and is dropped where two miners share the label",
      (totals[("cpu", "avn1aaaa")], totals[("cpu", "avn1bbbb")]), (1, 1))

# -- Blocks found, a page at a time -----------------------------------------
#
# The page pages through every stored block, not the newest BLOCK_MAX_ROWS.

h16, conn16 = fresh("pages.sqlite3")
SEQ = ["onchain", "lost", "onchain", "unseen", "pending", "onchain", "lost"]
h16.record_blocks(conn16, verdicts(*[
    block(n, SEQ[n % 7], first_seen=1000 + n, height=5000 + n)
    for n in range(140)]), now=2000)
p1 = history.blocks(path=h16.path, page=1, size=50)
check("all of them are paged, past the listing cap",
      (p1["total"], p1["pages"], len(p1["blocks"])), (140, 3, 50))
check("newest first", p1["blocks"][0]["height"], 5139)
p3 = history.blocks(path=h16.path, page=3, size=50)
check("the last page holds the oldest",
      [b["height"] for b in p3["blocks"]], list(range(5039, 4999, -1)))
check("a page past the end is the last",
      history.blocks(path=h16.path, page=99, size=50)["page"], 3)
check("and one before the start is the first",
      history.blocks(path=h16.path, page=0, size=50)["page"], 1)
chain = history.blocks(path=h16.path, page=1, size=50, show="chain")
check("the filter's counts, waiting blocks in the chain",
      chain["counts"], {"all": 140, "chain": 80, "off": 60})
check("in the chain holds no lost or unseen block",
      {b["verdict"] for b in chain["blocks"]}, {"onchain", "pending"})
off = history.blocks(path=h16.path, page=2, size=50, show="off")
check("off the chain pages on its own count",
      (off["total"], len(off["blocks"])), (60, 10))
check("and holds only lost and unseen blocks",
      {b["verdict"] for b in off["blocks"]}, {"lost", "unseen"})
check("an unknown filter is all",
      history.blocks(path=h16.path, show="bogus")["show"], "all")
check("newest is the latest in the chain whatever the page",
      [b["height"] for b in p3["newest"]][:3], [5138, 5135, 5133])
check("and no record is one empty page",
      {k: history.blocks(path=os.path.join(WORK, "none.sqlite3"))[k]
       for k in ("blocks", "page", "pages", "total")},
      {"blocks": [], "page": 1, "pages": 1, "total": 0})

print()
if FAILED:
    print("%d FAILED" % len(FAILED))
    for line in FAILED:
        print("  " + line)
    sys.exit(1)
print("all passed")
