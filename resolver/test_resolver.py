#!/usr/bin/env python3
"""Checks the verdicts, which is where the sharp edges are.

Nothing here needs a pool, a node or a network: the pool's list and the
node's answers are both injected, and the clock is passed in, so a block that
lost a race, one that arrives a moment before the node has it, and one the
node never saw all happen in a few microseconds and in the right order every
time.

Run it on the host, or inside the container against the deployed copy, which
needs no mount because resolver.py is already in the image:

    python3 resolver/test_resolver.py
    docker compose exec -T resolver python3 - < resolver/test_resolver.py

The cases that earn their keep are the ones a live stack will not stage for
you. A block that connects is listed by the pool only between the submission
and the tip moving, so the interesting sequence is "listed, then gone, and
the verdict is what says which it was", and an accepted block is almost never
in the list long enough to be caught by hand.
"""

import os
import sys
import time

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    # Piped in as stdin, which is how it runs inside the container: there is
    # no __file__, and the working directory is where resolver.py lives.
    HERE = os.getcwd()
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "resolver"))

import resolver  # noqa: E402

# The tag the walk looks for, established the way the running service
# establishes it: told by the pool. It has to be in place before the first
# walk below, because the walk does not run at all without one, and that is
# deliberate rather than incidental. See the section on where it comes from.
POOL_TAG = "/avian-sv2/"
resolver.learn_coinbase_tag(POOL_TAG)

FAILED = []


def check(name, got, want):
    if got == want:
        print("ok   %s" % name)
    else:
        FAILED.append("%s\n       got  %r\n       want %r" % (name, got, want))
        print("FAIL %s" % name)


def hash_of(n):
    return "%064x" % n


class Node:
    """A node that answers whatever the test last told it to.

    Answers are keyed by hash: (result, error), exactly the pair rpc()
    returns, so the code under test sees the real shape including the HTTP 500
    carrying error -5.
    """

    def __init__(self):
        self.answers = {}
        self.asked = []

    def __call__(self, method, params):
        self.asked.append((method, tuple(params)))
        return self.answers.get(
            params[0], (None, {"code": -5, "message": "Block not found"}))


def resolve_with(node):
    """verdict_for, wired to a fake node instead of a real one."""
    def ask(block_hash, first_seen, now):
        saved = resolver.rpc
        resolver.rpc = node
        try:
            return resolver.verdict_for(block_hash, first_seen, now)
        finally:
            resolver.rpc = saved
    return ask


def listing(*pairs, **attribution):
    """A pool's answer, as fetch_pool() returns it.

    Positional pairs are the worklist, (hash, algorithm). The keyword
    `found` is who each block was for, {hash: {"worker", "payout"}}, which
    the pool reports whatever became of a block and this test file mostly
    has no opinion about.
    """
    found = attribution.get("found") or {}
    return lambda: {"listed": {h: a for h, a in pairs}, "found": found}


def pooled(listed):
    """A raw worklist, for the few tests that build one by hand."""
    return {"listed": listed, "found": {}}


NODE = Node()
NOW = 1_700_000_000.0


# -- a block that connects --------------------------------------------------
#
# The pool lists it for one poll and the node already has it. This is the
# common good case, and the one a live stack will not hold still for.

NODE.answers[hash_of(1)] = ({"confirmations": 3, "height": 4100}, None)
r = resolver.Resolver(fetch=listing((hash_of(1), "x16rt")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
row = r.snapshot(now=NOW)["blocks"][0]
check("a block the node has is on the chain", row["verdict"], "onchain")
check("its height is reported", row["height"], 4100)
check("it is still listed by the pool on the first poll", row["listed"], True)

# The tip moves, so the pool drops it. The verdict is what says what happened.
r.fetch = listing()
r.poll(now=NOW + 2)
row = r.snapshot(now=NOW + 2)["blocks"][0]
check("dropping off the pool's list does not change the verdict",
      row["verdict"], "onchain")
check("but it is no longer listed", row["listed"], False)
check("three confirmations is not settled yet", row["settled"], False)

# Buried as deep as a coinbase has to be before it is spendable, which is
# the only depth that means anything for a block this stack found.
NODE.answers[hash_of(1)] = ({"confirmations": resolver.SETTLE_CONFIRMATIONS,
                             "height": 4100}, None)
r.poll(now=NOW + resolver.RECHECK_SECONDS)
check("a matured block settles",
      r.snapshot()["blocks"][0]["settled"], True)

asked = len(NODE.asked)
r.poll(now=NOW + 2 * resolver.RECHECK_SECONDS)
check("a settled verdict is not asked about again", len(NODE.asked), asked)

# -- a verdict is not re-asked on every pass --------------------------------
#
# The short interval is there to catch a hash while the pool still lists it.
# Once there is a verdict the only question left is whether it is buried, and
# at a hundred confirmations that is hours of polling away.

NODE = Node()
NODE.answers[hash_of(11)] = ({"confirmations": 1, "height": 4100}, None)
r = resolver.Resolver(fetch=listing((hash_of(11), "x16rt")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
asked = len(NODE.asked)
r.poll(now=NOW + resolver.INTERVAL)
check("a verdict is not asked about again on the next pass",
      len(NODE.asked), asked)
r.poll(now=NOW + resolver.RECHECK_SECONDS)
check("but it is asked again once the recheck is due",
      len(NODE.asked), asked + 1)

# A hash with no verdict is the case the short interval exists for.
NODE = Node()
r = resolver.Resolver(fetch=listing((hash_of(12), "x16rt")),
                      ask=lambda h, first_seen, now: (resolver.PENDING, None, None))
r.poll(now=NOW)
r.poll(now=NOW + resolver.INTERVAL)
check("a hash with no verdict yet is asked on every pass",
      r.snapshot()["blocks"][0]["verdict"], "pending")


# -- a block that lost a race -----------------------------------------------

NODE = Node()
NODE.answers[hash_of(2)] = ({"confirmations": -1, "height": 4100}, None)
r = resolver.Resolver(fetch=listing((hash_of(2), "minotaurx")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
row = r.snapshot()["blocks"][0]
check("confirmations of -1 is a block that lost its race",
      row["verdict"], "lost")
check("a lost block keeps being rechecked, because a reorg can take it back",
      row["settled"], False)
r.poll(now=NOW + resolver.SETTLE_SECONDS)
check("until it is old enough to stop arguing about",
      r.snapshot()["blocks"][0]["settled"], True)


# -- a hash the node has not got yet, and one it never will -----------------
#
# Both are error -5, and only age separates them. Reporting the first as
# "never seen" would libel every block the pool forwards.

NODE = Node()
r = resolver.Resolver(fetch=listing((hash_of(3), "x16rt")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
check("a brand new hash the node cannot find yet is pending",
      r.snapshot()["blocks"][0]["verdict"], "pending")
r.poll(now=NOW + resolver.UNSEEN_GRACE)
check("the same answer past the grace period is unseen",
      r.snapshot()["blocks"][0]["verdict"], "unseen")


# -- an unreachable node ----------------------------------------------------

NODE = Node()
NODE.answers[hash_of(4)] = ({"confirmations": 2, "height": 4100}, None)
r = resolver.Resolver(fetch=listing((hash_of(4), "x16rt")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
check("a known block is on the chain", r.snapshot()["blocks"][0]["verdict"],
      "onchain")

r.ask = lambda h, first_seen, now: (resolver.UNKNOWN, None, None)
r.poll(now=NOW + 2)
check("a node that cannot be asked does not overwrite what it already said",
      r.snapshot()["blocks"][0]["verdict"], "onchain")

NODE = Node()
r = resolver.Resolver(fetch=listing((hash_of(5), "x16rt")),
                      ask=lambda h, f, n: (resolver.UNKNOWN, None, None))
r.poll(now=NOW)
check("with nothing said yet, unknown is what is published",
      r.snapshot()["blocks"][0]["verdict"], "unknown")


# -- an unreachable pool ----------------------------------------------------
#
# An empty list and a failed fetch are different facts. The first says every
# hash has stopped being listed, which gets published; the second says
# nothing, so the last sighting stands.

NODE = Node()
NODE.answers[hash_of(6)] = ({"confirmations": -1, "height": 4100}, None)
r = resolver.Resolver(fetch=listing((hash_of(6), "x16rt")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
check("polled_at is set once the pool has been read",
      r.snapshot()["polled_at"], int(NOW))
r.fetch = lambda: None
r.poll(now=NOW + 2)
snap = r.snapshot(now=NOW + 2)
check("an unreachable pool is said so", snap["pool_reachable"], False)
check("and does not unlist what it cannot be asked about",
      snap["blocks"][0]["listed"], True)
check("and does not move polled_at", snap["polled_at"], int(NOW))

r = resolver.Resolver(fetch=lambda: None, ask=resolve_with(Node()))
r.poll(now=NOW)
check("nothing polled yet is None rather than a time",
      r.snapshot()["polled_at"], None)


# -- what is not forwarded to the node --------------------------------------

NODE = Node()
r = resolver.Resolver(
    fetch=lambda: pooled({"not a hash": "x16rt",
                          hash_of(7).upper(): "x16rt"}),
    ask=resolve_with(NODE))
r.poll(now=NOW)
check("only hashes are tracked", [b["hash"] for b in r.snapshot()["blocks"]],
      [hash_of(7)])
check("and they are asked about in lower case",
      [params[0] for _, params in NODE.asked], [hash_of(7)])

check("what is not a hash is not a hash",
      [resolver._is_hash(v) for v in
       (hash_of(8), hash_of(8)[:-1], hash_of(8) + "0", "g" * 64, None, 5)],
      [True, False, False, False, False, False])


# -- the tip height, for working out depth by subtraction -------------------

NODE = Node()
NODE.answers[hash_of(21)] = ({"confirmations": 1, "height": 4100}, None)
r = resolver.Resolver(fetch=listing((hash_of(21), "x16rt")),
                      ask=resolve_with(NODE), height=lambda: 4321)
r.poll(now=NOW)
check("the tip height is published", r.snapshot()["tip_height"], 4321)
check("and a row keeps the height it was found at",
      r.snapshot()["blocks"][0]["height"], 4100)

r = resolver.Resolver(fetch=listing((hash_of(21), "x16rt")),
                      ask=resolve_with(NODE))
r.poll(now=NOW)
check("a resolver given no way to ask says so rather than guessing",
      r.snapshot()["tip_height"], None)


# -- the table stays bounded ------------------------------------------------

NODE = Node()
many = {hash_of(n): "x16rt"
        for n in range(100, 100 + resolver.MAX_TRACKED + 40)}
for block_hash in many:
    NODE.answers[block_hash] = (
        {"confirmations": resolver.SETTLE_CONFIRMATIONS, "height": 1}, None)
r = resolver.Resolver(fetch=lambda: pooled(many), ask=resolve_with(NODE))
r.poll(now=NOW)
check("the table is capped", len(r.snapshot()["blocks"]), resolver.MAX_TRACKED)

# An unsettled row is worth the memory; a settled one is not.
NODE = Node()
keep = hash_of(1)
NODE.answers[keep] = (None, {"code": -5, "message": "Block not found"})
rows = {keep: "x16rt"}
for n in range(200, 200 + resolver.MAX_TRACKED):
    rows[hash_of(n)] = "x16rt"
    NODE.answers[hash_of(n)] = (
        {"confirmations": resolver.SETTLE_CONFIRMATIONS, "height": 1}, None)
r = resolver.Resolver(fetch=lambda: pooled(rows), ask=resolve_with(NODE))
r.poll(now=NOW)
check("a row still being asked about survives the trim",
      keep in [b["hash"] for b in r.snapshot()["blocks"]], True)


# -- the chain walk ---------------------------------------------------------
#
# The pool's list is an alarm and not a record: a hash leaves it as soon as
# the tip moves, which for a block that connected is usually sooner than one
# poll. Almost every block this stack finds is therefore never seen in that
# list at all, and the only complete record of them is the chain, where each
# one carries the pool's coinbase tag.


def mined(height, ours=True, algorithm="minotaurx", stamp=None, depth=1,
          payout=""):
    """One height, as chain_block() reports it."""
    return {
        "hash": hash_of(1000 + height),
        "height": height,
        "time": stamp,
        "algorithm": algorithm,
        "confirmations": depth,
        "payout": payout,
        "ours": ours,
    }


class Chain:
    """A chain the walk can read.

    Every height has a block, because a real one does. Heights in `missing`
    are the other case: a node that would not answer, which is not the same
    fact as a height with nothing of ours at it.
    """

    def __init__(self, ours=(), missing=(), stamps=None, payouts=None):
        self.ours = set(ours)
        self.missing = set(missing)
        self.stamps = stamps or {}
        self.payouts = payouts or {}
        self.read = []

    def __call__(self, height):
        self.read.append(height)
        if height in self.missing:
            return None
        return mined(height, ours=height in self.ours,
                     stamp=self.stamps.get(height),
                     payout=self.payouts.get(height, ""))


def walker(chain, tip, through=None):
    """A resolver that only walks: no pool list, and a fixed tip."""
    r = resolver.Resolver(fetch=listing(), ask=resolve_with(NODE),
                          height=lambda: tip, scan=chain)
    r.scanned_through = through
    return r


# A block nothing ever listed. This is the case the whole walk exists for.
chain = Chain(ours=[4301], stamps={4301: int(NOW) - 600})
r = walker(chain, 4301, through=4300)
touched = r.poll(now=NOW)
rows = r.snapshot(now=NOW)["blocks"]
check("a block only the chain knows about is recorded", len(rows), 1)
check("and the poll reports it as touched",
      [row["hash"] for row in touched], [hash_of(5301)])
check("its verdict comes from the chain", rows[0]["verdict"], "onchain")
check("its height is the one it was found at", rows[0]["height"], 4301)
check("the algorithm is the one the node named",
      rows[0]["algorithm"], "minotaurx")
check("it was never listed by the pool", rows[0]["listed"], False)
check("it is dated when it was found, not when this looked",
      rows[0]["first_seen"], int(NOW) - 600)
check("and the walk says how far it has read",
      r.snapshot(now=NOW)["scanned_through"], 4301)

# Somebody else's block at the next height. The tag is what separates them,
# and a block without it is read and then left alone.
r.height = lambda: 4302
r.poll(now=NOW + resolver.SCAN_SECONDS)
check("a block without the pool's tag is not recorded",
      len(r.snapshot()["blocks"]), 1)
check("but the walk still moves past it",
      r.snapshot()["scanned_through"], 4302)

# -- the walk and the list meet on the same block ---------------------------
#
# The fast poll catches the occasional block while the pool still holds it,
# and the walk reaches the same block a few seconds later. One row, and the
# chain's answer wins, because the block's own timestamp is better than the
# moment something happened to look at it.

listed = hash_of(1000 + 4310)
NODE.answers[listed] = ({"confirmations": 1, "height": 4310}, None)
chain = Chain(ours=[4310], stamps={4310: int(NOW) - 30})
r = resolver.Resolver(fetch=listing((listed, "minotaurx")),
                      ask=resolve_with(NODE), height=lambda: 4309,
                      scan=chain)
r.scanned_through = 4309
r.poll(now=NOW)
check("the pool's sighting is one row", len(r.snapshot()["blocks"]), 1)
r.height = lambda: 4310
r.poll(now=NOW + resolver.RECHECK_SECONDS)
rows = r.snapshot()["blocks"]
check("the walk reaching it does not make a second row", len(rows), 1)
check("and it is dated from the block, not from the sighting",
      rows[0]["first_seen"], int(NOW) - 30)

# -- a height the node would not answer for ---------------------------------
#
# Not the same fact as "no block of ours there". Stepping over it would lose
# every block above it until a restart, so the walk stops and asks about the
# same height again next time.

chain = Chain(ours=[4401, 4403], missing=[4402])
r = walker(chain, 4403, through=4400)
r.poll(now=NOW)
check("the walk stops at the height it could not read",
      r.snapshot()["scanned_through"], 4401)
check("so the one above the gap is not recorded yet",
      [row["height"] for row in r.snapshot()["blocks"]], [4401])
chain.missing = set()
r.poll(now=NOW + resolver.SCAN_SECONDS)
check("and it picks up from there once the node answers",
      r.snapshot()["scanned_through"], 4403)
check("so the block above the gap is not lost",
      sorted(row["height"] for row in r.snapshot()["blocks"]), [4401, 4403])

# -- how much is read, and how often ----------------------------------------

chain = Chain()
r = walker(chain, 4599, through=4500)
r.poll(now=NOW)
first = len(chain.read)
check("one pass reads no more than SCAN_MAX_PER_PASS blocks",
      first, resolver.SCAN_MAX_PER_PASS)
r.poll(now=NOW + resolver.INTERVAL)
check("a pass inside SCAN_SECONDS reads nothing", len(chain.read), first)
r.poll(now=NOW + resolver.SCAN_SECONDS)
check("and the next one carries on", len(chain.read) > first, True)

# A first pass has no idea what came before it, so it reads a window back
# from the tip rather than the whole chain, newest blocks first.
chain = Chain()
r = walker(chain, 9000)
r.poll(now=NOW)
check("a first walk reads the newest blocks first",
      chain.read[0], 9000 - resolver.SCAN_MAX_PER_PASS + 1)
for i in range(1, resolver.SCAN_BACK // resolver.SCAN_MAX_PER_PASS + 2):
    r.poll(now=NOW + i * resolver.SCAN_SECONDS)
check("and fills in back to SCAN_BACK below the tip",
      min(chain.read), 9000 - resolver.SCAN_BACK + 1)
check("reading every height in the window once",
      sorted(chain.read), list(range(9000 - resolver.SCAN_BACK + 1, 9001)))
check("and the two ranges join at the tip", r.snapshot()["scanned_through"], 9000)

# A block found while the window is still being filled is listed straight away
chain = Chain(ours=[9001])
r = walker(chain, 9000)
r.poll(now=NOW)
r.height = lambda: 9001
r.poll(now=NOW + resolver.SCAN_SECONDS)
check("a new block is read before the rest of the window",
      [row["height"] for row in r.snapshot()["blocks"]], [9001])
check("while the window below it is still being filled",
      r.snapshot()["scanned_through"] < 9000, True)

# A height the node will not answer near the tip stops the newest range
# there too, and nothing above it is skipped
chain = Chain(ours=[9003], missing=[9002])
r = walker(chain, 9001, through=9000)
r.poll(now=NOW)
r.height = lambda: 9003
r.poll(now=NOW + resolver.SCAN_SECONDS)
check("the newest range stops at a height it could not read",
      r.snapshot()["scanned_through"], 9001)
chain.missing = set()
r.poll(now=NOW + 2 * resolver.SCAN_SECONDS)
check("and carries on from it", r.snapshot()["scanned_through"], 9003)
check("finding the block above it",
      [row["height"] for row in r.snapshot()["blocks"]], [9003])

# Which makes the tip it first sees load-bearing, and a node still
# downloading the chain has a tip that is only how far it has got.
chain = Chain()
r = resolver.Resolver(
    fetch=listing(), ask=resolve_with(NODE), height=lambda: 3000, scan=chain,
    network=lambda: {"height": 3000,
                     "sync": {"catching_up": True,
                              "blocks": 3000, "headers": 9000}})
r.poll(now=NOW)
check("the walk reads nothing while the node is catching up", chain.read, [])
check("and anchors nothing, so the first real pass is still the first",
      r.snapshot()["scanned_through"], None)
r.network = lambda: {"height": 9000,
                     "sync": {"catching_up": False,
                              "blocks": 9000, "headers": 9000}}
r.height = lambda: 9000
r.poll(now=NOW + resolver.NETWORK_SECONDS)
check("and when the download ends it starts at the chain's real tip",
      chain.read[0], 9000 - resolver.SCAN_MAX_PER_PASS + 1)

# A tip below what has already been read is a reorganisation deep enough to
# have taken away heights this recorded, so the window is read again.
chain = Chain()
r = walker(chain, 4550, through=4599)
r.poll(now=NOW)
check("a shorter chain sends the walk back down",
      r.snapshot()["scanned_through"] < 4599, True)

# -- reading one block off a real node --------------------------------------
#
# chain_block() against the shape a node actually answers with, because the
# tag lives in a hex scriptSig and "is this ours" is the one question the
# walk cannot afford to get wrong in either direction.

# Built from what the walk is looking for, not from a constant of its own.
# The old fixture read resolver.COINBASE_TAG, which defaulted to the pool's
# own default and so was the second copy of the tag this stopped keeping.
check("the walk looks for the tag the pool said it stamps",
      resolver.coinbase_tag(), POOL_TAG)

TAGGED = "02a90c12" + resolver.coinbase_tag().encode().hex() + "02000000"
PLAIN = "02a90c0a2f736f6d656f6e652f02000000"


def node_with(coinbase, powtype="minotaurx"):
    def fake(method, params):
        if method == "getblockhash":
            return hash_of(7777), None
        return ({"confirmations": 12, "height": 4700, "time": 1700000123,
                 "powtype": powtype,
                 "tx": [{"vin": [{"coinbase": coinbase}]}]}, None)
    return fake


def chain_block_with(rpc, height):
    saved = resolver.rpc
    resolver.rpc = rpc
    try:
        return resolver.chain_block(height)
    finally:
        resolver.rpc = saved


block = chain_block_with(node_with(TAGGED), 4700)
check("a coinbase carrying the tag is ours", block["ours"], True)
check("the algorithm comes from powtype", block["algorithm"], "minotaurx")
check("the timestamp is the block's own", block["time"], 1700000123)
check("the depth is what the node said", block["confirmations"], 12)
check("a coinbase without the tag is not ours",
      chain_block_with(node_with(PLAIN), 4700)["ours"], False)
check("a chain with one proof of work leaves the algorithm empty",
      chain_block_with(node_with(TAGGED, powtype=None), 4700)["algorithm"], "")


# -- and where that tag comes from ------------------------------------------
#
# The pool stamps it and the walk looks for it, so the two have to be the
# same string. They used to be two configured copies, and the failure mode of
# a disagreement is the worst kind: the pool goes on finding blocks, the walk
# matches none of them, and nothing anywhere reports a problem. So the pool
# says what it stamps and this is told.

check("a pool that says nothing leaves the answer standing",
      (resolver.learn_coinbase_tag(None),
       resolver.learn_coinbase_tag(""),
       resolver.learn_coinbase_tag("   "),
       resolver.coinbase_tag()),
      (False, False, False, POOL_TAG))

check("and a pool that says the same thing twice is not news",
      resolver.learn_coinbase_tag(POOL_TAG), False)

check("a pool that has been retagged retags the walk",
      (resolver.learn_coinbase_tag("/avian-sv2/par/"),
       resolver.coinbase_tag()),
      (True, "/avian-sv2/par/"))
resolver.learn_coinbase_tag(POOL_TAG)
resolver._TAG[0] = POOL_TAG

# A block found just before the tag changed carries the old one, and the walk
# may reach it after the change, so every tag learned is still matched
OLD_TAGGED = "02a90c12" + b"/avian-sv2/par/".hex() + "02000000"
check("the walk is back on the pool's current tag", resolver.coinbase_tag(), POOL_TAG)
check("a block with the tag the pool had before is still ours",
      chain_block_with(node_with(OLD_TAGGED), 4700)["ours"], True)
check("as is one with the current tag",
      chain_block_with(node_with(TAGGED), 4700)["ours"], True)
NEVER = "02a90c12" + b"/other-pool/".hex() + "02000000"
check("a tag this pool never stamped is not",
      chain_block_with(node_with(NEVER), 4700)["ours"], False)

# An operator who set the variable meant it, so nothing the pool says may
# take it away. That is what reading somebody else's blocks on purpose needs,
# and what a pool too old to report a tag at all needs.
saved = resolver.COINBASE_TAG
resolver.COINBASE_TAG = "/configured/"
resolver._TAG[0] = "/configured/"
check("a configured tag is an override and the pool cannot replace it",
      (resolver.learn_coinbase_tag("/avian-sv2/par/"),
       resolver.coinbase_tag()),
      (False, "/configured/"))
resolver.COINBASE_TAG = saved
resolver._TAG[0] = POOL_TAG

# The walk must not run before it knows what it is looking for, and the
# reason is that it gives up ground as it goes. This service starts without
# waiting for the node and the pool waits for the node, so during a long sync
# it runs for hours with no pool to ask: a pass now would match nothing and
# move scanned_through to the top of the window anyway, and the blocks it
# skipped would never be read again.
chain = Chain(ours=[4701, 4702])
waiting = resolver.Resolver(fetch=lambda: None, ask=resolve_with(Node()),
                            height=lambda: 4702, scan=chain)
saved_tag = resolver._TAG[0]
resolver._TAG[0] = ""
waiting.poll(now=NOW)
check("a walk with no tag yet reads nothing",
      chain.read, [])
check("and gives up no ground, so the window is still there to read",
      waiting.snapshot(now=NOW)["scanned_through"], None)
resolver._TAG[0] = saved_tag

# End to end, which is the only version of this that proves anything: a
# resolver told nothing, a pool reporting its tag, and a block on the chain
# carrying it.
NODE = Node()
told = resolver.Resolver(
    fetch=lambda: {"listed": {}, "found": {}, "tag": POOL_TAG},
    ask=resolve_with(NODE), height=lambda: 4700,
    scan=lambda height: resolver.chain_block(height))
resolver._TAG[0] = ""
told.scanned_through = 4699
saved_rpc = resolver.rpc
resolver.rpc = node_with(TAGGED)
try:
    told.poll(now=NOW)
finally:
    resolver.rpc = saved_rpc
check("a resolver configured with no tag finds the pool's blocks anyway",
      [row["verdict"] for row in told.snapshot(now=NOW)["blocks"]],
      [resolver.ONCHAIN])
resolver._TAG[0] = POOL_TAG


def unreachable(method, params):
    return None, None


check("a node that cannot be asked gives no block, rather than no tag",
      chain_block_with(unreachable, 4700), None)


# -- and about who it paid --------------------------------------------------
#
# The coinbase outputs, which the same call already answered with. This is
# the chain's own record of where the reward went, against the pool's
# memory of what a channel declared, and the two should never disagree.


def node_paying(outputs):
    def fake(method, params):
        if method == "getblockhash":
            return hash_of(7777), None
        return ({"confirmations": 12, "height": 4700, "time": 1700000123,
                 "powtype": "x16rt",
                 "tx": [{"vin": [{"coinbase": TAGGED}],
                         "vout": outputs}]}, None)
    return fake


def paying(value, address, key="addresses"):
    script = {key: [address]} if key == "addresses" else {key: address}
    return {"value": value, "scriptPubKey": script}


check("the address a coinbase paid is read out of the chain",
      chain_block_with(node_paying(
          [paying(5000.0, "RXp2d4abcdefgh")]), 4700)["payout"],
      "RXp2d4ab")

# A fee or an accepted donation puts a second output in front of the
# miner's, and the miner's is the remainder, which is the large one.
check("a coinbase with a fee reports the miner's share and not the fee",
      chain_block_with(node_paying(
          [paying(100.0, "RFeeAddress1234"),
           paying(4900.0, "RMinerAddr5678")]), 4700)["payout"],
      "RMinerAd")

check("and the newer single-address spelling is read as well",
      chain_block_with(node_paying(
          [paying(1.0, "RNewerSpelling", key="address")]), 4700)["payout"],
      "RNewerSp")

check("a coinbase whose outputs cannot be read names nobody",
      chain_block_with(node_paying([]), 4700)["payout"], "")
check("and nor does one whose outputs are not what they should be",
      chain_block_with(node_paying(
          [{"value": "nonsense", "scriptPubKey": {}}]), 4700)["payout"], "")


# -- who found it -----------------------------------------------------------
#
# The one fact about a block that the chain cannot supply. A coinbase carries
# the pool's tag and the address it paid, and no worker label is written
# anywhere, so the pool is the only service that can attribute a block.

NODE = Node()
attributed = hash_of(31)
NODE.answers[attributed] = ({"confirmations": 2, "height": 4800}, None)
r = resolver.Resolver(
    fetch=listing((attributed, "x16rt"),
                  found={attributed: {"worker": "rig-a",
                                      "payout": "RXp2d4ab"}}),
    ask=resolve_with(NODE))
r.poll(now=NOW)
row = r.snapshot(now=NOW)["blocks"][0]
check("the pool says which worker found a block", row["worker"], "rig-a")
check("and, until the chain is read, how it was paid",
      row["payout"], "RXp2d4ab")

# The common case, and the reason attribution is kept beside the rows rather
# than only written into them: a block that connects leaves the pool's
# worklist within a second, so the attribution arrives first and the row it
# belongs to turns up later, from the walk.
NODE = Node()
early = hash_of(1000 + 4810)
chain = Chain(ours=[4810])
r = resolver.Resolver(
    fetch=listing(found={early: {"worker": "rig-b", "payout": "RXp2d4cd"}}),
    ask=resolve_with(NODE), height=lambda: 4810, scan=chain)
r.scanned_through = 4809
r.poll(now=NOW)
row = r.snapshot(now=NOW)["blocks"][0]
check("attribution that arrives before its block still lands on it",
      row["worker"], "rig-b")
check("and carries the address while the chain has not been read for one",
      row["payout"], "RXp2d4cd")

# Both know the address. One of them is where the coinbase actually paid.
NODE = Node()
chain = Chain(ours=[4820], payouts={4820: "CHAINpay"})
r = resolver.Resolver(
    fetch=listing(found={hash_of(1000 + 4820): {"worker": "rig-c",
                                                "payout": "POOLsaid"}}),
    ask=resolve_with(NODE), height=lambda: 4820, scan=chain)
r.scanned_through = 4819
r.poll(now=NOW)
row = r.snapshot(now=NOW)["blocks"][0]
check("the chain's answer about the address wins", row["payout"], "CHAINpay")
check("and the worker is still the pool's, since the chain has none",
      row["worker"], "rig-c")

# A block whose outputs the walk could not read must not blank what the pool
# already said, because an unanswered question is not an answer.
NODE = Node()
chain = Chain(ours=[4830])
r = resolver.Resolver(
    fetch=listing(found={hash_of(1000 + 4830): {"worker": "rig-d",
                                                "payout": "POOLsaid"}}),
    ask=resolve_with(NODE), height=lambda: 4830, scan=chain)
r.scanned_through = 4829
r.poll(now=NOW)
check("a walk that read no address leaves the pool's standing",
      r.snapshot(now=NOW)["blocks"][0]["payout"], "POOLsaid")

r = resolver.Resolver(
    fetch=listing(found={"not a hash": {"worker": "nobody"}}),
    ask=resolve_with(Node()))
r.poll(now=NOW)
check("an attribution for something that is not a hash is dropped",
      r.snapshot(now=NOW)["blocks"], [])

r = resolver.Resolver(fetch=listing(), ask=resolve_with(Node()))
for n in range(resolver.ATTRIBUTED + 20):
    r.attribution[hash_of(5000 + n)] = {"worker": "rig"}
r.fetch = listing(found={hash_of(99): {"worker": "newest"}})
r.poll(now=NOW)
check("the attribution table is bounded like the rows are",
      len(r.attribution), resolver.ATTRIBUTED)
check("and what the pool is still reporting is what survives",
      hash_of(99) in r.attribution, True)


# -- what the chain is asking of a miner ------------------------------------
#
# One call answers for every algorithm at once, and the suffixed keys are the
# ones worth reading: the plain difficulty and networkhashps follow whichever
# algorithm found the tip, so the same key means a different algorithm from
# one block to the next.

MINING_INFO = {
    "blocks": 5506,
    "difficulty": 9.566285420085918e-05,
    "difficulty_minotaurx": 9.566285420085918e-05,
    "difficulty_x16rt": 0.2028074605665054,
    "networkhashps": 7099.953602620088,
    "networkhashps_minotaurx": 7099.953602620088,
    "networkhashps_x16rt": 578969.8370101452,
    "chain": "test",
    "warnings": ["a pre-release test build"],
}


def network_with(rpc):
    saved = resolver.rpc
    resolver.rpc = rpc
    try:
        return resolver.network_info()
    finally:
        resolver.rpc = saved


seen = network_with(lambda method, params: (MINING_INFO, None))
check("both algorithms are read, not the one that found the tip",
      sorted(seen["algorithms"]), ["minotaurx", "x16rt"])
check("each one carries its own difficulty",
      seen["algorithms"]["x16rt"]["difficulty"], 0.2028074605665054)
check("and its own hash rate",
      seen["algorithms"]["x16rt"]["hashrate"], 578969.8370101452)
check("the height comes along, since the call answered it anyway",
      seen["height"], 5506)
check("and the chain it is", seen["chain"], "test")
# A node built for one proof of work answers without the suffixes at all,
# which is an empty mapping and not a crash.
# The sync is null here for the same reason the chain is: this node answers
# getblockchaininfo with neither field, and an unanswered question is not
# evidence that the node is up to date.
check("a chain with one algorithm reports none by name",
      network_with(lambda m, p: ({"blocks": 7, "difficulty": 1.0}, None)),
      {"height": 7, "chain": None, "sync": None, "node": None,
       "algorithms": {}})
check("a node that cannot be asked gives nothing",
      network_with(lambda m, p: (None, {"code": -28})), None)


# -- which node this is ------------------------------------------------------
#
# Read from the user agent, which is the node formatting its own version. The
# integer beside it packs three numbers into one, and the packing is not the
# same across the releases this node descends from.

def version_with(agent):
    saved = resolver.rpc
    resolver.rpc = lambda method, params: (
        ({"version": 50006, "subversion": agent}, None)
        if method == "getnetworkinfo" else (None, {"code": -32601}))
    try:
        return resolver.node_version()
    finally:
        resolver.rpc = saved


check("the release is read out of the user agent",
      version_with("/Avian:5.0.6/"), {"name": "Avian", "version": "5.0.6"})
# A -uacomment is whatever an operator typed, and this is bound for a public
# page, so it stops at the bracket.
check("an operator's comment is not part of it",
      version_with("/Avian:5.0.6(pool; toronto)/"),
      {"name": "Avian", "version": "5.0.6"})
check("a four part version is still a version",
      version_with("/Avian:4.2.1.3/"),
      {"name": "Avian", "version": "4.2.1.3"})
check("something that is not a user agent is nothing",
      version_with("<b>5.0.6</b>"), None)
check("and neither is a version with no name in front of it",
      version_with("/:5.0.6/"), None)
check("a node that leaves the field out is nothing, not a crash",
      version_with(None), None)
# And it travels with the figures, on their cadence.
saved_rpc = resolver.rpc
resolver.rpc = lambda method, params: (
    ({"subversion": "/Avian:5.0.6/"}, None) if method == "getnetworkinfo"
    else (MINING_INFO, None))
try:
    check("the network reading carries it",
          resolver.network_info()["node"],
          {"name": "Avian", "version": "5.0.6"})
finally:
    resolver.rpc = saved_rpc

# The last good reading is kept, because a page showing a number and then
# nothing and then the number again is worse than one that is a minute old.
calls = []


def flaky():
    calls.append(1)
    return {"height": 11, "chain": "main", "algorithms": {}} if len(calls) == 1         else None


r8 = resolver.Resolver(fetch=lambda: pooled({}), ask=None, network=flaky)
r8.poll(now=1000)
check("the first reading is published", r8.snapshot(now=1000)["network"],
      {"height": 11, "chain": "main", "algorithms": {}})
r8.poll(now=1000 + resolver.NETWORK_SECONDS)
check("a failed reading leaves the last one standing",
      r8.snapshot()["network"], {"height": 11, "chain": "main",
                                 "algorithms": {}})
check("and it was not asked more often than its own cadence", len(calls), 2)

r9 = resolver.Resolver(fetch=lambda: pooled({}), ask=None)
r9.poll(now=1000)
check("a resolver given no node to ask publishes nothing for it",
      r9.snapshot()["network"], None)


print()
if FAILED:
    print("%d FAILED" % len(FAILED))
    for line in FAILED:
        print("  " + line)
    sys.exit(1)
print("all passed")
