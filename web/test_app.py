#!/usr/bin/env python3
"""Checks what the page says about the operator's cut.

Four facts come out of one pair of numbers on /stats, and three of them are
wrong in a way nobody would notice on a working deployment: a pool that does
not report a fee is not a pool that takes none, a card inviting a donation is
an invitation the pool may be unable to honour, and a fee printed from basis
points is off by a factor of a hundred until it is not. None of that needs a
pool, a node or a network, so it is checked here instead of waiting for a
deployment that happens to be configured the right way.

Run it on the host, or inside the container against the deployed copy, which
needs no mount because app.py is already in the image:

    python3 web/test_app.py
    docker compose exec -T web python3 - < web/test_app.py

scripts/verify.sh runs the second form, and then checks the rendered page
against a pool that really is configured each way.
"""

import json
import os
import sys

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:
    # Piped in as stdin, which is how it runs inside the container: there is
    # no __file__, and the working directory is where app.py lives.
    HERE = os.getcwd()
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "web"))

import app  # noqa: E402

FAILED = []


def check(name, got, want):
    if got == want:
        print("ok   %s" % name)
    else:
        FAILED.append("%s\n       got  %r\n       want %r" % (name, got, want))
        print("FAIL %s" % name)


def says(name, got, want):
    """The same, for a fragment that has to appear somewhere in a string."""
    check(name, want in got, True)


HINT = "avian-miner -a minotaurx --sv2=pool:3333 --sv2-user=ADDRESS.worker1"


print("basis points, as a reader counts")

check("a whole percent", app.percent(200), "2.00%")
check("half of one", app.percent(50), "0.50%")
# The two decimals are the resolution and not decoration: trimming them would
# print the same 2% for both of these.
check("the finest step there is", app.percent(199), "1.99%")
check("nothing", app.percent(0), "0.00%")
check("everything", app.percent(10000), "100.00%")


print()
print("what the page says the pool charges")

check("an older pool that does not report a fee is not a pool without one",
      app.fee_note({"authority_public_key": "k"}), "")
check("an unreachable pool says nothing either", app.fee_note(None), "")
check("a fee of zero is worth saying, because the pool did say it",
      app.fee_note({"operator_fee_bp": 0}),
      "This pool takes no fee of its own.")
says("a fee is printed as a percentage",
     app.fee_note({"operator_fee_bp": 250}), "2.50% of each block")
says("and says where it goes, since the coinbase is the only place it can",
     app.fee_note({"operator_fee_bp": 250}), "same coinbase")
# A string where a number is expected is the pool having changed under this
# page, which is a reason to say nothing rather than to stop serving.
check("a fee that is not a number is not rendered as one",
      app.fee_note({"operator_fee_bp": "lots"}), "")


print()
print("the donating command")

check("the prefix goes in front of the address, and nothing else moves",
      app.donate_command(HINT),
      "avian-miner -a minotaurx --sv2=pool:3333"
      " --sv2-user=donate/1/ADDRESS.worker1")
check("a template with no identity to prefix is left alone",
      app.donate_command("avian-miner --sv2=pool:3333"), "")
# The operator wrote the example themselves, so the card has nothing to add
# and the command above it is already the one to copy.
check("a template that already donates is not prefixed twice",
      app.donate_command(HINT.replace("ADDRESS", "donate/5/ADDRESS")), "")
check("only the first identity, for a template carrying two",
      app.donate_command("%s --sv2-user=OTHER" % HINT).count("donate/"), 1)


print()
print("the card, which is an invitation the pool has to be able to honour")

OFFERED = {"donations_accepted": True, "operator_fee_bp": 0}
card = app.donation_card(OFFERED, (("MinotaurX", HINT), ("X16RT", "")))
check("shown when the pool has an address to pay a donation to",
      "hidden" in card.split(">")[0], False)
says("and carries the operator's own command, prefixed", card,
     "--sv2-user=donate/1/ADDRESS.worker1")
says("with the copy button the rest of the page uses", card, "copy-command")
says("and the parsing rule, which is where an offer gets refused", card,
     "donate/0.5/")
# Under the label the card above gives the same command, so that a reader on
# the other algorithm does not copy this one.
says("under the algorithm it belongs to", card,
     '<span class="section-label">MinotaurX</span>')
check("only one worked command, since the prefix goes in the same place",
      card.count("copy-command"), 1)
check("the second algorithm's, when the first has no identity to prefix",
      '<span class="section-label">X16RT</span>' in app.donation_card(
          OFFERED, (("MinotaurX", "avian-miner --sv2=pool:3333"),
                    ("X16RT", HINT))), True)

hidden = app.donation_card({"donations_accepted": False},
                           (("MinotaurX", HINT),))
check("hidden when an offer would be logged and then dropped",
      "hidden" in hidden.split(">")[0], True)
check("hidden for a pool that does not report the field at all",
      "hidden" in app.donation_card(
          {}, (("MinotaurX", HINT),)).split(">")[0], True)
check("hidden when the pool could not be read",
      "hidden" in app.donation_card(
          None, (("MinotaurX", HINT),)).split(">")[0], True)
# Rendered either way, because app.js unhides it from a later snapshot
# without a reload, and cannot unhide markup that was never sent.
says("but rendered all the same, for app.js to unhide", hidden, 'id="donate"')

# No mining hint set is the default deployment: the operator published no
# command, and the identity is still the thing being explained.
bare = app.donation_card(OFFERED, (("MinotaurX", ""), ("X16RT", "")))
says("with no command to borrow, the identity alone is the example", bare,
     "--sv2-user=donate/1/ADDRESS.worker1")
check("and it wears no algorithm's label, because it belongs to neither",
      "section-label" in bare, False)

# html.escape, not string formatting: an operator's hint reaches this page
# from the environment and lands inside a <code>.
says("an operator's template is escaped, not pasted",
     app.donation_card(OFFERED, (("MinotaurX", "--sv2-user=<b>A</b>.w"),)),
     "&lt;b&gt;")


print()
print("the per-block address card")

per_block = app.per_block_card()
says("it is on the page, for the table's per-block mark to point at",
     per_block, 'id="per-block"')
says("it shows the identity in the form a wallet prints", per_block,
     "wpkh([fingerprint/84h/921h/0h]xpub.../0/*)#checksum.worker1")
says("and says where that string comes from", per_block, "listdescriptors")
check("it is never hidden, since it needs nothing from the operator",
      "hidden" in per_block.split(">")[0], False)
says("the receiving-chain caveat is on the page and not only in a doc",
     per_block, "/1/*")


print()
print("where a miner is told to connect")

check("the endpoint comes out of the operator's own command",
      app.stratum_endpoint(HINT), {"host": "pool", "port": 3333})
check("an unconfigured hint still says HOST, which is not a hostname",
      app.stratum_endpoint(
          "docker run --rm avian-miner --sv2=HOST:3333 --sv2-user=A.w"), None)
check("no hint at all is no endpoint", app.stratum_endpoint(""), None)
check("and a hint with no --sv2 in it is not guessed at",
      app.stratum_endpoint("avian-miner -a minotaurx -o stratum+tcp://x:1"),
      None)
check("a real host and port are read whole",
      app.stratum_endpoint("x --sv2=pool.example.org:3334 --sv2-user=A"),
      {"host": "pool.example.org", "port": 3334})


print()
print("the flight sheet, which is the same pool in somebody else's fields")

KEY = "9cZsf3kvbayTC4M2bamzCoHkmcSneX68fb7Yc3JEfwtEsk2cXDA"
_hint, app.MINING_HINT = app.MINING_HINT, HINT
_x16rt, app.MINING_HINT_X16RT = app.MINING_HINT_X16RT, ""
sheet = app.hiveos_card({"authority_public_key": KEY})
says("the pool URL carries the scheme that picks the protocol", sheet,
     "sv2://pool:3333")
says("and the Pass field carries the key, since there is no password", sheet,
     KEY)
# A literal in the sheet, and a percent sign in a Python format string.
# Printing WAL. WORKER_NAME there would look almost right and work on
# nobody's rig.
says("the wallet template survives being formatted", sheet,
     "%WAL%.%WORKER_NAME%")
says("and the miner's own notes are linked rather than copied", sheet,
     "doc/hiveos.md")

check("a pool with no key yet points at the card that will have one",
      KEY in app.hiveos_card({}), False)
says("and still gives the fields that do not depend on it",
     app.hiveos_card({}), "sv2://pool:3333")

# The same rule the rest of the page follows. A sheet filled in from the
# unconfigured template sends a rig at a host called HOST.
app.MINING_HINT = "docker run --rm avian-miner --sv2=HOST:3333 --sv2-user=A.w"
check("an unconfigured hint produces no sheet at all",
      app.hiveos_card({"authority_public_key": KEY}), "")
app.MINING_HINT = ""
app.MINING_HINT_X16RT = HINT.replace("pool:3333", "gpu.example:3334")
says("the x16rt hint is read when minotaurx has none",
     app.hiveos_card({}), "sv2://gpu.example:3334")
app.MINING_HINT, app.MINING_HINT_X16RT = _hint, _x16rt


print()
print("the package the sheet installs, which the page looks up")

check("the download link resolves to the release API",
      app.github_release_api(
          "https://github.com/cdonnachie/avian-miner/releases/latest"),
      "https://api.github.com/repos/cdonnachie/avian-miner/releases/latest")
# An operator serving their own tarball gets no lookup rather than a lookup
# against somebody else's repository, which is the whole reason this is
# derived from MINER_DOWNLOAD_URL instead of hardcoded.
check("a tarball served elsewhere resolves to no lookup at all",
      app.github_release_api("https://example.com/avian-miner.tar.gz"), "")
check("and neither does a GitHub URL that is not a latest release",
      app.github_release_api(
          "https://github.com/cdonnachie/avian-miner/issues"), "")
check("nor an empty download link",
      app.github_release_api(""), "")

# HiveOS splits a package name at the last hyphen, so the platform suffix on
# the ordinary Linux build makes its version read as x86_64 and its miner
# name read as avian-miner-1.2.0-linux. Choosing by that same rule means the
# page cannot offer a file HiveOS would refuse to install.
RELEASE = {"assets": [
    {"name": "avian-miner-1.2.0-linux-x86_64.tar.gz",
     "browser_download_url": "https://example.com/linux.tar.gz"},
    {"name": "avian-miner-1.2.0.tar.gz",
     "browser_download_url": "https://example.com/hive.tar.gz"},
]}
check("the asset HiveOS can read is the one picked",
      app.hiveos_asset(RELEASE), "https://example.com/hive.tar.gz")
check("a release carrying only the other one offers nothing",
      app.hiveos_asset({"assets": RELEASE["assets"][:1]}), "")
check("and so does a release document with nothing in it",
      app.hiveos_asset(None), "")
check("an asset whose link is not a plain http one is not offered",
      app.hiveos_asset({"assets": [
          {"name": "avian-miner-1.2.0.tar.gz",
           "browser_download_url": "javascript:alert(1)"}]}), "")

_hint, app.MINING_HINT = app.MINING_HINT, HINT
_found, app.HIVEOS_URL = app.HIVEOS_URL, "https://example.com/hive.tar.gz"
says("a resolved package becomes a field on the sheet",
     app.hiveos_card({}), "<dt>Installation URL</dt>")
says("and the note beside it says not to rename the file",
     app.hiveos_card({}), "Do not rename it")
app.HIVEOS_URL = ""
check("before the first lookup there is no empty field",
      "<dt>Installation URL</dt>" in app.hiveos_card({}), False)
says("and the card says where to look instead",
     app.hiveos_card({}), "Take the Installation URL from the release page")
app.HIVEOS_URL = _found
app.MINING_HINT = _hint


print()
print("the listing endpoint")

STATS = {
    "uptime_seconds": 600,
    "operator_fee_bp": 250,
    "donations_accepted": True,
    "miners": 2,
    "algorithms": [
        {"algorithm": "minotaurx", "upstream_connected": True,
         "channels": [{"estimated_hashrate": 1000.0},
                      {"estimated_hashrate": 500.5}]},
        {"algorithm": "x16rt", "upstream_connected": True, "channels": []},
    ],
}
CHAIN = {
    "tip_height": 5000,
    "network": {"height": 5006, "chain": "test", "algorithms": {
        "minotaurx": {"difficulty": 0.0001, "hashrate": 7100.0},
        "x16rt": {"difficulty": 0.2, "hashrate": 578969.8},
    }},
}
FOUND = {"minotaurx": {"total": 625, "recent": 12,
                       "last": {"hash": "ab", "height": 4999, "time": 1700}}}

api = app.pool_api(STATS, CHAIN, FOUND, now=2000)
algos = {a["algorithm"]: a for a in api["algorithms"]}

check("the hash rate is the sum of the channels on that algorithm",
      algos["minotaurx"]["hashrate"], 1500.5)
check("and the total is the sum of the algorithms", api["hashrate"], 1500.5)
check("channels are counted as workers", algos["minotaurx"]["workers"], 2)
check("and under miners too, since this pool cannot tell them apart",
      algos["minotaurx"]["miners"], 2)
check("an algorithm nobody is mining is reported, not omitted",
      algos["x16rt"]["workers"], 0)
# A typed consumer reads this into a float, and an idle algorithm is the one
# place a sum of nothing could hand it an integer instead.
check("and its idle hash rate is still a number of the same kind",
      isinstance(algos["x16rt"]["hashrate"], float), True)
check("the fee is a percentage, not basis points", api["fee_percent"], 2.5)
check("solo is the scheme, and there is no threshold to reach",
      (api["payout_scheme"], api["minimum_payout"]), ("SOLO", 0))
check("what the chain is asking comes from the resolver",
      algos["x16rt"]["network_difficulty"], 0.2)
check("so does the height", api["network_height"], 5006)
check("blocks come from the stored verdicts, not the pool's counters",
      (algos["minotaurx"]["blocks_found"],
       algos["minotaurx"]["blocks_found_24h"]), (625, 12))
check("an algorithm that has found nothing says zero, since the record said so",
      (algos["x16rt"]["blocks_found"], algos["x16rt"]["blocks_found_24h"]),
      (0, 0))
# The other way round: nothing read is a silence, because a listing showing
# 0 blocks for a pool whose record is unreadable is showing a pool that
# looks dead and is not.
unread = app.pool_api(STATS, CHAIN, None, now=2000)
check("but with no record to read, nothing is claimed about blocks",
      (unread["blocks_found_24h"],
       unread["algorithms"][0]["blocks_found"]), (None, None))
check("the newest block of any algorithm is the pool's last",
      api["last_block"]["height"], 4999)
check("and the window those counts cover is stated",
      api["found_window_seconds"], 86400)

# Every number below is one an aggregator would print. A zero where the
# truth is "could not be read" is the failure worth guarding: it draws a
# pool with nobody on it, which is a thing that really happens, so nobody
# would go looking.
down = app.pool_api(None, None, None, now=2000)
check("an unreachable pool says so", down["pool_reachable"], False)
check("and reports no hash rate rather than none of it", down["hashrate"], None)
check("no workers rather than zero workers", down["workers"], None)
check("no fee rather than a free pool", down["fee_percent"], None)
check("but still says which coin and chain it is",
      (down["coin"], down["chain"]), ("AVN", "testnet"))
check("and when it was asked", down["updated"], 2000)

# The resolver is optional: RESOLVER_BLOCKS empty drops the feature, and the
# pool-side figures have to survive that.
half = app.pool_api(STATS, None, FOUND, now=2000)
check("a stack with no resolver still reports the pool",
      half["hashrate"], 1500.5)
check("and says nothing about the chain rather than zero",
      (half["network_height"],
       half["algorithms"][0]["network_difficulty"]), (None, None))

# A pool from before e6354d2 does not report the fee. The same silence as
# the page: a listing site printing 0% for it would be making it up.
older = app.pool_api({"algorithms": []}, CHAIN, {}, now=2000)
check("a pool that does not state its fee has none stated for it",
      older["fee_percent"], None)
check("and no donation claim made on its behalf",
      older["donations_accepted"], None)


print()
print("the same pool, in a listing site's own shape")

mps = app.mps_stats(app.pool_api(STATS, CHAIN, FOUND, now=2000))
check("keyed by algorithm, which is what two entries for one coin differ by",
      sorted(mps), ["minotaurx", "x16rt"])
one = mps["minotaurx"]
check("the coin is named by symbol", one["config"]["symbol"], "AVN")
check("and by the name a listing prints",
      one["config"]["displayname"], "Avian")
check("the algorithm is stated inside the entry as well as keying it",
      one["config"]["algorithm"], "minotaurx")
check("the fee is a percentage, under the name this format uses",
      one["config"]["recipientFee"], 2.5)
check("solo pays in the coinbase, so there is no minimum to reach",
      one["config"]["minPayment"], 0)
check("and nothing here is merge mined",
      (one["config"]["isMerge"], one["config"]["mergeCoins"]), (False, []))
check("the hash rate is the one /api/pool publishes, not a second sum",
      one["hashrate"], 1500.5)
check("the chain's own figures sit under network",
      (one["network"]["difficulty"], one["network"]["hashrate"],
       one["network"]["height"]), (0.0001, 7100.0, 5006))
check("and the channel count under status, twice",
      (one["status"]["miners"], one["status"]["workers"]), (2, 2))
check("an algorithm nobody is mining is listed, not omitted",
      mps["x16rt"]["hashrate"], 0.0)
# The one place this format and /api/pool differ on purpose. There is no null
# in this shape anywhere else, so an entry of zeros would read as a real
# answer, and a pool listing drawing a pool with nobody on it is how a working
# pool gets passed over.
check("an unreachable pool is no pools, not pools full of zeros",
      app.mps_stats(app.pool_api(None, None, None, now=2000)), {})
# A pool older than e6354d2 does not state its fee. Printing 0 for it would
# be printing a figure a miner would act on, which nobody checked.
check("a pool that does not state its fee has none stated for it here either",
      app.mps_stats(app.pool_api({"algorithms": [
          {"algorithm": "minotaurx", "channels": []}]}, CHAIN, {}, now=2000)
      )["minotaurx"]["config"]["recipientFee"], None)

LISTED = {"minotaurx": {"confirmed": [{"time": 1700, "height": 4999}],
                        "pending": [{"time": 1800, "height": None}]}}
blocks = app.mps_blocks(LISTED)
check("block times are milliseconds in this format, where ours are seconds",
      blocks["minotaurx"]["confirmed"][0]["time"], 1700000)
check("the height is carried across as it stands",
      blocks["minotaurx"]["confirmed"][0]["height"], 4999)
# Dropping it would under-report what the pool found, which is the one thing
# a listing must not do. The height arrives with the verdict.
check("a block with no height yet is still published, without one",
      blocks["minotaurx"]["pending"], [{"time": 1800000, "height": None}])
check("an algorithm with neither list gets both, empty",
      app.mps_blocks({"x16rt": {}}), {"x16rt": {"pending": [],
                                                "confirmed": []}})
check("and no record to read is an empty object", app.mps_blocks(None), {})


print("why the pool is not there, which has two opposite answers")

# From the socket the two look identical, and they ask opposite things of a
# reader: one is "go and look at the pool", the other is "wait".
def why(sync):
    return app.unreachable_message({"network": {"sync": sync}})


check("no resolver to ask reads as a fault, not as a sync",
      app.unreachable_message(None),
      ("Cannot reach the pool: its stats endpoint is not answering. "
       "Displayed data may be stale.", False))
check("and so does a resolver that would not answer the question",
      why(None)[1], False)
check("a node that is up to date reads as a fault",
      why({"catching_up": False, "blocks": 12, "headers": 12})[1], False)
check("a catching-up node says so instead",
      why({"catching_up": True, "blocks": 412009, "headers": 5363993}),
      ("The node is catching up with the chain (block 412,009 of 5,363,993),"
       " so the pool has no work to serve yet.", True))
# Headers stay at 0 for the whole of presynchronisation, which is the better
# part of an hour on this chain. "block 0 of 0" would read as broken.
check("presynchronising says that rather than counting to zero",
      why({"catching_up": True, "blocks": 0, "headers": 0}),
      ("The node is catching up with the chain and is still collecting"
       " headers, so the pool has no work to serve yet.", True))
# And then headers climb while blocks stays at 0, where a fraction would
# print "block 0 of 310,991" and, five seconds later, "block 0 of 342,991":
# a stuck numerator and a receding target, for two hours.
check("collecting headers counts the headers, not a fraction of them",
      why({"catching_up": True, "blocks": 0, "headers": 310991}),
      ("The node is catching up with the chain and is still collecting"
       " headers (310,991 so far), so the pool has no work to serve yet.",
       True))
check("and the fraction comes back as soon as a block has connected",
      why({"catching_up": True, "blocks": 1, "headers": 5363993})[0],
      "The node is catching up with the chain (block 1 of 5,363,993),"
      " so the pool has no work to serve yet.")
check("and so does a sync with no numbers in it at all",
      why({"catching_up": True})[0].endswith(
          "still collecting headers, so the pool has no work to serve yet."),
      True)
check("a sync field that is not an object is not a sync",
      why("yes")[1], False)


print()
print("where the pool says it is")

# The row exists only when there is something to put in it. A deployment
# nobody is choosing between has nothing to say here.
check("nothing said is no row at all", app.location_spec(""), "")
check("and neither is a value that is only whitespace",
      app.location_spec("   \n  "), "")
spec = app.location_spec("  Toronto,\n  Canada ")
check("a place wrapped across two lines in a .env arrives as one",
      "<dd>Toronto, Canada</dd>" in spec, True)
check("labelled, because the point of it is a reader who does not know YYZ",
      "<dt>Location</dt>" in spec, True)
# Configuration, escaped and never markup, like the operator's note: an
# operator who can put a tag in this will one day do it by accident.
check("an ampersand in a place name is text",
      "Vancouver &amp; district" in app.location_spec("Vancouver & district"),
      True)
check("and so is a tag",
      "<script>" in app.location_spec("<script>x</script>"), False)
# Dropped rather than cut short, for the reason the operator's note is: a
# place name stopping mid-word is worse than a page that does not say.
check("too long for the column is left off",
      app.location_spec("T" * (app.POOL_LOCATION_MAX + 1)), "")
check("and the longest that fits is kept",
      "<dd>%s</dd>" % ("T" * app.POOL_LOCATION_MAX)
      in app.location_spec("T" * app.POOL_LOCATION_MAX), True)


print()
print("which node the pool is on")

# The same rule as the location: a row when there is something to say.
check("nothing heard from the resolver is no row at all",
      app.node_spec(None), "")
spec = app.node_spec(("Avian", "5.0.6"))
check("the release the node reported is the figure",
      ">Avian 5.0.6</dd>" in spec, True)
check("under a label that says what it is a version of",
      "<dt>Node</dt>" in spec, True)
# The resolver has already checked both. This is the service with the
# published port, so it does not print on another container's say-so.
check("a version that is not a version is not printed",
      app.node_spec(("Avian", "<script>")), "")
check("and neither is a name that is not a name",
      app.node_spec(("<b>", "5.0.6")), "")
check("half an answer is no answer", app.node_spec(("Avian", None)), "")
check("the listing endpoint says it in the same words",
      app.pool_api(STATS, dict(CHAIN, network=dict(
          CHAIN["network"], node={"name": "Avian", "version": "5.0.6"})),
          FOUND)["node"], "Avian 5.0.6")
check("and says nothing for a resolver that has not",
      app.pool_api(STATS, CHAIN, FOUND)["node"], None)


print()
print("what /healthz answers")

# A fixed clock, so the test is about the shape and not about now.
health = json.loads(app.health_body(1793903400))
check("a status a watcher can read", health["status"], "ok")
# The clock is the whole reason this is not the word "ok": a status cannot
# tell a live answer from one a proxy or a browser kept.
check("the service's own clock", health["timestamp"], 1793903400)
check("whole seconds, not a float",
      isinstance(health["timestamp"], int), True)
# One line, so a log or a shell loop can hold the answer as it is.
check("one line", app.health_body(1).count("\n"), 1)
# Called with no clock it reads the real one, which has to be later than the
# day this was written or it is not reading a clock at all.
check("and with no clock given, the real one",
      json.loads(app.health_body())["timestamp"] > 1762000000, True)


print()
if FAILED:
    print("%d FAILED" % len(FAILED))
    for line in FAILED:
        print("  " + line)
    sys.exit(1)
print("all passed")
