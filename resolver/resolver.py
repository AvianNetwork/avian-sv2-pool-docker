#!/usr/bin/env python3
"""What the pool found, and what became of what it cannot speak for.

  GET /blocks     one row per block found, with a verdict on each, and what
                  the chain is asking of a miner for each algorithm
  GET /healthz

The pool forwards a block upstream and is never told that it connected. The
Template Distribution Protocol has no reply to `SubmitSolution` at all, and
the reply Avian's own extension adds says validation took the block, which is
not the same as it becoming the tip. The next `SetNewPrevHash` names the new
tip without saying whose it is, so the pool matches it against the hash it
submitted and reports the hashes it is still waiting on as `unconfirmed`.
Three unrelated fates look identical in that list: a block whose tip
announcement has not arrived yet, a block that lost a race and never will be
the tip, and a block the node refused outright, because the refusal it sends
back is logged by the pool's upstream reader and recorded nowhere.

The node can tell all three apart. `getblock` on the hash answers with
confirmations: one or more is a block on the chain, -1 is a block the node
knows on a side branch, and error -5 is a hash the node is not holding, which
is a block that never reached it or one it refused.

Asking costs RPC credentials, and this service exists so that the service
with the published port does not have to hold them. Nothing published reaches
the node's RPC port: the web service polls this one over the compose network,
and this one has no port on the host. The credential is the control, not the
subnet, because every container here is already inside the subnet.

Two sources, because one is not enough
--------------------------------------
Every block the pool makes carries its coinbase tag, so the chain itself is
the complete record of what was found, and this walks it. The pool's list is
the other half and the only place a block that never reached the chain is
ever mentioned: a block that lost a race has no coinbase to go looking for.
Neither source covers the other, and a block caught both ways is one row.

Why this remembers anything
---------------------------
The pool drops a hash from its list the moment it sees it as the tip, which
for an accepted block is as soon as the node's next `SetNewPrevHash` arrives,
often inside a second. Something sampling every fifteen seconds would
therefore see almost none of the blocks that worked, and would record a list
made up of the ones that failed. So this polls on a short timer and keeps what
it has seen, which is what makes the pool's list usable to anything slower
than the pool.

What it does not do
-------------------
It holds nothing that matters. The verdicts are in memory and bounded, and
losing this container loses a cache: the web service writes each verdict to
its own volume the first time it reads it, which is where the durable record
lives and has lived since before this existed. It is a translator between two
services that already exist, and it is restartable at any moment.

It also renders nothing. Python's standard library only, for the same reason
as the web service: a deployment should not need a package index to answer
one question.
"""

import base64
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

POOL_STATS = os.environ.get("POOL_STATS", "http://pool:3334/stats")
RPC_URL = os.environ.get("RPC_URL", "http://node:18766/")
RPC_USER = os.environ.get("RPC_USER", "")
RPC_PASSWORD = os.environ.get("RPC_PASSWORD", "")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "3335"))
POOL_TIMEOUT = float(os.environ.get("POOL_TIMEOUT", "5"))
RPC_TIMEOUT = float(os.environ.get("RPC_TIMEOUT", "10"))

# Short, because of the timing above: a block that connects is listed only
# between the submission and the tip moving. Two seconds costs the node one
# cheap RPC call per pending hash and nothing at all when the list is empty,
# which is almost always.
INTERVAL = max(0.5, float(os.environ.get("RESOLVE_INTERVAL", "2")))

# How long error -5 is read as "not there yet" rather than "never arrived".
# The node is asked immediately, and a block the pool has just forwarded can
# be a moment behind, so the first answer about a brand new hash is not worth
# publishing as a verdict.
UNSEEN_GRACE = float(os.environ.get("UNSEEN_GRACE", "60"))

# When a verdict stops being rechecked. Neither answer is final on its own: a
# block on the chain can be reorganised off it, and a block on a side branch
# can be pulled into it. Both settle in practice, so each is rechecked until
# it is either buried this many blocks deep or this old, and then left alone.
#
# A hundred, because that is COINBASE_MATURITY in Avian's consensus.h, and a
# coinbase cannot be spent before it. For a solo miner that is the only depth
# that means anything: until then the block is on the chain but the reward is
# not money yet. Six is a Bitcoin habit about ordinary transactions and says
# nothing about a coinbase.
SETTLE_CONFIRMATIONS = int(os.environ.get("SETTLE_CONFIRMATIONS", "100"))
SETTLE_SECONDS = float(os.environ.get("SETTLE_SECONDS", "1800"))

# How often a hash that already has a verdict is asked about again. The short
# interval above exists to catch a hash while the pool still lists it, which
# is a race measured in milliseconds. Once there is a verdict the question is
# only whether it is buried yet, and at a hundred confirmations that is hours
# away: asking every two seconds would be a steady fifty calls a second at
# this chain's block rate, all of them to learn nothing.
RECHECK_SECONDS = max(INTERVAL, float(os.environ.get("RECHECK_SECONDS", "60")))

# Every block this pool makes carries the pool's tag in its coinbase
# scriptSig, which makes the chain itself the complete record of what was
# found. The pool's `unconfirmed` list is not: a hash leaves that list the
# moment the tip moves, usually sooner than one poll, so watching the list
# alone catches only the blocks the node was slow to announce, the ones that
# lost a race and the ones it refused. Walking the chain for the tag catches
# all of them.
#
# This has to be exactly what the pool was started with, and the ordinary
# way to get that right is not to say it here at all. The pool reports the
# tag it is stamping on its stats endpoint, which this service already polls,
# so the string comes from the service that built it.
#
# Empty is therefore the default, where this used to repeat the pool's own
# default. A second copy of a value is free to disagree with the first, and
# when this one did the walk matched nothing, every block the pool found
# looked like somebody else's, and nothing anywhere said why. That is not a
# hypothetical: it is a morning of this deployment.
#
# Setting it is still allowed and is an override. It wins over what the pool
# says and is never replaced by it, which is what a pool too old to report a
# tag needs, and what reading another operator's blocks on purpose needs.
#
# Stripped, because an environment file writes an unset value as `KEY=` and a
# stray space in one would otherwise be a one-character tag that matches the
# coinbase of nearly every block on the chain.
COINBASE_TAG = os.environ.get("COINBASE_TAG", "").strip()

# What the walk is looking for right now: the override above when there is
# one, and otherwise the last thing the pool said it was stamping. Held in a
# list so that the one function below is the only thing that writes it.
_TAG = [COINBASE_TAG]

# Every tag learned since this started. A block the pool found just before its
# tag changed still carries the old one, and the walk may not have reached it
# yet, so the walk matches any of these, not only the current tag.
_KNOWN_TAGS = [COINBASE_TAG] if COINBASE_TAG else []


def coinbase_tag():
    """The tag the walk looks for, which the pool may have supplied."""
    return _TAG[0]


def known_tags():
    """Every tag this pool has stamped since the resolver started, as bytes."""
    return [tag.encode("utf-8", "replace") for tag in _KNOWN_TAGS]


def learn_coinbase_tag(reported):
    """Take the tag the pool says it stamps. True when that changed anything.

    Returns a bool so the caller can say so once rather than on every poll.

    A pool that reports nothing leaves the previous answer alone, and the
    distinction matters in three ways that all look the same from here: a
    pool too old to publish the field says nothing, a pool that is down says
    nothing, and a pool with no tag at all says nothing. None of the three is
    a statement that the tag has become empty, and treating them as one would
    turn a pool restart into a walk that stops recognising its own blocks.
    """
    if COINBASE_TAG:
        return False
    if not isinstance(reported, str):
        return False
    reported = reported.strip()
    if not reported or reported == _TAG[0]:
        return False
    _TAG[0] = reported
    if reported not in _KNOWN_TAGS:
        _KNOWN_TAGS.append(reported)
    return True


# How far back the first walk goes, in blocks, and how much of it is done per
# pass. The first pass after a restart has the whole window to read and no
# reason to hurry: those blocks have been on the chain for a while, and
# spreading the backlog over several passes keeps a container start from
# being a burst of RPC.
SCAN_BACK = max(0, int(os.environ.get("SCAN_BACK", "250")))
SCAN_MAX_PER_PASS = max(1, int(os.environ.get("SCAN_MAX_PER_PASS", "50")))

# Seconds between walks. Deliberately not the fast cadence: a block written
# into the chain is not going anywhere, and the two second poll above still
# exists for the hash the pool is holding right now, which is the one that
# disappears if nobody is watching.
SCAN_SECONDS = max(INTERVAL, float(os.environ.get("SCAN_SECONDS", "10")))

# Seconds between readings of the chain's own difficulty and hash rate.
# Slower again, and for a plainer reason than the walk's: these move once a
# block, nothing in this stack decides anything from them, and the only
# consumer is a page or an aggregator that redraws a number. Every thirty
# seconds is finer than anyone reads it.
NETWORK_SECONDS = max(INTERVAL, float(os.environ.get("NETWORK_SECONDS", "30")))

# A ceiling on what is held, because the input is a list the pool bounds and
# this accumulates across restarts of the pool. Oldest first sighting goes.
MAX_TRACKED = max(16, int(os.environ.get("MAX_TRACKED", "512")))

# And on how many blocks are remembered as somebody's. Bounded separately
# from the rows above because it is not the same set: an attribution can
# arrive before there is a row to put it on, and outlive one that was
# trimmed. The pool reports a few dozen, so this is deep enough that the only
# thing that reaches it is a very long run.
ATTRIBUTED = max(MAX_TRACKED, 512)

# The verdicts. Spelled out here because the web service stores them and the
# page prints them, so renaming one is a change in three places.
PENDING = "pending"    # the node has not got it yet, or has not been asked
ONCHAIN = "onchain"    # getblock says confirmations >= 1
LOST = "lost"          # getblock says -1: known, on a branch, not the chain
UNSEEN = "unseen"      # error -5 past the grace: never arrived, or refused
UNKNOWN = "unknown"    # the node could not be asked, or answered oddly

HASH = set("0123456789abcdef")

# How much of a payout address is published, which is the pool's number and
# has to stay the pool's number. It truncates the addresses on its own
# endpoint to this many characters, with the reasoning at the top of
# avian-mining/src/stats.rs: enough for somebody to recognise their own and
# not enough to publish where everyone is paid. The same address reaches a
# reader from two directions here, out of the chain and out of the pool, and
# two answers of different lengths would only invite the question of which
# one is the real address.
ADDRESS_PREFIX = 8

# And how much of a worker label. The label is whatever a miner put after the
# dot in its user identity, so it is untrusted text of unstated length on its
# way to a table in a browser. Escaped at the far end, which handles what it
# can do, and bounded here, which handles how much of it there is.
WORKER_LIMIT = 32


def _is_hash(value):
    """Whether this is a block hash, before it is put in an RPC call.

    The pool is ours and emits exactly this, so nothing is expected to fail
    here. It is checked anyway because the alternative is forwarding whatever
    arrived to the node's RPC port, and the cost of being sure is one pass
    over sixty four characters.
    """
    return (isinstance(value, str) and len(value) == 64
            and set(value.lower()) <= HASH)


def rpc(method, params):
    """One JSON-RPC call. Returns (result, error), both None when it failed.

    Never raises. An unreachable node is a verdict of "unknown" and another
    attempt next interval, not a dead service.
    """
    body = json.dumps({"jsonrpc": "1.0", "id": "resolver",
                       "method": method, "params": params}).encode()
    headers = {"Content-Type": "application/json"}
    if RPC_USER or RPC_PASSWORD:
        token = base64.b64encode(
            ("%s:%s" % (RPC_USER, RPC_PASSWORD)).encode()).decode()
        headers["Authorization"] = "Basic " + token
    request = urllib.request.Request(RPC_URL, data=body, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=RPC_TIMEOUT) as res:
            answer = json.loads(res.read(1024 * 1024))
    except urllib.error.HTTPError as exc:
        # A JSON-RPC error comes back as HTTP 500 with the error in the body,
        # which is the whole point of asking: -5 arrives this way. So the body
        # is read and the status ignored.
        try:
            answer = json.loads(exc.read(1024 * 1024))
        except (ValueError, OSError):
            # No JSON: the node refused the request itself, as a wrong password (401)
            # or an address it does not allow (403) does
            rpc_problem("HTTP %d from %s%s" % (
                exc.code, RPC_URL,
                ", so the RPC user or password is wrong" if exc.code == 401 else ""))
            return None, None
    except (urllib.error.URLError, socket.timeout, OSError, ValueError) as exc:
        rpc_problem("%s: %s" % (RPC_URL, getattr(exc, "reason", exc)))
        return None, None
    if not isinstance(answer, dict):
        return None, None
    rpc_problem(None)
    return answer.get("result"), answer.get("error")


_RPC_PROBLEM = [None]


def rpc_problem(problem):
    """Says when RPC starts failing, how, and when it works again. Once each."""
    if problem == _RPC_PROBLEM[0]:
        return
    if problem:
        print("resolver: RPC failed: %s" % problem, flush=True)
    elif _RPC_PROBLEM[0]:
        print("resolver: RPC is answering again", flush=True)
    _RPC_PROBLEM[0] = problem


def fetch_pool():
    """What the pool has to say about blocks. None when it could not be read.

    Two lists, which answer different questions and must not be confused for
    each other.

    `listed` is the hashes it is still waiting on, by algorithm, and is the
    worklist: a hash leaves it the moment the tip moves, so it is the only
    place a block that never reached the chain is ever mentioned.

    `found` is who each recent block was for. The pool keeps it whatever
    became of a block, because that is the one fact about a block the chain
    cannot supply: a coinbase carries the tag and the address, and no worker
    label anywhere.

    `tag` is the coinbase tag the pool is stamping, or "" from a pool too old
    to say. It is what the walk looks for, told rather than configured twice.

    An unreachable pool is not an empty list: an empty list would mean every
    hash held here has stopped being listed, which is a different fact and
    one that gets published. So the failure returns nothing and the previous
    sighting stands.
    """
    try:
        with urllib.request.urlopen(POOL_STATS, timeout=POOL_TIMEOUT) as res:
            stats = json.loads(res.read(1024 * 1024))
    except (urllib.error.URLError, socket.timeout, OSError, ValueError):
        return None
    if not isinstance(stats, dict):
        return None
    listed, found = {}, {}
    for entry in stats.get("algorithms") or []:
        if not isinstance(entry, dict):
            continue
        algorithm = str(entry.get("algorithm") or "")
        if not algorithm:
            continue
        for value in entry.get("unconfirmed") or []:
            if _is_hash(value):
                listed[value.lower()] = algorithm
        # Absent from a pool too old to say, which is not the same as a pool
        # that has found nothing, and is why this reads the key rather than
        # assuming it.
        for block in entry.get("found") or []:
            if not isinstance(block, dict):
                continue
            block_hash = block.get("hash")
            if not _is_hash(block_hash):
                continue
            found[block_hash.lower()] = {
                "worker": str(block.get("worker") or "")[:WORKER_LIMIT],
                "payout": str(block.get("payout_prefix")
                              or "")[:ADDRESS_PREFIX],
            }
    # Pool-wide rather than per algorithm, because one pool stamps one tag.
    # Read as a string and not trusted to be one: everything else here
    # checks what it was handed, and a tag is on its way into a comparison
    # against bytes read off the chain.
    reported = stats.get("coinbase_tag")
    return {
        "listed": listed,
        "found": found,
        "tag": reported if isinstance(reported, str) else "",
    }


def verdict_for(block_hash, first_seen, now):
    """Ask the node about one hash. Returns (verdict, height, confirmations)."""
    result, error = rpc("getblock", [block_hash, 1])
    if error:
        code = error.get("code") if isinstance(error, dict) else None
        if code == -5:
            # Block not found. Either it never reached the node or it has not
            # reached it yet, and only age separates those.
            if now - first_seen >= UNSEEN_GRACE:
                return UNSEEN, None, None
            return PENDING, None, None
        return UNKNOWN, None, None
    if not isinstance(result, dict):
        return UNKNOWN, None, None
    try:
        confirmations = int(result.get("confirmations"))
    except (TypeError, ValueError):
        return UNKNOWN, None, None
    height = result.get("height")
    height = int(height) if isinstance(height, int) else None
    if confirmations >= 1:
        return ONCHAIN, height, confirmations
    if confirmations == -1:
        return LOST, height, confirmations
    # Not a documented answer. Reported as unknown rather than guessed at.
    return UNKNOWN, height, confirmations


class Resolver:
    """Polls the pool, asks the node, serves the answers.

    One poller thread writes the table and the request handlers read it, so
    every access is under one lock and a reader always gets a whole row.
    """

    def __init__(self, fetch=None, ask=None, height=None, scan=None,
                 network=None):
        # Injected for the tests, which must not need a pool or a node. The
        # height lookup is the one that defaults to nothing rather than to
        # the real thing: a test that does not ask for it should not acquire
        # a node, and a snapshot without it is merely less useful.
        self.fetch = fetch or fetch_pool
        self.ask = ask or verdict_for
        self.height = height
        self.scan = scan
        self.network = network
        self.blocks = {}
        # Who each block was for, by hash, as the pool last said. Kept beside
        # the rows rather than only written into them because the two arrive
        # in either order: a block found and confirmed inside a second is
        # never listed by the pool at all and reaches this service minutes
        # later, from the chain walk, which knows the address and cannot know
        # the worker. Bounded like the rows are, and for the same reason.
        self.attribution = {}
        self.lock = threading.Lock()
        self.polled_at = None
        self.pool_reachable = None
        self.tip_height = None
        self.tip_checked = 0.0
        # How far up the chain the walk has read. None until it starts, and
        # after that the height below which nothing is read again.
        self.scanned_through = None
        # The newest blocks are read first, as a second range that ends at the
        # tip; the walk above fills in below it and the two merge when they
        # meet. None when there is no separate range.
        self.head_low = None
        self.head_through = None
        self.scanned_at = 0.0
        # The chain's own difficulty and hash rate, as last read. None until
        # the first reading, and kept at the last good one after that: a
        # single failed call is not news, and blanking the figure would make
        # a page flicker between a number and nothing.
        self.network_seen = None
        self.network_checked = 0.0

    # -- polling -----------------------------------------------------------

    def poll(self, now=None):
        """One pass. Returns the rows it touched, which the tests check."""
        now = time.time() if now is None else now
        pool = self.fetch()
        listed = None if pool is None else (pool.get("listed") or {})
        found = {} if pool is None else (pool.get("found") or {})
        # Before the walk below rather than after it, so that the first pass
        # after a restart already knows what it is looking for instead of
        # spending one pass finding nothing.
        if pool is not None and learn_coinbase_tag(pool.get("tag")):
            print("resolver: the pool stamps %r, so that is what the walk "
                  "looks for" % (coinbase_tag(),), flush=True)
        with self.lock:
            self.pool_reachable = listed is not None
            for block_hash, who in found.items():
                if not _is_hash(block_hash):
                    continue
                # Reinserted rather than assigned, so that what the pool is
                # still reporting is the youngest here and the trim below
                # takes what it has stopped mentioning.
                block_hash = block_hash.lower()
                self.attribution.pop(block_hash, None)
                self.attribution[block_hash] = who
            while len(self.attribution) > ATTRIBUTED:
                self.attribution.pop(next(iter(self.attribution)))
            if listed is not None:
                self.polled_at = now
                # Normalised here as well as in fetch_listed, because this is
                # the last point before a hash becomes an argument to an RPC
                # call and the two are not the same function.
                listed = {h.lower(): a for h, a in listed.items()
                          if _is_hash(h)}
                for block_hash, algorithm in listed.items():
                    row = self.blocks.get(block_hash)
                    if row is None:
                        self.blocks[block_hash] = {
                            "hash": block_hash,
                            "algorithm": algorithm,
                            "first_seen": int(now),
                            "last_listed": int(now),
                            "verdict": PENDING,
                            "height": None,
                            "confirmations": None,
                            "settled": False,
                            "listed": True,
                            "checked_at": 0.0,
                            # Filled in below, from the pool for the worker
                            # and from either source for the address.
                            "worker": None,
                            "payout": None,
                        }
                    else:
                        row["last_listed"] = int(now)
                        row["listed"] = True
                        row["algorithm"] = algorithm
                for block_hash, row in self.blocks.items():
                    if block_hash not in listed:
                        # Gone from the pool's list. For an accepted block
                        # that is the tip moving, which is the good case, and
                        # the verdict here is what says which it was.
                        row["listed"] = False
            unsettled = [dict(row) for row in self.blocks.values()
                         if not row["settled"] and self._due(row, now)]

        # How deep each of these is now, published so that a reader can work
        # it out by subtraction rather than from what was true when a row
        # last settled. A row settles at maturity and is never asked again,
        # so its stored confirmations stop at the settling depth and would
        # otherwise have a block from last week still reporting 100.
        #
        # On whichever of the two cadences is the shorter, because the walk
        # below cannot read past the last tip it was told about: at the slow
        # one a block found just now would wait a minute to be noticed.
        due = now - self.tip_checked >= min(RECHECK_SECONDS, SCAN_SECONDS)
        if self.height is not None and due:
            self.tip_checked = now
            tip = self.height()
            if isinstance(tip, int) and tip > 0:
                with self.lock:
                    self.tip_height = tip

        if (self.network is not None
                and now - self.network_checked >= NETWORK_SECONDS):
            self.network_checked = now
            seen = self.network()
            if isinstance(seen, dict):
                with self.lock:
                    self.network_seen = seen

        # Also outside the lock, and for the same reason as the asks below.
        scanned = self._scan(now)

        # Outside the lock: an RPC call per hash, and the readers should not
        # wait on the node.
        answers = {}
        for row in unsettled:
            answers[row["hash"]] = self.ask(row["hash"], row["first_seen"], now)

        touched = []
        with self.lock:
            for block_hash, answer in answers.items():
                row = self.blocks.get(block_hash)
                if row is None:
                    continue
                verdict, height, confirmations = answer
                # Counted as asked whatever came back, including nothing. A
                # node that is down would otherwise put every row back on the
                # fast cadence at the moment that helps least.
                row["checked_at"] = now
                if verdict == UNKNOWN and row["verdict"] != PENDING:
                    # The node could not be asked. The last verdict it gave is
                    # better evidence than the fact that it is busy, so it
                    # stands and this is tried again.
                    continue
                row["verdict"] = verdict
                row["confirmations"] = confirmations
                if height is not None:
                    row["height"] = height
                row["settled"] = self._settled(row, now)
                touched.append(dict(row))
            for block_hash in scanned:
                if block_hash in answers:
                    continue
                row = self.blocks.get(block_hash)
                if row is not None:
                    touched.append(dict(row))
            self._attribute()
            self._trim()
        return touched

    def _attribute(self):
        """Puts the pool's answer on any row that does not have one yet.

        Walks what the pool said rather than every row, because the pool
        bounds its list to a few dozen and the rows here run to hundreds.

        The address is only taken where there is none. The chain's is the
        better answer, being where the coinbase actually paid rather than
        what a channel declared, and the walk writes it over this one.
        Caller holds the lock.
        """
        for block_hash, who in self.attribution.items():
            row = self.blocks.get(block_hash)
            if row is None:
                continue
            if not row.get("worker"):
                row["worker"] = who.get("worker") or None
            if not row.get("payout"):
                row["payout"] = who.get("payout") or None

    def _scan(self, now):
        """Walks the new chain for blocks this pool made. Returns their hashes.

        The walk is the record and the pool's list is the alarm. A block that
        connected is in the chain whether or not anything watched it happen,
        so this finds every one of them; a block that lost a race is never in
        the chain at all, so only the fast poll above can catch it before the
        pool forgets it. Neither of the two covers the other.
        """
        if self.scan is None:
            return []
        if not coinbase_tag():
            # Nothing to look for yet, so looking would cost something.
            #
            # The tag comes from the pool, and this service is deliberately
            # only Wants= the node while the pool Requires= it, so during a
            # long sync this runs for hours before there is a pool to ask. A
            # pass now would match nothing, which would be harmless if the
            # walk did not advance scanned_through as it went: it would
            # consume the whole SCAN_BACK window finding none of this pool's
            # blocks and never come back down to them once the tag arrived.
            return []
        with self.lock:
            tip = self.tip_height
            through = self.scanned_through
            sync = (self.network_seen or {}).get("sync")
        if not isinstance(tip, int) or tip <= 0:
            return []
        if isinstance(sync, dict) and sync.get("catching_up"):
            # Not while the node is catching up, and the reason is the first
            # pass rather than the work: it anchors SCAN_BACK below whatever
            # tip it is told about, and during initial block download that is
            # wherever the download has reached. Anchored there, the walk
            # spends hours crawling up chain this pool had nothing to do with
            # while the blocks it does make go unseen at the real tip, which
            # is how a found block can be missing from the page that exists
            # to list it. Nothing is lost by waiting: the pool is served no
            # templates during the download, so it makes no blocks to find.
            return []
        if now - self.scanned_at < SCAN_SECONDS:
            return []
        self.scanned_at = now
        if through is None or tip < through:
            # None is a first pass. A tip below what has already been read is
            # a reorganisation deep enough to have taken away heights this
            # recorded, and what it recorded up there is not what is at those
            # heights any more, so the window is read again rather than
            # resumed above a tip that moved down.
            through = max(0, tip - SCAN_BACK)
            self.head_low = self.head_through = None
        found = []
        budget = SCAN_MAX_PER_PASS

        def read(first, last):
            """Reads first..last upward; the last height read, or first - 1."""
            nonlocal budget
            reached = first - 1
            for height in range(first, min(last, first + budget - 1) + 1):
                block = self.scan(height)
                budget -= 1
                if block is None:
                    break
                reached = height
                if block.get("ours"):
                    found.append(block)
            return reached

        # The newest blocks first, so a block found now is listed now and not
        # after the whole window below it. A gap wider than one pass starts a
        # new range at the tip; what it skips is read by the fill below.
        start = (self.head_through if self.head_through is not None else through) + 1
        if tip - start + 1 > budget:
            start = tip - budget + 1
            self.head_low = self.head_through = None
        if start <= tip:
            reached = read(start, tip)
            if reached >= start:
                if self.head_low is None:
                    self.head_low = start
                self.head_through = reached
        # Then the older part of the window, up to where the newest range starts
        if self.head_low is not None and through < self.head_low - 1 and budget > 0:
            through = read(through + 1, self.head_low - 1)
        if self.head_low is not None and through >= self.head_low - 1:
            through = self.head_through
            self.head_low = self.head_through = None
        with self.lock:
            self.scanned_through = through
            return [self._record(block, now) for block in found]

    def _record(self, block, now):
        """Files one block the walk found. Caller holds the lock."""
        block_hash = str(block.get("hash") or "").lower()
        row = self.blocks.get(block_hash)
        stamp = block.get("time")
        first_seen = int(stamp) if isinstance(stamp, int) else int(now)
        if row is None:
            row = {
                "hash": block_hash,
                "algorithm": block.get("algorithm") or "",
                "first_seen": first_seen,
                "last_listed": None,
                "verdict": ONCHAIN,
                "height": block.get("height"),
                "confirmations": block.get("confirmations"),
                "settled": False,
                "listed": False,
                "checked_at": now,
                "worker": None,
                "payout": None,
            }
            self.blocks[block_hash] = row
        else:
            # Already met through the pool's list, and this is the better
            # answer: the block's own timestamp rather than the moment this
            # happened to look, and a depth straight from the node.
            row["first_seen"] = min(row["first_seen"], first_seen)
            row["verdict"] = ONCHAIN
            row["height"] = block.get("height")
            row["confirmations"] = block.get("confirmations")
            row["checked_at"] = now
            if not row["algorithm"]:
                row["algorithm"] = block.get("algorithm") or ""
        # Whatever the pool said the channel declared, this is where the
        # coinbase actually paid, so it wins. Only when the block really had
        # one: a block whose outputs could not be read should leave the
        # pool's answer standing rather than blank it.
        if block.get("payout"):
            row["payout"] = block["payout"]
        row["settled"] = self._settled(row, now)
        return block_hash

    @staticmethod
    def _due(row, now):
        """Whether this row is worth an RPC call on this pass.

        A hash with no verdict yet is asked on every pass: that is what the
        short interval is for, and it is how a block that lost its race is
        caught before the pool forgets it. One that already has a verdict is
        only waiting to be buried, and that is slow enough to ask slowly.
        """
        if row["verdict"] in (PENDING, UNKNOWN):
            return True
        return now - row.get("checked_at", 0.0) >= RECHECK_SECONDS

    @staticmethod
    def _settled(row, now):
        """Whether this verdict has stopped being worth rechecking."""
        if row["verdict"] == ONCHAIN:
            confirmations = row["confirmations"] or 0
            if confirmations >= SETTLE_CONFIRMATIONS:
                return True
        if row["verdict"] in (LOST, UNSEEN):
            # Given long enough, a branch that was going to be reorganised in
            # has been. Still rechecked until then, because "lost" is the one
            # verdict somebody might argue with.
            if now - row["first_seen"] >= SETTLE_SECONDS:
                return True
        return False

    def _trim(self):
        """Keeps the table bounded. Caller holds the lock."""
        if len(self.blocks) <= MAX_TRACKED:
            return
        # Settled rows first, oldest sighting first within each group: a row
        # still being asked about is the one worth the memory.
        order = sorted(self.blocks.values(),
                       key=lambda row: (not row["settled"], row["first_seen"]))
        for row in order[:len(self.blocks) - MAX_TRACKED]:
            self.blocks.pop(row["hash"], None)

    def run(self):
        while True:
            try:
                self.poll()
            except Exception as exc:
                # A poller that dies stops every future verdict, and does it
                # silently, so this catches wider than it would like.
                print("resolver: poll failed: %r" % (exc,), flush=True)
            time.sleep(INTERVAL)

    def start(self):
        threading.Thread(target=self.run, name="resolver",
                         daemon=True).start()

    # -- reading -----------------------------------------------------------

    def snapshot(self, now=None):
        """Everything known, oldest sighting first, ready to serialise."""
        now = time.time() if now is None else now
        with self.lock:
            rows = [dict(row) for row in self.blocks.values()]
            polled_at = self.polled_at
            reachable = self.pool_reachable
            tip_height = self.tip_height
            scanned_through = self.scanned_through
            network = self.network_seen
        rows.sort(key=lambda row: (row["first_seen"], row["hash"]))
        return {
            "generated": int(now),
            # None until the first successful poll, so a consumer can tell
            # "nothing has happened" from "this has not started yet".
            "polled_at": None if polled_at is None else int(polled_at),
            "pool_reachable": reachable,
            "settle_confirmations": SETTLE_CONFIRMATIONS,
            "unseen_grace": UNSEEN_GRACE,
            # The node's own height, so depth is arithmetic on a stored
            # height rather than a remembered count. None if it has not been
            # asked yet or the node would not say.
            "tip_height": tip_height,
            # How far up the chain the walk has read, so that an operator can
            # tell a quiet pool from a walk that has not caught up yet.
            "scanned_through": scanned_through,
            # What the chain is asking of a miner, per algorithm. None until
            # the first reading, and the last good one after that.
            "network": network,
            "blocks": rows,
        }


def chain_block(height):
    """One block of the chain by height, or None if it could not be read.

    One `getblock` answers everything a row needs: whether this pool made the
    block, and if so when, how deep it is and which algorithm found it.

    None means the node did not answer, which is not the same fact as "not
    ours" and must stop the walk rather than let it step over a height that
    nobody actually read.
    """
    block_hash, error = rpc("getblockhash", [height])
    if error is not None or not _is_hash(block_hash):
        return None
    result, error = rpc("getblock", [block_hash, 2])
    if error is not None or not isinstance(result, dict):
        return None
    try:
        confirmations = int(result.get("confirmations"))
    except (TypeError, ValueError):
        return None
    transactions = result.get("tx")
    if not isinstance(transactions, list) or not transactions:
        return None
    coinbase = ""
    first = transactions[0] if isinstance(transactions[0], dict) else {}
    inputs = first.get("vin")
    if isinstance(inputs, list) and inputs and isinstance(inputs[0], dict):
        coinbase = str(inputs[0].get("coinbase") or "")
    try:
        script = bytes.fromhex(coinbase)
    except ValueError:
        script = b""
    tags = known_tags()
    block_height = result.get("height")
    stamp = result.get("time")
    return {
        "hash": block_hash.lower(),
        "height": block_height if isinstance(block_height, int) else height,
        # The block's own timestamp, so that a block found before this
        # container started is still dated when it was found.
        "time": stamp if isinstance(stamp, int) else None,
        # Avian reports which of its two proofs of work this was. Absent on a
        # chain that has only one, and an empty algorithm is a row that says
        # less rather than a row that is wrong.
        "algorithm": str(result.get("powtype") or ""),
        "confirmations": confirmations,
        # Where the coinbase paid, which is the chain's own answer to a
        # question the pool also answers from memory. See coinbase_payout.
        "payout": coinbase_payout(first),
        "ours": any(tag in script for tag in tags),
    }


def coinbase_payout(transaction):
    """Who a coinbase paid, as much of the address as is published.

    The largest output, because a coinbase with an operator fee or an
    accepted donation carries more than one and the miner's share is the
    remainder, which is the big one. With neither there is a single output
    and the question does not arise.

    Both spellings of the field are read. Avian's getblock answers with an
    `addresses` list, as every node of its vintage does, and the single
    `address` is what the same call grew into upstream; a resolver that knew
    only one of them would report nothing at all against a node that spoke
    the other, which is a worse failure than it looks because it is silent.
    """
    outputs = transaction.get("vout")
    if not isinstance(outputs, list):
        return ""
    best, most = "", None
    for output in outputs:
        if not isinstance(output, dict):
            continue
        script = output.get("scriptPubKey")
        if not isinstance(script, dict):
            continue
        address = script.get("address")
        if not isinstance(address, str) or not address:
            listed = script.get("addresses")
            address = listed[0] if (isinstance(listed, list) and listed
                                    and isinstance(listed[0], str)) else ""
        if not address:
            continue
        try:
            value = float(output.get("value"))
        except (TypeError, ValueError):
            continue
        if most is None or value > most:
            best, most = address, value
    return best[:ADDRESS_PREFIX]


def node_height():
    """The node's block count, or None. One cheap call on a slow cadence."""
    result, error = rpc("getblockcount", [])
    if error is not None or not isinstance(result, int):
        return None
    return result


def sync_state():
    """Whether the node is still catching up, and how far it has got.

    This exists because of what an operator sees without it. The pool binds
    nothing until the node hands it a template, and the node hands out none
    while IsInitialBlockDownload() holds, so the page reports a pool it
    cannot reach and the reader goes looking for a broken pool. The pool is
    fine and the chain is 5 million blocks behind.

    Nothing else in the stack can answer it. The pool is not running yet and
    the web service holds no credentials by design, so the question goes to
    the one container that may call RPC, like the network figures below.

    `headers` sits at 0 for as long as the node is presynchronising them,
    which on this chain is the better part of an hour and is not an error.
    It is reported as read rather than folded into a percentage that would
    show zero throughout and look like nothing happening.
    """
    result, error = rpc("getblockchaininfo", [])
    if error is not None or not isinstance(result, dict):
        return None
    catching_up = result.get("initialblockdownload")
    if not isinstance(catching_up, bool):
        return None
    blocks, headers = result.get("blocks"), result.get("headers")
    return {
        "catching_up": catching_up,
        "blocks": blocks if isinstance(blocks, int) else None,
        "headers": headers if isinstance(headers, int) else None,
    }


# The node's user agent, as BIP 14 spells it: "/Avian:5.0.6/", with any
# -uacomment in brackets before the closing slash. The name and the dotted
# version are what is taken and the comments are not, because a comment is
# whatever an operator typed and this is on its way to a public page.
#
# Anchored and bounded rather than split on a colon. It is the node's own
# string and nothing is expected to be wrong with it, but it is printed for
# strangers, so what leaves here is a short name and some digits or nothing.
USER_AGENT = re.compile(
    r"\A/([A-Za-z][A-Za-z0-9 ._-]{0,23}):(\d{1,4}(?:\.\d{1,4}){1,3})[(/]")


def node_version():
    """Which software the node is, and which release of it, or None.

    From `subversion` and not from `version` beside it. The integer packs
    three numbers into one and the packing has changed between releases of
    the code this node descends from, so unpacking it here would be a guess
    that reads 5.0.6 as 0.5.0 on the day it is wrong. The string is the node
    formatting its own number, which it cannot get wrong.

    Asked here for the reason the figures below are: the web service holds no
    credentials by design, so anything the node alone knows is this
    container's to ask. It says nothing a peer is not told in the first
    message of every connection the node makes.
    """
    result, error = rpc("getnetworkinfo", [])
    if error is not None or not isinstance(result, dict):
        return None
    agent = result.get("subversion")
    match = USER_AGENT.match(agent) if isinstance(agent, str) else None
    if match is None:
        return None
    return {"name": match.group(1).strip(), "version": match.group(2)}


def network_info():
    """What the chain is asking of a miner, per algorithm, or None.

    `getmininginfo` answers for every algorithm at once, as difficulty_<algo>
    and networkhashps_<algo> beside the plain pair for whichever one the tip
    was. The suffixed keys are the ones read, because the plain two change
    meaning with the last block found and an unlabelled difficulty is worth
    nothing to a reader who has to know which algorithm it belongs to.

    This is the only part of the stack that can answer it. The pool knows
    what it asked a miner for and nothing about the chain's own target, and
    the web service holds no credentials by design, so an aggregator asking
    what the network is doing is asking the one container that may call RPC.
    """
    result, error = rpc("getmininginfo", [])
    if error is not None or not isinstance(result, dict):
        return None
    algorithms = {}
    for key, value in result.items():
        for prefix, field in (("difficulty_", "difficulty"),
                              ("networkhashps_", "hashrate")):
            if key.startswith(prefix) and isinstance(value, (int, float)):
                algorithms.setdefault(key[len(prefix):], {})[field] = value
    height = result.get("blocks")
    return {
        "height": height if isinstance(height, int) else None,
        "chain": result.get("chain") if isinstance(result.get("chain"), str)
                 else None,
        # Null when the node would not say, which the page treats as "not
        # catching up": an unanswered question is not evidence of a sync.
        "sync": sync_state(),
        # Null when the node would not say or said something unrecognisable,
        # and the page then has no row for it rather than a row of guesses.
        "node": node_version(),
        "algorithms": algorithms,
    }


RESOLVER = Resolver(height=node_height, scan=chain_block, network=network_info)


class Handler(BaseHTTPRequestHandler):
    server_version = "avian-sv2-resolver"
    # The default announces the Python version to anything that asks.
    sys_version = ""

    def _send(self, status, content_type, body):
        payload = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/blocks", "/blocks.json"):
            return self._send(200, "application/json",
                              json.dumps(RESOLVER.snapshot()) + "\n")
        if path == "/healthz":
            # JSON with this service's clock on it, not the word "ok". A
            # status alone cannot tell a live answer from a kept one, and the
            # grace periods below are measured against this clock, so it is
            # worth being able to compare it with the asker's.
            return self._send(200, "application/json",
                              json.dumps({"status": "ok",
                                          "timestamp": int(time.time())})
                              + "\n")
        return self._send(404, "text/plain; charset=utf-8", "not found\n")

    def do_POST(self):
        self._send(405, "text/plain; charset=utf-8", "GET only\n")

    do_PUT = do_POST
    do_DELETE = do_POST
    do_PATCH = do_POST

    def log_message(self, fmt, *args):
        print("resolver: " + (fmt % args), flush=True)


def main():
    if not RPC_USER and not RPC_PASSWORD:
        # Not fatal. Every hash will come back "unknown" and the page will say
        # so, which is a better failure than a service that refuses to start
        # and takes the whole stack's dependency chain with it.
        print("resolver: no RPC credentials, so every hash will be unknown",
              flush=True)
    RESOLVER.start()
    server = ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    # The URL and the user, never the password.
    print("resolver: serving on 0.0.0.0:%d, reading %s, asking %s as %r"
          % (LISTEN_PORT, POOL_STATS, RPC_URL, RPC_USER), flush=True)
    # Which tag the walk is looking for, and where it came from. The walk
    # does not start until it has one, so saying nothing here is a statement
    # about what happens next rather than a missing line.
    if COINBASE_TAG:
        print("resolver: walking for %r, set here and not replaceable by the"
              " pool" % (COINBASE_TAG,), flush=True)
    else:
        print("resolver: no coinbase tag configured, so the walk waits for"
              " the pool to report the one it stamps", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
