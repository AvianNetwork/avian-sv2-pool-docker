#!/usr/bin/env python3
"""A read-only page over the pool's stats JSON.

  GET /             an HTML page that polls /api/stats
  GET /api/stats    the pool's JSON, passed through
  GET /api/history  what those numbers were, from the sampler in history.py
  GET /api/blocks   what became of them, from the resolver, passed through
  GET /api/pool     this pool in one object, for a listing site to poll
  GET /api/mps/stats   the same numbers, and
  GET /api/mps/blocks  the same blocks, in the shape MiningPoolStats reads
  GET /assets/..    the Avian Network brand files, from a fixed table

The pool does not emit HTML, by design, so the rendering lives here. And the
pool's stats port is not published, so the browser cannot reach it directly;
this service is the only thing that can, which is why it proxies rather than
letting the page fetch across. It is also the only thing that can sample
them, which is why the recorded history lives here and not in the pool.

What this service deliberately cannot do is ask the node anything. It holds no
RPC credentials, and the resolver exists so that it does not have to: the one
container that may use RPC has no published port, and this one reads its
answers over HTTP like everything else it reads. The credential is the
control, not the network, because every container here shares a subnet.

Python's standard library only. A deployment should not need a package index
to be reachable to serve one page.
"""

import hashlib
import html
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import history
import settings as pool_settings

POOL_STATS = os.environ.get("POOL_STATS", "http://pool:3334/stats")
# The resolver's verdicts. Empty drops the feature: the page stops showing
# what became of a submitted block, and nothing else changes.
RESOLVER_BLOCKS = os.environ.get("RESOLVER_BLOCKS",
                                 "http://resolver:3335/blocks")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "8080"))
MINING_HINT = os.environ.get("MINING_HINT", "")
MINING_HINT_X16RT = os.environ.get("MINING_HINT_X16RT", "")
# What an aggregator prints beside the numbers. Empty is not a failure: the
# endpoint leaves the field out, and whoever is listing the pool already
# knows what they typed into their own form.
POOL_NAME = os.environ.get("POOL_NAME", "").strip()
POOL_URL = os.environ.get("POOL_URL", "").strip()
# Where this pool is, said the way a reader would say it. The airport code in
# a hostname is an answer only to somebody who already lives near it, and the
# one thing a miner choosing between two of these is choosing on is distance.
POOL_LOCATION = os.environ.get("POOL_LOCATION", "")
MINER_DOWNLOAD_URL = os.environ.get("MINER_DOWNLOAD_URL", "")
OPERATOR_NOTE = os.environ.get("OPERATOR_NOTE", "")
# A pool on its miners' own node, as in the Umbrel app: the page drops the case for a
# solo pool and the wording meant for strangers' deployments
HOME_POOL = os.environ.get("HOME_POOL", "").strip() == "1"
POOL_TIMEOUT = float(os.environ.get("POOL_TIMEOUT", "5"))

ASSET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")

# Which network's identity the page wears. Only testnet and mainnet have one;
# testnet4, signet and regtest are test chains and wear the testnet identity,
# which is what anything that is not exactly "mainnet" gets.
NETWORK = ("mainnet" if os.environ.get("NETWORK", "").strip().lower() == "mainnet"
           else "testnet")

# Everything on the page that differs by network, in one place, applied in one
# pass. The brand guidelines forbid mixing the two identities in a single
# context because the colour is what tells somebody which chain they are
# looking at - and the same argument applies to the words, only harder. A page
# in the wrong colour is confusing; a page telling a mainnet miner their coins
# are "worth nothing" is a lie about money. Keeping the palette, the marks,
# the badge and the copy in one dict is what makes it impossible to ship one
# network's colours with the other's wording.
BRAND = {
    "testnet": {
        "NETWORK": "testnet",
        "TITLE": "Avian Network Testnet, Stratum v2 pool",
        "BADGE": "Testnet",
        "EYEBROW": "Avian Network / Testnet",
        "WORDMARK": "wordmark-testnet-gradient.svg",
        "LOGOMARK": "logomark-testnet.svg",
        "COIN_NOTE": "Testnet AVN only, and worth nothing.",
        "CHAIN_PHRASE": "the Avian Network testnet",
        "ADDRESS_WORD": "testnet address",
        "FOOTER_COINS": "Coins mined here are testnet AVN and are worth " "nothing.",
    },
    "mainnet": {
        "NETWORK": "mainnet",
        "TITLE": "Avian Network, Stratum v2 pool",
        "BADGE": "Mainnet",
        "EYEBROW": "Avian Network / Mainnet",
        "WORDMARK": "wordmark-gradient.svg",
        "LOGOMARK": "logomark-gradient.svg",
        "COIN_NOTE": "<br/><br/>This is real AVN. Double-check your "
        "<code>--sv2-user</code> address before mining. Rewards "
        "go to the address you provide, and payments cannot be reversed or redirected.",
        "CHAIN_PHRASE": "the Avian Network",
        "ADDRESS_WORD": "address",
        "FOOTER_COINS": "Coins mined here are real AVN.",
    },
}[NETWORK]

# An explicit table rather than a directory walk, so there is no user-supplied
# path to join and therefore nothing to traverse out of. Adding a file here is
# the only way to publish one. See web/assets/README.md for where they come
# from and why they are the testnet variants.
ASSET_FILES = {
    # The marks for this network only. The other network's are not in the
    # table, so they are not merely unused: they are unreachable, and a
    # deployment cannot be talked into serving the wrong identity by a url.
    "/assets/%s" % BRAND["WORDMARK"]:
        (BRAND["WORDMARK"], "image/svg+xml"),
    "/assets/%s" % BRAND["LOGOMARK"]:
        (BRAND["LOGOMARK"], "image/svg+xml"),
    # The white wordmark carries no colour and so asserts no network. It is
    # the dark-theme mark on both, which is why it has no network in its name.
    "/assets/wordmark-white.svg":
        ("wordmark-white.svg", "image/svg+xml"),
    # Discord's and GitHub's own marks, as they supply them. Both owners ask
    # that the mark be used unaltered and offer a black and a white version
    # for exactly this reason, so both ship and the theme picks one.
    "/assets/discord-symbol-black.svg":
        ("discord-symbol-black.svg", "image/svg+xml"),
    "/assets/discord-symbol-white.svg":
        ("discord-symbol-white.svg", "image/svg+xml"),
    "/assets/github-invertocat-black.svg":
        ("github-invertocat-black.svg", "image/svg+xml"),
    "/assets/github-invertocat-white.svg":
        ("github-invertocat-white.svg", "image/svg+xml"),
    # The pool's own card image, which is not Avian's. The page wears the
    # network's marks, as the rest of this table says; this is the one place
    # the pool speaks for itself, because a link posted somewhere else has
    # to introduce a pool nobody there has heard of. Mainnet only, for the
    # same reason as everything above it: the artwork is mainnet's colours.
    #
    # A scaled copy and not the master beside it. A 1.7 MiB preview is one
    # some chat clients will not fetch at all, and no card draws the pixels
    # past 1200 wide. web/assets/README.md says how it was made.
    "/assets/avian-sv2-banner-og.jpg":
        ("avian-sv2-banner-og.jpg", "image/jpeg"),
    "/assets/fonts/Inter-Variable.woff2":
        ("fonts/Inter-Variable.woff2", "font/woff2"),
    "/assets/fonts/RobotoMono-Variable.woff2":
        ("fonts/RobotoMono-Variable.woff2", "font/woff2"),
    # uPlot, vendored. Served from here like everything else, because the
    # policy below is script-src 'self' and a CDN would mean naming an origin
    # that is allowed to run code on this page. web/assets/README.md says
    # which version and where it came from.
    "/assets/uplot.css": ("uplot.css", "text/css; charset=utf-8"),
    "/assets/uplot.js": ("uplot.js", "text/javascript; charset=utf-8"),
    "/assets/app.css": ("app.css", "text/css; charset=utf-8"),
    "/assets/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/assets/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/assets/settings.js": ("settings.js", "text/javascript; charset=utf-8"),
    # Confetti and a banner when a block this browser has not seen is found
    "/assets/celebrate.js": ("celebrate.js", "text/javascript; charset=utf-8"),
    # The Umbrel app's icon, the tab icon under HOME_POOL. Not an Avian brand file.
    "/assets/pool-icon.png": ("pool-icon.png", "image/png"),
    # The app's banner, above the intro under HOME_POOL. Same source as the icon.
    "/assets/pool-banner.jpg": ("pool-banner.jpg", "image/jpeg"),
}


def load_assets():
    """Reads the brand files into memory. About 100 KiB in total."""
    loaded = {}
    for route, (relative, content_type) in ASSET_FILES.items():
        path = os.path.join(ASSET_DIR, *relative.split("/"))
        try:
            with open(path, "rb") as handle:
                loaded[route] = (handle.read(), content_type)
        except OSError as exc:
            # Said out loud, and not fatal: a page with no logo is still a
            # working page, and refusing to start would take the stats with
            # it. The healthcheck would then fail over a missing image.
            print("web: brand asset %s is missing: %s" % (path, exc), flush=True)
    return loaded


ASSETS = load_assets()


def asset_url(route):
    """A url for one of our own assets, with a hash of its contents.

    The logos and the typefaces cannot change without a rebuild, so they
    are served immutable and for a day and the url can be plain. app.css
    and app.js change whenever this service does, and a browser holding a
    stale copy of either gets a page that looks right and behaves like the
    build before it - which is the worst way to find out. So their urls
    carry a hash, and a rebuild changes the url rather than hoping
    something revalidates. do_GET strips the query before matching, so one
    entry in ASSET_FILES still answers for every version of it.
    """
    body = (ASSETS.get(route) or (b"",))[0]
    return "%s?v=%s" % (route.lstrip("/"),
                        hashlib.sha256(body).hexdigest()[:12])


UPLOT_CSS_URL = asset_url("/assets/uplot.css")
UPLOT_JS_URL = asset_url("/assets/uplot.js")
CSS_URL = asset_url("/assets/app.css")
JS_URL = asset_url("/assets/app.js")
THEME_URL = asset_url("/assets/theme.js")
SETTINGS_JS_URL = asset_url("/assets/settings.js")
CELEBRATE_URL = asset_url("/assets/celebrate.js")

# Base58, which is what the pool emits. Checked before the key goes anywhere
# near a command someone will paste into a shell: the pool is ours and this is
# not expected to matter, but a key is only ever this alphabet, so anything
# else is a bug or worse and there is no reason to render it.
AUTHORITY_KEY = re.compile(r"\A[1-9A-HJ-NP-Za-km-z]{32,64}\Z")


def fetch_stats():
    """The pool's stats, or None. Never raises: the page renders either way."""
    try:
        with urllib.request.urlopen(POOL_STATS, timeout=POOL_TIMEOUT) as res:
            return json.loads(res.read(1024 * 1024))
    except (urllib.error.URLError, socket.timeout, OSError, ValueError):
        return None


def fetch_blocks():
    """The resolver's verdicts, or None. Never raises, like fetch_stats.

    None covers both "there is no resolver" and "it could not be read", which
    the caller treats the same way: the page says nothing about what became of
    a block rather than guessing, and the sampler writes no row.
    """
    if not RESOLVER_BLOCKS:
        return None
    try:
        with urllib.request.urlopen(RESOLVER_BLOCKS,
                                    timeout=POOL_TIMEOUT) as res:
            return json.loads(res.read(1024 * 1024))
    except (urllib.error.URLError, socket.timeout, OSError, ValueError):
        return None


def unreachable_message(chain):
    """Why the pool's stats could not be read, in a form a reader can act on.

    "Cannot reach the pool" is true about the socket and wrong about the
    situation whenever the node is catching up: the pool binds nothing until
    it is given a template and the node gives none during initial block
    download, so an absent pool there is the stack working. The difference
    between the two messages is the difference between waiting and
    debugging.

    A sync has three states and they do not share a sentence. Nothing is
    known during presynchronisation, headers arrive before any block does,
    and only once the first block connects is there a numerator worth
    printing against a denominator.

    Returns the sentence and whether it describes waiting rather than a
    fault, because the page colours those differently and a red banner for
    an expected state teaches a reader to ignore the red banner that counts.
    """
    sync = ((chain or {}).get("network") or {}).get("sync")
    sync = sync if isinstance(sync, dict) else {}
    if not sync.get("catching_up"):
        return ("Cannot reach the pool: its stats endpoint is not answering. "
                "Displayed data may be stale."), False
    blocks, headers = sync.get("blocks"), sync.get("headers")
    known = isinstance(blocks, int) and isinstance(headers, int)
    if known and blocks > 0 and headers > 0:
        where = " (block {:,} of {:,})".format(blocks, headers)
    elif known and headers > 0:
        # Header synchronisation. blocks stays at 0 until every header is in,
        # and headers is how many have arrived rather than how many there
        # are, so "block 0 of 310,991" pins the numerator at zero and walks
        # the denominator upward: a reader watches a target recede while the
        # count never moves, which is the opposite of what is happening.
        # Report the one number that is going up and say what it is.
        where = " and is still collecting headers ({:,} so far)".format(
            headers)
    else:
        # Presynchronisation, where the node knows neither number yet.
        where = " and is still collecting headers"
    return ("The node is catching up with the chain" + where +
            ", so the pool has no work to serve yet."), True


def mining_command(stats, hint=None):
    """A mining hint with the pool's own authority key written into it.

    The key is generated into the pool's volume on first start, so it cannot
    be a literal in compose.yaml and the page is the only place that knows it.
    Printing a command without it hands every visitor an unauthenticated
    connection and a miner that warns about it on every start, directly under
    a card telling them to pass the flag.
    """
    if hint is None:
        hint = MINING_HINT
    if not hint:
        return ""
    key = (stats or {}).get("authority_public_key") or ""
    if not AUTHORITY_KEY.match(key) or "--sv2-authority" in hint:
        # No key yet, or the operator already wrote one in. Either way the
        # template is printed as given rather than half-filled.
        return hint
    flag = "--sv2-authority=%s" % key
    # Before --sv2-user, so the command reads in the order the page explains
    # it: where, who to trust, who to pay. Appended if the operator's template
    # has no --sv2-user to sit in front of.
    if "--sv2-user" in hint:
        return hint.replace("--sv2-user", flag + " --sv2-user", 1)
    return "%s %s" % (hint, flag)


# The miner's own HiveOS notes, which cover everything on a flight sheet
# that is not this pool's to answer: what the tarball must be called, which
# algorithm wants a GPU, how the cards are numbered, where the log is.
# Hardcoded to the same repository the footer links, for the same reason.
HIVEOS_DOC = ("https://github.com/cdonnachie/avian-miner/blob/master/"
              "doc/hiveos.md")

# The package's own URL, resolved from the release MINER_DOWNLOAD_URL points
# at. Written by the refresher thread below and read by the card.
#
# A plain rebind rather than a lock. CPython rebinds a module global
# atomically, the thread is the only writer, and a reader gets either the
# previous URL or the new one, both of which are whole. Empty until the
# first lookup succeeds, which is what the card's fallback is for.
HIVEOS_URL = ""

# HiveOS's rule for reading a package name, used here to pick the asset it
# will accept. From the miner's doc/hiveos.md: the name splits at the last
# hyphen, what comes before is the miner and what comes after is the
# version. So avian-miner-1.2.0.tar.gz is the one, and
# avian-miner-1.2.0-linux-x86_64.tar.gz is not, because its last hyphen
# yields x86_64. Selecting by the same rule HiveOS will apply means the page
# cannot offer a file HiveOS would reject.
HIVEOS_VERSION = re.compile(r"^v?[0-9]+(\.[0-9]+)*$")
HIVEOS_OWNER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
HIVEOS_REFRESH_SECONDS = 3600


def github_release_api(url):
    """The API endpoint behind a GitHub "latest release" page, or "".

    Derived from MINER_DOWNLOAD_URL rather than hardcoded, so an operator who
    points that at their own fork gets their own package in the card and one
    who points it at a tarball on their own server gets no lookup at all,
    which is the right answer for both without another variable to set.
    """
    parts = urllib.parse.urlsplit(safe_url(url))
    if parts.netloc.lower() not in ("github.com", "www.github.com"):
        return ""
    path = [p for p in parts.path.split("/") if p]
    if len(path) != 4 or path[2:] != ["releases", "latest"]:
        return ""
    if not (HIVEOS_OWNER.match(path[0]) and HIVEOS_OWNER.match(path[1])):
        return ""
    return ("https://api.github.com/repos/%s/%s/releases/latest"
            % (path[0], path[1]))


def hiveos_asset(release):
    """The URL of the asset HiveOS can install, from a release document.

    Empty for a release that has no such asset, which is not a failure worth
    reporting: it is what an older release looks like, and the card falls
    back to telling a reader where to look.
    """
    for asset in (release or {}).get("assets") or []:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name") or ""
        if not name.endswith(".tar.gz"):
            continue
        miner, _, version = name[:-len(".tar.gz")].rpartition("-")
        if not miner or not HIVEOS_VERSION.match(version):
            continue
        url = safe_url(asset.get("browser_download_url") or "")
        if url:
            return url
    return ""


def fetch_hiveos(api):
    """One lookup, or "" for any failure at all.

    A User-Agent, because GitHub answers 403 to a request without one and
    that would be a silent and permanent empty card.
    """
    try:
        request = urllib.request.Request(api, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "avian-sv2-web",
        })
        with urllib.request.urlopen(request, timeout=POOL_TIMEOUT) as res:
            return hiveos_asset(json.loads(res.read(1024 * 1024)))
    except (urllib.error.URLError, socket.timeout, OSError, ValueError):
        return ""


def hiveos_refresher(api, every=HIVEOS_REFRESH_SECONDS):
    """Keep HIVEOS_URL current, in a thread and never inside a request.

    This is the one outbound call this service makes, and it is worth being
    deliberate about: everything else here talks to the pool and the
    resolver on the private network, and the image carries its own fonts so
    that the page needs no CDN. A release URL is the one fact the stack
    cannot know by itself, and the alternative was a page that tells a rig
    operator to go and find it.

    Nothing waits on it. A lookup inside a request would put GitHub's
    availability in the path of a page render, which is exactly the trade
    this avoids: the card shows what the last success found, or the fallback
    if there has not been one yet.
    """
    global HIVEOS_URL
    while True:
        found = fetch_hiveos(api)
        if found:
            HIVEOS_URL = found
        # Five minutes while there is nothing to show, an hour once there
        # is. GitHub allows sixty unauthenticated calls an hour per address
        # and the impatient case is twelve of them.
        time.sleep(every if HIVEOS_URL else 300)


def hiveos_card(stats):
    """The flight sheet fields only this pool can fill in.

    Not a HiveOS guide, deliberately. The miner ships one, it is longer and
    better than anything that would fit here, and it changes when the package
    changes while this page cannot. What a rig operator cannot get from it is
    where this pool is and which key authenticates it, and those are the two
    fields a sheet will not work without.

    It earns a card of its own rather than a line in the hint because the
    command above is a command: a HiveOS operator has nowhere to paste one,
    and the three values inside it go in three different boxes.

    Nothing at all when the operator's own hint carries no host, by the same
    rule the rest of the page follows: a flight sheet pointing at HOST:3333
    is worse than no flight sheet.
    """
    endpoint = (stratum_endpoint(MINING_HINT)
                or stratum_endpoint(MINING_HINT_X16RT))
    if not endpoint:
        return ""
    key = (stats or {}).get("authority_public_key") or ""
    # Filled here when the pool has published one, and kept in step by app.js
    # from there, like the card above it: a pool restarted under an open page
    # has a new key, and a sheet set up from a stale one fails a handshake
    # with nothing on screen to explain why.
    shown = (html.escape(key) if AUTHORITY_KEY.match(key)
             else "the authority key above")
    # The package, when the last lookup found one. HiveOS fills the Miner
    # name field in from this URL, so giving it here fills in two of the
    # four fields a sheet needs rather than one.
    if HIVEOS_URL:
        install = ('<dt>Installation URL</dt><dd><code>%s</code></dd>'
                   % html.escape(HIVEOS_URL))
        note = ('The Installation URL above is the current package, from '
                'the release the download link points at. Do not rename it: '
                'HiveOS reads the miner name and the version out of that '
                'file name.')
    else:
        install = ''
        note = ('Take the Installation URL from the release page. HiveOS '
                'reads the miner name and the version out of the file name, '
                'so the name changes with every release and no fixed link '
                'can name it.')
    return (
        '<div class="card wide" id="hiveos"><b>On HiveOS</b><br>'
        '<span class="note">A flight sheet with <b>Miner: Custom</b>. These '
        'are the fields this pool decides. The rest of the sheet belongs to '
        'the miner, whose own notes cover the package, the algorithms and '
        'the per card stats.</span>'
        '<dl class="fields">'
        '%s'
        '<dt>Pool URL</dt><dd><code>sv2://%s:%d</code></dd>'
        '<dt>Pass</dt><dd><code id="hive-pass">%s</code></dd>'
        '<dt>Wallet and worker template</dt>'
        '<dd><code>%%WAL%%.%%WORKER_NAME%%</code></dd>'
        '<dt>Hash algorithm</dt><dd><code>x16rt</code> for GPUs, '
        '<code>minotaurx</code> for CPUs</dd>'
        '</dl>'
        '<span class="note">Stratum v2 has no password, so Pass carries the '
        'authority key instead of one. %s</span><br>'
        '<a class="miner-link" href="%s" target="_blank" '
        'rel="noopener noreferrer">%sHiveOS setup</a></div>'
        % (install, html.escape(endpoint["host"]), endpoint["port"], shown,
           note, html.escape(HIVEOS_DOC, quote=True), icon("globe")))


def percent(bp):
    """Basis points as a percentage, which is how a reader counts.

    Hundredths of a percent is what the pool and the miner both pass around,
    and 150 on a page is a number nobody can read without being told the
    unit. Two decimals always, because that is the resolution: trimming them
    would print 2% for 200 and for 199.
    """
    return "%d.%02d%%" % (bp // 100, bp % 100)


def fee_note(stats):
    """One sentence about the operator's cut, or nothing at all.

    Nothing when the pool did not say, which is an older pool and not a pool
    that takes nothing. Silence has to stay silence here: the alternative is
    this page assuring a visitor their whole reward is theirs on no evidence,
    and being wrong about it on exactly the deployment that does take a cut.
    Published since avian-sv2 e6354d2.
    """
    raw = (stats or {}).get("operator_fee_bp")
    if raw is None:
        return ""
    try:
        bp = int(raw)
    except (TypeError, ValueError):
        return ""
    if bp <= 0:
        return "This pool takes no fee of its own."
    return ("This pool takes %s of each block found, paid to the operator in "
            "the same coinbase." % percent(bp))


# One worked example, not the operator's own number: what to put here is the
# miner's decision, and a page that filled in a figure would be asking for
# that one.
DONATION_EXAMPLE = "1"


def donate_command(command, share=DONATION_EXAMPLE):
    """A mining command with a donate/ prefix written into its identity.

    "" when there is nothing to write into: an operator template with no
    --sv2-user to prefix, or one that already donates, in which case the
    command above this card is the example and a second copy of it is not.
    """
    if not command or "--sv2-user=" not in command or "donate/" in command:
        return ""
    return command.replace("--sv2-user=", "--sv2-user=donate/%s/" % share, 1)


def donation_card(stats, commands=()):
    """How to leave the operator a cut, and whether to invite it at all.

    Rendered either way and hidden unless the pool reports somewhere to send
    one, because the two facts come from different places: the markup is
    built here from the operator's own mining hint, and whether an offer
    would be paid is the pool's to say. With no fee address the pool logs an
    offer and pays the miner the lot, so a page that invited one would be
    inviting something it cannot honour; app.js keeps the card in step from
    there, so a pool reconfigured under an open page stops inviting it.
    """
    accepted = (stats or {}).get("donations_accepted") is True
    # The first of the operator's commands that can carry a prefix, under the
    # same label the card above gives it. One worked copy and not one per
    # algorithm: the prefix goes in the same place in either, so the second
    # would say nothing the first did not, and the label is what stops a
    # reader on the other algorithm from copying the wrong line.
    label, example = "", ""
    for label, command in commands:
        example = donate_command(command)
        if example:
            break
    if not example:
        label = ""
        example = "--sv2-user=donate/%s/ADDRESS.worker1" % DONATION_EXAMPLE
    return (
        '<div class="card wide" id="donate"%s><b>Leave the operator a '
        'cut</b><br>'
        '<span class="note">Optional, and it costs nothing unless you find a '
        'block. Put <code>donate/&lt;percent&gt;/</code> in front of your '
        'address and the coinbase of a block you find carries a second '
        'output for that share, paid by consensus to the operator in the '
        'same transaction that pays you the rest. Nothing is held here '
        'either way, and a block somebody else finds is not yours to give '
        'from.</span>'
        '<div class="mining-hint">%s'
        '<div class="command-line"><code tabindex="0">%s</code>'
        '<button class="copy-command" type="button" title="Copy donating '
        'command" aria-label="Copy donating command" hidden>&#x29c9;</button>'
        '</div><span class="copy-status note" role="status"></span></div>'
        '<span class="note">Any share from 0 to 100 percent with up to two '
        'decimal places: <code>donate/2/</code> and <code>donate/0.5/</code> '
        'both parse, <code>donate/.5/</code> is refused along with the '
        'channel. The table above marks a donating worker with a gift, grey '
        'if the pool has nowhere to send it.</span></div>'
        % ("" if accepted else " hidden",
           ('<span class="section-label">%s</span><br>' % html.escape(label)
            if label else ""),
           html.escape(example)))


def per_block_card():
    """How to be paid a fresh address for every block.

    Always rendered: unlike a donation it needs nothing from the operator, so
    there is no pool configuration for the page to check before inviting it.
    The example is the identity alone and not a worked copy of the operator's
    command, because the descriptor is the miner's own and a placeholder for it
    is already as much as a command can carry.
    """
    return (
        '<div class="card wide" id="per-block"><b>A fresh address for every '
        'block</b><br>'
        '<span class="note">Optional. Give the pool a descriptor instead of an '
        'address and each block you find pays the next address under your '
        'key, so no two of your blocks share one on the chain. Your wallet '
        'prints the string: it is <code>parent_desc</code> in '
        '<code>getaddressinfo</code>, or the receiving entry in '
        '<code>listdescriptors</code>, and the wallet sees every payout '
        'without being told anything.</span>'
        '<div class="mining-hint"><div class="command-line"><code tabindex="0">'
        "--sv2-user='wpkh([fingerprint/84h/921h/0h]xpub.../0/*)#checksum.worker1'"
        '</code></div></div>'
        '<span class="note"><code>pkh(...)</code> and <code>wpkh(...)</code> '
        'are paid; the part in square brackets and the checksum may stay or '
        'go. Quote it, since a shell reads the parentheses. The table above '
        'marks such a worker <em>per block</em> and names the next address in '
        'its tooltip. A wallet hands the addresses of its own receiving chain '
        'to anyone who asks it for one, so a payout can land beside a payment; '
        'a wallet kept for mining, or the change chain <code>/1/*</code>, '
        'keeps them apart.</span></div>'
    )


# The coin's ticker, the same on both chains: a testnet AVN is not a
# different coin, it is the same one worth nothing. The chain is published
# beside it so that nobody has to guess from the ticker.
COIN = "AVN"

# What this pool is, in the word a pool listing uses. Barely a scheme at all:
# there is no balance, no share accounting and nothing to distribute, because
# the coinbase of a block pays whoever found it and the chain does the paying.
PAYOUT_SCHEME = "SOLO"

# How far back "found recently" reaches. A day, because that is the window a
# pool listing shows, and because a solo pool on a quiet algorithm can go
# hours between blocks with nothing wrong.
FOUND_WINDOW = 86400

# A hint nobody has configured still prints HOST, which verify.sh substitutes
# and a visitor is expected to read past. Publishing that as somewhere to
# point a miner would be worse than publishing nothing: an aggregator would
# list a hostname that does not resolve, and the operator would hear about it
# from a miner rather than from here.
HINT_PLACEHOLDERS = ("HOST", "ADDRESS", "POOL")


def stratum_endpoint(hint):
    """Where the operator's own command says to connect, or None.

    Read out of the mining hint rather than configured a second time, for the
    reason the fee is read off /stats: another copy in this service's
    environment is free to disagree with the one every visitor is told to
    use, and the one that would be wrong is whichever nobody tested.
    """
    match = re.search(r"--sv2=(\S+)", hint or "")
    if not match:
        return None
    host, _, port = match.group(1).rpartition(":")
    if not host or not port.isdigit() or host in HINT_PLACEHOLDERS:
        return None
    return {"host": host, "port": int(port)}


def pool_api(stats, chain, found, now=None):
    """What this pool is and what it is doing, for a listing site.

    Named for what each field is rather than shaped after some other pool's
    software, because there is no shape to copy: the aggregators publish no
    schema and write a reader per pool. So both totals and per-algorithm
    figures are given, and nothing is reported that this stack cannot know.

    Three sources, none of them copied into a fourth place. The pool says
    what it is serving and what it charges; the resolver says what the chain
    is asking, which is the one thing a service holding no RPC credentials
    cannot find out for itself; and the sampler's own table says what was
    found, because the pool's counters start at zero every time it restarts
    and a listing that followed them would report a pool that has never
    found anything.

    A figure that could not be read is null and never a zero. Nobody can tell
    a pool with no miners from a pool that could not be reached if both say
    0, and the first is a quiet night while the second is an outage.
    """
    now = int(time.time() if now is None else now)
    stats = stats if isinstance(stats, dict) else {}
    chain = chain if isinstance(chain, dict) else {}
    # None is "the record could not be read" and {} is "it holds nothing
    # yet", which are not the same number to print.
    recorded = isinstance(found, dict)
    found = found if recorded else {}
    network = chain.get("network") or {}
    by_algorithm = network.get("algorithms") or {}

    fee = stats.get("operator_fee_bp")
    hints = {"minotaurx": MINING_HINT, "x16rt": MINING_HINT_X16RT}
    algorithms = []
    for algo in stats.get("algorithms") or []:
        name = algo.get("algorithm") or ""
        channels = algo.get("channels") or []
        counted = found.get(name) or {}
        chain_side = by_algorithm.get(name) or {}
        algorithms.append({
            "algorithm": name,
            # Estimated from accepted shares against each channel's target,
            # which is what the pool can see. It is not a measurement of
            # anybody's hardware and needs many shares to settle.
            "hashrate": round(float(sum(c.get("estimated_hashrate") or 0.0
                                        for c in channels)), 2),
            # The same number under both names, because this pool cannot
            # tell them apart: one channel is one connection, and two rigs
            # behind one address are two channels. A reader finds whichever
            # of the two words it looks for.
            "workers": len(channels),
            "miners": len(channels),
            "upstream_connected": algo.get("upstream_connected"),
            # From the stored verdicts and not from the pool's counters,
            # which a restart puts back to zero. An algorithm with no row is
            # one that has found nothing, as long as there was a record to
            # look in.
            "blocks_found": counted.get("total", 0) if recorded else None,
            "blocks_found_24h": counted.get("recent", 0) if recorded else None,
            "last_block": counted.get("last"),
            "network_hashrate": chain_side.get("hashrate"),
            "network_difficulty": chain_side.get("difficulty"),
            "stratum": stratum_endpoint(hints.get(name)),
        })

    last = [a["last_block"] for a in algorithms if a["last_block"]]
    return {
        "name": POOL_NAME or None,
        "url": safe_url(POOL_URL) or None,
        "coin": COIN,
        "chain": NETWORK,
        "payout_scheme": PAYOUT_SCHEME,
        # Hundredths of a percent on the wire, a percentage here, and null
        # for a pool too old to report it: a listing printing 0 for a fee
        # nobody stated would be stating something nobody checked.
        "fee_percent": None if fee is None else round(int(fee) / 100.0, 4),
        "donations_accepted": stats.get("donations_accepted"),
        # Nothing is held here, so there is no threshold to reach. A block
        # pays its finder in its own coinbase, at the depth this chain
        # matures one, which is the chain's rule and not a policy of this
        # pool's.
        "minimum_payout": 0,
        "pool_reachable": bool(stats),
        "uptime_seconds": stats.get("uptime_seconds"),
        "updated": now,
        "hashrate": round(float(sum(a["hashrate"] for a in algorithms)), 2)
                    if algorithms else None,
        "workers": sum(a["workers"] for a in algorithms) if algorithms else None,
        "miners": stats.get("miners"),
        "blocks_found": sum(a["blocks_found"] or 0 for a in algorithms)
                        if recorded else None,
        "blocks_found_24h": sum(a["blocks_found_24h"] or 0 for a in algorithms)
                            if recorded else None,
        "last_block": max(last, key=lambda b: b["time"]) if last else None,
        "found_window_seconds": FOUND_WINDOW,
        "network_height": network.get("height") or chain.get("tip_height"),
        # The node this pool builds on, "Avian 5.0.6", and null when the
        # resolver has not said. A listing can print it or leave it.
        "node": node_label(network.get("node")) or None,
        "algorithms": algorithms,
    }


# The coin, as a listing prints its name. Not the operator's name, which is
# POOL_NAME and belongs to the pool rather than to one of its algorithms: a
# listing site already has whatever the operator typed into its own form, and
# each entry below is a coin on an algorithm rather than a pool.
COIN_DISPLAY = "Avian"

# How many blocks per algorithm the blocks endpoint carries. Ten, because ten
# is what the working implementation sent and a listing shows a handful.
MPS_BLOCKS = 10


def mps_stats(api):
    """This pool in a shape MiningPoolStats has read before.

    Rendered from pool_api()'s own answer and not gathered again, so there is
    no second set of numbers here that can disagree with the first. What this
    adds is field names, and they are somebody else's: `recipientFee` for the
    fee, `minPayment` for a threshold this pool does not have, `displayname`,
    `isMerge`. They are the names of the pool software a working listing was
    built against, and a reader written for that software finds them here.

    Keyed by algorithm, because two entries for one coin have to differ by
    something and the algorithm is what differs: the same chain, the same
    address, two kinds of hardware, two difficulties. A listing shows them as
    two pools because for the purpose of choosing one they are.

    An unreachable pool is an empty object. Not an entry full of zeros, which
    would draw a pool with nobody on it and nothing found, and which is a
    thing that really happens, so nobody would look twice at it.
    """
    answer = {}
    if not (api or {}).get("pool_reachable"):
        return answer
    for algo in api.get("algorithms") or []:
        answer[algo["algorithm"]] = {
            "config": {
                "displayname": COIN_DISPLAY,
                "symbol": COIN,
                "algorithm": algo["algorithm"],
                # Nothing is held here and nothing is owed, so there is no
                # threshold to reach: a block pays its finder in its own
                # coinbase. Zero is the truth and not a default.
                "minPayment": 0,
                "url": api.get("url") or "",
                # Null for a pool too old to state it, as on /api/pool. This
                # format has no null in it anywhere else, and a reader may
                # well not expect one, but the alternative is printing 0 for
                # a fee nobody stated, which is a figure a miner would act
                # on. If a listing shows no fee for this pool, the pool
                # predates the stats field and wants updating.
                "recipientFee": api.get("fee_percent"),
                "isMerge": False,
                "mergeCoins": [],
            },
            "hashrate": algo["hashrate"],
            "network": {
                "difficulty": algo["network_difficulty"],
                "hashrate": algo["network_hashrate"],
                "height": api.get("network_height"),
            },
            # The same number twice, because one channel is one connection
            # and this pool cannot tell two rigs from two people.
            "status": {
                "miners": algo["miners"],
                "workers": algo["workers"],
            },
        }
    # Sorted, so that two polls a second apart are the same bytes when
    # nothing has changed.
    return dict(sorted(answer.items()))


def mps_blocks(found):
    """What was found, in the same format's second endpoint.

    Milliseconds, because that is what the implementation this follows sent
    and its reader multiplies nothing. Everywhere else in this stack a
    timestamp is seconds, so the conversion lives here, at the one boundary
    that asked for it, rather than in the table.
    """
    if not isinstance(found, dict):
        return {}
    return dict(sorted(
        (algorithm, {
            which: [{"time": entry["time"] * 1000, "height": entry["height"]}
                    for entry in (lists.get(which) or [])]
            for which in ("pending", "confirmed")
        })
        for algorithm, lists in found.items()))


def health_body(now=None):
    """What /healthz answers.

    JSON with the service's own clock on it rather than the word "ok". The
    status on its own cannot tell a live answer from one a proxy or a browser
    kept, and the clock is worth having beside the resolver's, since the
    grace periods it resolves blocks on are measured against it. A container
    whose clock has drifted is invisible until two of them disagree.
    """
    if now is None:
        now = time.time()
    return json.dumps({"status": "ok", "timestamp": int(now)}) + "\n"


def safe_url(url):
    """The url, or "" if it is not a plain http(s) link.

    One set of rules for every link the page prints: no control characters or
    backslashes, no scheme but http and https, a hostname, and no credentials
    embedded in it. Anything failing any of that is dropped rather than
    repaired, because a half-corrected link is worse than a missing one.
    """
    if not url or "\\" in url or any(ord(char) <= 32 or ord(char) == 127
                                    for char in url):
        return ""
    try:
        parsed = urllib.parse.urlsplit(url)
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.username or parsed.password):
            return ""
        # Parsed for its side effect: a port that is not a number raises, and
        # the browser would read such a url differently than this does.
        parsed.port
    except ValueError:
        return ""
    return url


# One inline sprite, referenced by <use> everywhere else, so each drawing is
# defined once and costs no request of its own. Every icon is a plain stroked
# shape on a 24x24 grid with no presentation attributes: fill, stroke and
# stroke-width are inherited properties, so app.css sets them on .icon and
# they cross into the <use> shadow tree from there. That is also what makes
# them follow the theme - they are currentColor, not a palette entry.
#
# These are this page's own furniture and nothing here is a logo. The two
# logos the footer does show, Discord's and GitHub's, are files from their
# owners in web/assets, used unmodified, because a mark drawn from memory is
# the thing this repository tells itself not to do about the Avian marks.
ICON_SPRITE = """<svg class="sprite" aria-hidden="true" focusable="false">
  <symbol id="icon-sun" viewBox="0 0 24 24">
    <circle cx="12" cy="12" r="4.2"/>
    <path d="M12 2.4v2.3M12 19.3v2.3M4.3 4.3l1.6 1.6M18.1 18.1l1.6 1.6
             M2.4 12h2.3M19.3 12h2.3M4.3 19.7l1.6-1.6M18.1 5.9l1.6-1.6"/>
  </symbol>
  <symbol id="icon-moon" viewBox="0 0 24 24">
    <path d="M20.4 14.6A8.6 8.6 0 0 1 9.4 3.6 8.6 8.6 0 1 0 20.4 14.6Z"/>
  </symbol>
  <symbol id="icon-monitor" viewBox="0 0 24 24">
    <rect x="2.6" y="4" width="18.8" height="12.6" rx="1.8"/>
    <path d="M8.5 20.6h7M12 16.6v4"/>
  </symbol>
  <symbol id="icon-check" viewBox="0 0 24 24">
    <path d="M5 12.6l4.6 4.6L19 7"/>
  </symbol>
  <symbol id="icon-globe" viewBox="0 0 24 24">
    <circle cx="12" cy="12" r="8.8"/>
    <path d="M3.2 12h17.6M12 3.2c2.2 2.5 3.4 5.6 3.4 8.8s-1.2 6.3-3.4 8.8
             c-2.2-2.5-3.4-5.6-3.4-8.8S9.8 5.7 12 3.2z"/>
  </symbol>
  <symbol id="icon-download" viewBox="0 0 24 24">
    <path d="M12 3.2v11.6M7.4 10.2L12 14.8l4.6-4.6M4 20.3h16"/>
  </symbol>
  <!-- A worker that leaves part of its own reward here. A parcel rather
       than a heart: this is a share of a payout and not a sentiment. -->
  <symbol id="icon-gift" viewBox="0 0 24 24">
    <path d="M2.8 7.6h18.4v4H2.8z"/>
    <path d="M4.4 11.6h15.2v9H4.4z"/>
    <path d="M12 7.6v13"/>
    <path d="M12 7.6S10.7 3.4 8.2 3.4a2.1 2.1 0 0 0 0 4.2z"/>
    <path d="M12 7.6s1.3-4.2 3.8-4.2a2.1 2.1 0 0 1 0 4.2z"/>
  </symbol>
</svg>"""


def icon(name):
    """One <use> of the sprite above, for a link or a menu row."""
    return ('<svg class="icon" aria-hidden="true" focusable="false">'
            '<use href="#icon-%s"></use></svg>' % name)


# Long enough for a sentence saying who runs this and in what capacity,
# short enough that it cannot become the page.
OPERATOR_NOTE_MAX = 400


def one_line(text):
    """Operator-typed configuration as one line of plain text.

    Anything unprintable becomes a space and whitespace is collapsed, so a
    value wrapped across two lines in a .env, or pasted out of somewhere
    that put a tab in it, reads the same either way.

    Not escaped here, because where it lands decides which escaping is
    right, and every caller below does its own.
    """
    printable = "".join(ch if ch.isprintable() or ch.isspace() else " "
                        for ch in text)
    return " ".join(printable.split())


def operator_note(text):
    """The operator's own line for the footer, as plain text.

    Escaped and never treated as markup. This is configuration, and an
    operator able to put tags in it is an operator who will one day put tags
    in it by accident - an ampersand in a name is enough.

    Too long is dropped rather than cut short, and said so at startup, for
    the reason safe_url drops a bad link: a sentence stopping mid-clause is
    worse than no sentence, and leaving the operator to wonder why is worse
    than both.
    """
    text = one_line(text)
    if not text:
        return ""
    if len(text) > OPERATOR_NOTE_MAX:
        print("web: OPERATOR_NOTE is %d characters and the limit is %d, so it "
              "is not shown" % (len(text), OPERATOR_NOTE_MAX), flush=True)
        return ""
    return "\n    <p>%s</p>" % html.escape(text)


# A place, not an address. Long enough for "Toronto, Canada" and for the
# longest city and country anyone will type, short enough that it cannot push
# the row it sits in into two lines.
POOL_LOCATION_MAX = 40


def location_spec(text):
    """Where the pool is, as one more row of the specs beside the heading.

    Nothing at all when it is unset, and never a row reading "unknown". A
    deployment nobody is choosing between does not need to say where it is,
    and an operator who has not said has not said.

    Escaped and length-capped like the operator's note, for the reasons given
    there. The cap is far shorter because this one is a place name sharing a
    narrow column with the figures, not a sentence in a footer.
    """
    text = one_line(text)
    if not text:
        return ""
    if len(text) > POOL_LOCATION_MAX:
        print("web: POOL_LOCATION is %d characters and the limit is %d, so it"
              " is not shown" % (len(text), POOL_LOCATION_MAX), flush=True)
        return ""
    return ("\n            <div><dt>Location</dt><dd>%s</dd></div>"
            % html.escape(text))


# What a node's name and version may look like by the time they are printed.
# The resolver reads both out of the node's user agent against a pattern of
# its own, so nothing is expected to fail these. They are checked again
# because this is the service with the published port, and what it prints
# should not depend on another container having been careful.
NODE_NAME = re.compile(r"\A[A-Za-z][A-Za-z0-9 ._-]{0,23}\Z")
NODE_VERSION = re.compile(r"\A\d{1,4}(?:\.\d{1,4}){1,3}\Z")


def node_label(node):
    """The node as one short phrase, "Avian 5.0.6", or "" when unknown.

    Takes the (name, version) pair the sampler keeps, or the object the
    resolver publishes, since the page reads the first and the listing
    endpoint the second.
    """
    if isinstance(node, dict):
        node = (node.get("name"), node.get("version"))
    if not isinstance(node, (tuple, list)) or len(node) != 2:
        return ""
    name, version = node
    if not isinstance(name, str) or not isinstance(version, str):
        return ""
    if not NODE_NAME.match(name) or not NODE_VERSION.match(version):
        return ""
    return "%s %s" % (name.strip(), version)


def node_spec(node):
    """Which node the pool is mining on, as one more row of the specs.

    Nothing at all until the resolver has said, like the location: a stack
    with no resolver, or one whose node has not answered yet, has no row
    rather than a row reading "unknown". It appears on the next load of the
    page, which is as fast as a version changes.

    The name comes with the number because the number alone, under the word
    "Node", reads as a version of something else entirely.
    """
    label = node_label(node)
    if not label:
        return ""
    return ('\n            <div><dt>Node</dt><dd title="The node software this'
            ' pool builds its blocks on, as the node reports it.">%s</dd></div>'
            % html.escape(label))


def link_mark(spec):
    """The small image at the head of a footer link.

    A string names one of this page's own icons in the sprite, which is drawn
    in currentColor and so needs nothing per theme. A pair names somebody
    else's logo, supplied by its owner in black and in white precisely
    because it may not be recoloured: both ship, and the theme shows one, the
    same arrangement the Avian wordmark has in the masthead.

    The mark is always beside the word and never instead of it. Three of the
    five links are GitHub repositories and carry the same logo, so an
    icon-only footer would say less than the text it replaced.
    """
    if isinstance(spec, str):
        return icon(spec)
    black, white = spec
    return ('<img class="mark on-light" src="assets/%s" alt="">'
            '<img class="mark on-dark" src="assets/%s" alt="">'
            % (html.escape(black, quote=True), html.escape(white, quote=True)))


def miner_link(url):
    url = safe_url(url)
    if not url:
        return ""
    return ('<a class="miner-link" href="%s" target="_blank"'
            ' rel="noopener noreferrer">%sGet Avian miner</a>'
            % (html.escape(url, quote=True), icon("download")))


# The chain's own explorer, which is where a hash on this page stops being a
# string and becomes something anybody else can check. That is the whole
# value of it: this page is the pool's account of itself, and a block the
# pool found is a fact about the chain that a reader should not have to take
# from the pool.
#
# Only on mainnet, and that is the old reasoning rather than a new one. Avian
# testnet has no DNS seeds, so a node there has no peers and the chain behind
# this page is standalone: a public explorer would be showing a different
# chain, and every height here would be missing from it. A link that looks
# authoritative and disagrees with the page it is on is worse than no link.
# Mainnet is the case where the two agree, so mainnet is where the links
# appear. See "Avian testnet has no DNS seeds" in the README.
#
# EXPLORER_URL points it somewhere else, on any chain: an operator running
# their own explorer over their own standalone testnet has one that agrees
# with the page. Empty is this chain's default rather than "no explorer",
# because compose passes the variable whether or not .env mentions it, and an
# empty one must not quietly outrank a default that depends on the chain.
EXPLORER = safe_url(os.environ.get("EXPLORER_URL", "").strip()
                    or ("https://flightpath.avn.network"
                        if NETWORK == "mainnet" else "")).rstrip("/")

def head_marks():
    """The tab icon, and what a link to this page looks like when posted.

    Two jobs in one place because they answer the same question: what this
    pool looks like somewhere that is not this page. They answer it
    differently on purpose. The icon is the network's logomark on either
    chain, so that a row of tabs still says which chain each one is; only
    the card, which is seen where there is no page to give the context,
    carries the pool's own banner.

    The preview tags want absolute urls. A scraper has the markup and often
    nothing else, so a relative image path is resolved against whatever it
    takes the base to be, and several of them give up rather than guess.
    POOL_URL is the one place this stack already records what this service
    is called from outside, so it is the one place this reads; with it
    unset the tags still carry the title and the description, which is what
    most clients show, and the image is offered relative in the hope that
    the scraper resolves it. Setting POOL_URL is what makes the card work
    everywhere.
    """
    base = safe_url(POOL_URL).rstrip("/")
    # A pool on its owner's node wears its app's icon, to tell the tab from the node's
    marks = (['<link rel="icon" href="assets/pool-icon.png" type="image/png">']
             if HOME_POOL else
             ['<link rel="icon" href="assets/%s" type="image/svg+xml">'
              % BRAND["LOGOMARK"]])
    # The card is mainnet only, for the reason given in ASSET_FILES: the
    # banner is mainnet's colours, and a testnet page must not wear them.
    own_card = NETWORK == "mainnet"

    # Said in the pool's own words rather than the network's: an unofficial
    # pool that says so is a pool nobody has to work out the status of.
    summary = ("An unofficial Stratum v2 solo pool for %s. No pool fee, and"
               " the coinbase pays your own address, so the pool never holds"
               " your coins." % BRAND["CHAIN_PHRASE"])
    tags = [
        ("og:type", "website"),
        ("og:site_name", BRAND["TITLE"]),
        ("og:title", BRAND["TITLE"]),
        ("og:description", summary),
    ]
    if base:
        tags.append(("og:url", base))
    if own_card:
        image = "%s/assets/avian-sv2-banner-og.jpg" % base if base \
            else "assets/avian-sv2-banner-og.jpg"
        tags += [
            ("og:image", image),
            # Both dimensions, so a client can lay the card out before the
            # image has arrived rather than reflowing once it has.
            ("og:image:width", "1200"),
            ("og:image:height", "675"),
            ("og:image:type", "image/jpeg"),
            ("og:image:alt", "Avian Stratum v2 solo pool."
                             " Direct rewards, zero pool fees."),
        ]
    marks += ['<meta property="%s" content="%s">'
              % (name, html.escape(value, quote=True)) for name, value in tags]
    # twitter:card is the one tag of that set worth carrying: it is what
    # turns a thumbnail into a full width card, and it is read by more than
    # the site it is named after. The rest of the og: tags above are what
    # every other client reads, so none of them is repeated here.
    marks.append('<meta name="twitter:card" content="%s">'
                 % ("summary_large_image" if own_card else "summary"))
    marks.append('<meta name="description" content="%s">'
                 % html.escape(summary, quote=True))
    return "\n".join(marks)


# Where to get help, and what code is actually running. Hardcoded rather than
# configured: these are facts about Avian and about this project, the same for
# anyone who deploys it, whereas where to get a binary is an operator's call
# and stays in MINER_DOWNLOAD_URL.
DISCORD_MARK = ("discord-symbol-black.svg", "discord-symbol-white.svg")
GITHUB_MARK = ("github-invertocat-black.svg", "github-invertocat-white.svg")

FOOTER_LINKS = (
    ("Avian Discord", "https://discord.gg/avian-network-904209882947932160",
     DISCORD_MARK),
    ("Avian Network", "https://avn.network", "globe"),
    ("Pool source", "https://github.com/cdonnachie/avian-sv2", GITHUB_MARK),
    ("Miner source", "https://github.com/cdonnachie/avian-miner", GITHUB_MARK),
    ("Avian Core", "https://github.com/AvianNetwork/Avian", GITHUB_MARK),
)
if EXPLORER:
    # Beside the chain's own site rather than at the end, because it is the
    # same kind of link: somewhere to look this page's claims up.
    FOOTER_LINKS = (FOOTER_LINKS[:2] + (("Block explorer", EXPLORER, "globe"),)
                    + FOOTER_LINKS[2:])


def footer_links():
    """The footer's links, each one checked the same way as the download."""
    return "".join(
        '<a href="%s" target="_blank" rel="noopener noreferrer">%s%s</a>'
        % (html.escape(url, quote=True), link_mark(mark), html.escape(label))
        for label, url, mark in FOOTER_LINKS if safe_url(url))


FOOTER_HTML = footer_links()
OPERATOR_NOTE_HTML = operator_note(OPERATOR_NOTE)

# The Settings section, only where a deployment turns it on (see settings.py).
# settings.js fills the form in and saves it; nothing here holds a value.
SETTINGS_NAV = ('\n        <a href="#settings"><span>07</span> Settings</a>'
                if pool_settings.enabled() else "")
SETTINGS_SCRIPT = ('\n<script src="%s"></script>' % SETTINGS_JS_URL
                   if pool_settings.enabled() else "")
SETTINGS_SECTION = """
    <section id="settings">
  <div class="section-heading"><h2>Settings</h2><span class="section-label">Saving restarts the pool</span></div>
  <form id="settings-form" class="settings-form" novalidate hidden>
    <div class="card setting">
      <label for="set-tag"><b>Coinbase tag</b></label>
      <div class="setting-unit"><code>/avian-sv2/</code><input id="set-tag" name="coinbase_tag_name" type="text" maxlength="__TAG_NAME_MAX__" autocomplete="off" spellcheck="false"><code id="set-tag-id">/</code></div>
      <span class="note">Written into the coinbase of every block this pool
        finds, where anyone reading the chain can see it. The name is optional.
        The code after it is this install's own and always stays, so that the
        Blocks list, which finds this pool's blocks by their tag, does not list
        those of another pool that picked the same name.</span>
    </div>
    <div class="card setting">
      <label for="set-spm"><b>Shares per minute</b></label>
      <input id="set-spm" name="shares_per_minute" type="number" step="0.5" inputmode="decimal">
      <span class="note">How often each miner should submit a share. More gives
        smoother hashrate figures and more traffic. A miner gets the new rate
        when it reconnects, which it does when the pool restarts.</span>
    </div>
    <div class="card setting">
      <label for="set-address"><b>Fee and donation address</b></label>
      <input id="set-address" name="operator_fee_address" type="text" autocomplete="off" spellcheck="false">
      <span class="note">Optional, for sharing the pool with others. Miners who
        connect as <code>donate/2/ADDRESS.worker</code> leave that percentage of
        each block here, and the fee below is taken from every block.</span>
    </div>
    <div class="card setting">
      <label for="set-fee"><b>Fee</b></label>
      <div class="setting-unit"><input id="set-fee" name="fee_percent" type="number" step="0.01" min="0" inputmode="decimal"><span>%</span></div>
      <span class="note">Taken from every block any miner finds, your own
        included, and paid to the address above. 0 takes nothing and still
        accepts donations.</span>
    </div>
    <div class="settings-actions">
      <button type="submit" class="connect-link" id="settings-save" disabled>Save and restart the pool</button>
      <button type="button" class="settings-reset" id="settings-defaults">Defaults</button>
      <span id="settings-msg" class="note" role="status"></span>
    </div>
  </form>
    </section>
""" if pool_settings.enabled() else ""
LOCATION_SPEC_HTML = location_spec(POOL_LOCATION)

PAGE = """<!doctype html>
<!-- data-explorer is read by app.js, which links the hashes it prints. An
     empty one is no links at all, which is the default off mainnet. -->
<html lang="en" data-network="__NETWORK__" data-explorer="__EXPLORER__">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
__HEAD_MARKS__
<!-- Before the stylesheet and not deferred, because this one has to have run
     by the first paint: it applies a stored theme choice, and a deferred copy
     would let the page paint in the system's theme and then flip. -->
<script src="__THEME_URL__"></script>
<!-- Before app.css, so that app.css has the last word on the parts of a
     chart the page has an opinion about: the typeface, the rules, and the
     colours either theme uses. -->
<link rel="stylesheet" href="__UPLOT_CSS_URL__">
<link rel="stylesheet" href="__CSS_URL__">
</head>
<body>
__ICONS__
<main>
  <header class="masthead">
    <img class="on-light" src="assets/__WORDMARK__"
         alt="Avian Network">
    <img class="on-dark" src="assets/wordmark-white.svg" alt="Avian Network">
    <span class="badge">__BADGE__</span>
    <!-- Hidden until app.js unhides it: nothing here can work without
         JavaScript, and a control that does nothing is worse than none. The
         menu is the control; the button only reports what is in force. -->
    <div class="theme" hidden>
      <button type="button" id="theme-button" class="theme-button"
              aria-haspopup="true" aria-expanded="false"
              aria-controls="theme-menu" title="Theme: System">
        <svg class="icon" id="theme-button-icon" aria-hidden="true"
             focusable="false"><use href="#icon-monitor"></use></svg>
        <!-- The button shows the icon alone, so its accessible name has to
             come from somewhere, and a picture of the moon is not a name.
             app.js keeps this and the title in step with the icon. -->
        <span class="visually-hidden">Theme: <span
              id="theme-button-name">System</span></span>
      </button>
      <div class="theme-menu" id="theme-menu" role="menu"
           aria-labelledby="theme-button" hidden>
        <button type="button" role="menuitemradio" aria-checked="false"
                data-choice="system">
          <svg class="icon" aria-hidden="true" focusable="false"
               ><use href="#icon-monitor"></use></svg>
          <span>System</span>
          <svg class="icon icon-check" aria-hidden="true" focusable="false"
               ><use href="#icon-check"></use></svg>
        </button>
        <button type="button" role="menuitemradio" aria-checked="false"
                data-choice="light">
          <svg class="icon" aria-hidden="true" focusable="false"
               ><use href="#icon-sun"></use></svg>
          <span>Light</span>
          <svg class="icon icon-check" aria-hidden="true" focusable="false"
               ><use href="#icon-check"></use></svg>
        </button>
        <button type="button" role="menuitemradio" aria-checked="false"
                data-choice="dark">
          <svg class="icon" aria-hidden="true" focusable="false"
               ><use href="#icon-moon"></use></svg>
          <span>Dark</span>
          <svg class="icon icon-check" aria-hidden="true" focusable="false"
               ><use href="#icon-check"></use></svg>
        </button>
      </div>
    </div>
  </header>

    <div class="workspace">
    <nav class="section-nav" aria-label="Pool sections">
        <span class="nav-caption">Pool console</span>
        <a href="#overview"><span>01</span> Overview</a>
        <a href="#panel-history"><span>02</span> History</a>
        <a href="#panel-activity"><span>03</span> Miners</a>
        <a href="#panel-blocks"><span>04</span> Blocks</a>
        <a href="#connect"><span>05</span> Connect</a>
        <a href="#about"><span>06</span> __ABOUT_NAV__</a>__SETTINGS_NAV__
    </nav>
    <div class="dashboard">
  <div class="intro">
        <div class="intro-copy">__BANNER__
    <p class="eyebrow">__EYEBROW__</p>
    <h1>Stratum v2 solo pool</h1>
    <p class="sub">
    Mine AVN directly to your own wallet. The coinbase transaction pays your mining reward to the 
    address supplied in <code>user_identity</code> through <code>--sv2-user</code>. The pool never holds your coins.
    __COIN_NOTE__ __FEE_NOTE__
    </p>
        <a class="connect-link" href="#connect">Connect a miner <span aria-hidden="true">&#8599;</span></a>
        </div>
        <dl class="intro-specs">
            <div><dt>Mining mode</dt><dd>Solo</dd></div>
            <div><dt>Protocol</dt><dd>Stratum v2</dd></div>
            <div><dt>Rewards</dt><dd>Direct to wallet</dd></div>__NODE_SPEC____LOCATION_SPEC__
        </dl>
  </div>

    <section id="overview">
  <div class="section-heading"><h2>Pool overview</h2><span class="section-label">Live / 5s refresh</span></div>
  <p id="error" role="status"></p>
  <div class="row" id="summary"></div>
    </section>

  <!-- The three sections that can have nothing in them at all, wrapped so
       that app.js can hide one whole. It does that only while the banner
       above is a wait rather than a fault: during a sync all three are
       empty, and three paragraphs each explaining their own emptiness say
       nothing the banner has not. See WAITABLE in web/assets/app.js. -->
  <section id="panel-history">
    <div class="section-heading"><h2>History</h2><span class="section-label">Sampled whether or not anyone is looking</span></div>
    <div class="table-controls">
      <label>Window
        <select id="history-window" aria-label="History window">
          <option value="1">1 hour</option>
          <option value="6">6 hours</option>
          <option value="24" selected>24 hours</option>
          <option value="168">7 days</option>
        </select>
      </label>
    </div>
    <div id="charts"></div>
  </section>

  <section id="panel-activity">
    <div class="section-heading"><h2>Mining activity</h2><span class="section-label">Algorithms / channels</span></div>
    <div id="algos"></div>
  </section>

  <section id="panel-blocks">
    <div class="section-heading"><h2>Blocks found</h2><span class="section-label">Resolved against the node</span></div>
    <div id="blocks"></div>
  </section>

    <section id="connect">
    <div class="section-heading"><h2>Connect a miner</h2>__MINER_LINK__</div>
  <div class="connection">
    __HINT__
    <div class="card" id="authority"></div>
    __HIVEOS__
    __DONATE__
    __PER_BLOCK__
  </div>
    </section>

    <section id="about">
__ABOUT__
  <p class="note">Updated every 5 seconds.__READ_ONLY__</p>
    </section>
__SETTINGS_SECTION__
"""

# The about section for a public deployment: why a solo pool, and its limits
ABOUT_PUBLIC = """\
  <div class="section-heading"><h2>Why mine through a solo pool?</h2></div>
  <div class="about-pool">
    <p>Mine on __CHAIN_PHRASE__ without running and maintaining your
       own full node. The pool obtains mining work from its Avian node and
       forwards blocks found by connected miners.</p>
    <p>When your miner finds a block that becomes part of the chain, its
       coinbase pays your configured __ADDRESS_WORD__ directly. There is no
       pool balance or shared payout to wait for. Solo mining does not share
       rewards with other miners, and you still depend on the pool and your
       connection being available.</p>
  </div>

  <div class="section-heading"><h2>Known limits of this deployment</h2></div>
  <ul class="limits note">
    <li><b>No vardiff.</b> Each channel's share target is worked out from the
        hash rate the miner declares when it connects, so mixed hardware aims
        at the same cadence. Missing is the dynamic half: the target is set
        once and never moves, so a miner whose declaration was wrong keeps a
        cadence wrong by the same factor until it reconnects.</li>
    <li><b>The channel hashrate is an average since connect.</b> The column in
        the channels table is that channel's accepted shares over the time it
        has been connected, so after a few hours it barely moves whatever the
        miner does: an hour at twice the speed shifts a day old channel by a
        twentieth. The hashrate chart measures each interval on its own
        instead, which is why the two disagree while a miner's speed is
        changing.</li>
    <li><b>The pool keeps no history.</b> A restart puts every channel, job
        and counter it reports back to zero, which is why the numbers above
        can fall to nothing with nothing actually wrong. In solo mode that
        costs hashrate, not money. The history sampled onto this service's own
        volume outlives it, and so does the authority key above.</li>
    <li><b>Confirmed means seen as the chain tip.</b> Nothing says that of a
        block <em>the pool submitted</em>. The Template Distribution Protocol's
        message table ends at <code>SubmitSolution</code> with no reply, and
        the reply Avian's own extension adds says validation took the block,
        which is not the same as it becoming the tip. What does arrive is the
        next <code>SetNewPrevHash</code>, naming the new tip and saying nothing
        about whose it is. The pool supplies that half, because it kept the
        hash it submitted, and a match is proof. Submitted minus confirmed is
        therefore what <em>this pool</em> cannot account for, which is not a
        fate nobody can establish: the protocol gives the pool no way to ask
        about a hash, but the node answers readily. That is what the blocks
        table above is. Each hash the pool is waiting on is checked with
        <code>getblock</code>: <code>confirmations: -1</code> is a block the
        node holds off the main chain, meaning one that lost its race, and
        error <code>-5</code> is a hash the node is not holding, which is a
        block that never reached it or one it refused.</li>
  </ul>"""

# The same section where the pool runs on the miner's own node (HOME_POOL), as in the
# Umbrel app: no case for a solo pool to make, and only what its owner would notice
ABOUT_HOME = """\
  <div class="section-heading"><h2>Good to know</h2></div>
  <ul class="limits note">
    <li><b>Blocks pay the miner directly.</b> A block your miner finds pays the
        __ADDRESS_WORD__ it connects with straight from the coinbase, less any fee
        set in Settings. It can be spent after 100 confirmations.</li>
    <li><b>Share difficulty is set when a miner connects.</b> It comes from the
        hash rate the miner declares, aiming at the shares per minute in Settings,
        and does not change while the miner stays connected. Reconnecting the
        miner sets it again.</li>
    <li><b>Counters restart with the pool.</b> Restarting the app, or saving
        Settings, puts the pool's miners and counters back to zero. The charts
        and the blocks list are kept.</li>
    <li><b>The miners table shows an average since connect.</b> The hashrate
        chart measures each interval on its own, so the two differ while a
        miner's speed is changing.</li>
    <li><b>Blocks are found by this pool's coinbase tag.</b> The list searches
        the chain for it. Blocks already listed stay listed after the tag changes.</li>
  </ul>"""

PAGE_FOOTER = """

  <footer>
        <div class="footer-about">
        <p class="footer-kicker">__EYEBROW__</p>
        <p class="footer-title">About this pool</p>
    <!-- What this can say is limited by who it ships to: anybody who
         deploys this repository gets this sentence, so it may only assert
         what is true of every deployment. "Not affiliated with the Avian
         Network" failed that twice over - it is unknowable for a stranger,
         and false for an operator who is on the Avian Core team. That the
         Avian Network neither runs nor endorses a given deployment is true
         of all of them, and is the thing a visitor needs to know. An
         operator who wants to say who they are sets OPERATOR_NOTE rather
         than having this guess on their behalf.

         The name is "Avian Network" and not "Avian", and not "the Avian
         Foundation" either. Avian is the chain and the coin; the Avian
         Network is the project, the community and the development around
         it, which is the only one of the two that could run or endorse
         anything. -->
    <p>__FOOTER_ABOUT__</p>__OPERATOR_NOTE__
        </div>
        <div class="footer-resources">
            <h2>Resources</h2>
            <nav class="footer-links" aria-label="Elsewhere">__FOOTER_LINKS__</nav>
        </div>
  </footer>
    </div>
    </div>
</main>
<!-- Not deferred and before app.js, which calls it at the first paint of
     the charts rather than on an event. -->
<script src="__UPLOT_JS_URL__"></script>
<script src="__CELEBRATE_URL__"></script>
<script src="__JS_URL__"></script>__SETTINGS_SCRIPT__
</body>
</html>
"""
PAGE += PAGE_FOOTER

FOOTER_ABOUT = (
    "A solo pool running on your own Avian Core node. __FOOTER_COINS__" if HOME_POOL else
    "An unofficial solo pool on __CHAIN_PHRASE__. __FOOTER_COINS__ The Avian Network "
    "does not run or endorse this pool, and linking its Discord and site is not a "
    "claim otherwise.")

# Decorative, so an empty alt.
BANNER_HTML = ('\n    <img class="pool-banner" src="assets/pool-banner.jpg" alt=""'
               ' width="1600" height="533">' if HOME_POOL else "")


# The placeholders that do not vary per request, filled in once here
# rather than on every response. PAGE is some twenty kilobytes and none of
# this differs between the first visitor and the last.
PAGE = (PAGE.replace("__CSS_URL__", CSS_URL)
            .replace("__JS_URL__", JS_URL)
            .replace("__CELEBRATE_URL__", CELEBRATE_URL)
            .replace("__UPLOT_CSS_URL__", UPLOT_CSS_URL)
            .replace("__UPLOT_JS_URL__", UPLOT_JS_URL)
            .replace("__THEME_URL__", THEME_URL)
            .replace("__ICONS__", ICON_SPRITE)
            .replace("__OPERATOR_NOTE__", OPERATOR_NOTE_HTML)
            .replace("__ABOUT__", ABOUT_HOME if HOME_POOL else ABOUT_PUBLIC)
            .replace("__ABOUT_NAV__", "Good to know" if HOME_POOL else "About this pool")
            .replace("__FOOTER_ABOUT__", FOOTER_ABOUT)
            .replace("__BANNER__", BANNER_HTML)
            .replace("__READ_ONLY__", "" if pool_settings.enabled()
                     else " This page is read-only.")
            .replace("__SETTINGS_NAV__", SETTINGS_NAV)
            .replace("__SETTINGS_SECTION__", SETTINGS_SECTION)
            .replace("__TAG_NAME_MAX__", str(pool_settings.MAX_TAG_NAME))
            .replace("__SETTINGS_SCRIPT__", SETTINGS_SCRIPT)
            .replace("__LOCATION_SPEC__", LOCATION_SPEC_HTML)
            .replace("__FOOTER_LINKS__", FOOTER_HTML)
            .replace("__HEAD_MARKS__", head_marks())
            .replace("__EXPLORER__", html.escape(EXPLORER, quote=True)))
for _key, _value in BRAND.items():
    PAGE = PAGE.replace("__%s__" % _key, _value)
# Nothing may be left: a placeholder that survives to a browser is a visible
# __LIKE_THIS__ on the page, and the one that would survive is whichever the
# dict forgot.
_left = re.findall(r"__[A-Z_]+__", PAGE)
if [m for m in _left
        if m not in ("__HINT__", "__MINER_LINK__", "__DONATE__",
                     "__PER_BLOCK__", "__FEE_NOTE__", "__HIVEOS__",
                     "__NODE_SPEC__")]:
    raise SystemExit("web: unfilled placeholders in the page: %s" % _left)


class Handler(BaseHTTPRequestHandler):
    server_version = "avian-sv2-web"
    protocol_version = "HTTP/1.1"

    def _send(self, status, content_type, body, cache="no-store"):
        payload = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        # Nothing here is embeddable and nothing loads from elsewhere. Every
        # source is 'self' and no wider, including style and script: the
        # styling and the behaviour are files in this image, which is what
        # buys the policy its teeth. With 'unsafe-inline' a style-src or
        # script-src describes where code comes from; without it, it
        # forbids injected code outright.
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'self'; script-src 'self'; "
            "connect-src 'self'; img-src 'self'; font-src 'self'",
        )
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            hint = ""
            stats = fetch_stats()
            command = mining_command(stats)
            x16rt_command = mining_command(stats, MINING_HINT_X16RT)
            if command:
                hint = (
                '<div class="mining-hint"><span class="section-label">MinotaurX</span><br>'
                '<div class="command-line"><code tabindex="0">%s</code>'
                '<button class="copy-command" type="button" title="Copy MinotaurX command" aria-label="Copy MinotaurX command" hidden>&#x29c9;</button></div>'
                '<span class="copy-status note" role="status"></span></div>'
                % html.escape(command)
                )
            if x16rt_command:
              hint += (
                '<div class="mining-hint"><span class="section-label">X16RT</span><br>'
                '<div class="command-line"><code tabindex="0">%s</code>'
                '<button class="copy-command" type="button" title="Copy X16RT command" aria-label="Copy X16RT command" hidden>&#x29c9;</button></div>'
                '<span class="copy-status note" role="status"></span></div>'
                % html.escape(x16rt_command)
              )
            if hint:
              hint = '<div class="card"><b>Point a miner here</b>%s</div>' % hint
            return self._send(200, "text/html; charset=utf-8",
                              PAGE.replace("__HINT__", hint)
                              .replace("__DONATE__", donation_card(
                                  stats, (("MinotaurX", command),
                                          ("X16RT", x16rt_command))))
                              .replace("__HIVEOS__", hiveos_card(stats))
                              .replace("__PER_BLOCK__", per_block_card())
                              .replace("__FEE_NOTE__", fee_note(stats))
                              # From what the sampler last heard, so the
                              # page costs the resolver nothing to draw.
                              .replace("__NODE_SPEC__",
                                       node_spec(history.node()))
                              .replace("__MINER_LINK__",
                                       miner_link(MINER_DOWNLOAD_URL)))
        asset = ASSETS.get(path)
        if asset is not None:
            body, content_type = asset
            # The brand files are immutable; only a rebuild changes them.
            return self._send(200, content_type, body,
                              cache="public, max-age=86400, immutable")
        if path in ("/api/stats", "/api/stats.json"):
            return self._proxy()
        if path == "/api/history":
            return self._history()
        if path == "/api/blocks":
            return self._blocks()
        if path in ("/api/pool", "/api/pool.json"):
            return self._pool()
        if path == "/api/mps/stats":
            return self._mps_stats()
        if path == "/api/mps/blocks":
            return self._mps_blocks()
        if path == "/healthz":
            return self._send(200, "application/json", health_body())
        if path == "/api/settings":
            return self._send(200, "application/json",
                              json.dumps(pool_settings.info()) + "\n")
        return self._send(404, "text/plain; charset=utf-8", "not found\n")

    def _proxy(self):
        try:
            with urllib.request.urlopen(POOL_STATS, timeout=POOL_TIMEOUT) as res:
                body = res.read(1024 * 1024)
        except (urllib.error.URLError, socket.timeout, OSError) as exc:
            # The page says so rather than showing stale numbers, and says
            # which of the two reasons it is. That costs one request to the
            # resolver on a path that is already failing, which reads a
            # cached snapshot on the private network and cannot raise.
            message, waiting = unreachable_message(fetch_blocks())
            return self._send(
                502,
                "application/json",
                json.dumps({"error": message, "waiting": waiting,
                            "detail": str(exc)}) + "\n",
            )
        return self._send(200, "application/json", body)

    def _history(self):
        """The recorded past. Empty rather than an error when there is none."""
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        try:
            hours = float(params.get("hours", ["24"])[0])
        except ValueError:
            hours = 24.0
        # query() clamps the window to the retention period and buckets the
        # points to a fixed ceiling, so neither parameter can ask for an
        # unbounded response however it is spelled.
        body = json.dumps(history.query(
            hours=hours, worker=params.get("worker", [None])[0]))
        return self._send(200, "application/json", body + "\n")

    def _blocks(self):
        """What became of the blocks the pool submitted.

        The stored table and not the resolver's live answer, deliberately. The
        sampler is the only writer here, so the stored row is the one that has
        been through the rules about what may overwrite what, and serving the
        live payload beside it would mean keeping a second copy of those rules
        in a second language. The cost is that a verdict can be up to one
        sampling interval old, against a block that took a minute to find.

        A page at a time: ?page=1&size=10&show=chain|off|all.
        """
        params = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)

        def number(name, default):
            try:
                return int(params.get(name, [default])[0])
            except ValueError:
                return default
        body = history.blocks(page=number("page", 1),
                              size=min(max(number("size", 50), 1), 200),
                              show=params.get("show", ["all"])[0])
        return self._send(200, "application/json", json.dumps(body) + "\n")

    def _pool(self):
        """The listing endpoint, assembled from all three sources.

        Two upstream reads per request, like /api/stats, and no cache: the
        pool's answer is a walk of a dictionary it holds in memory and the
        resolver's is already assembled, so a cache would buy an aggregator
        polling every few minutes nothing, and would charge every other
        reader a stale answer for it.
        """
        body = pool_api(fetch_stats(), fetch_blocks(),
                        history.found(time.time() - FOUND_WINDOW))
        return self._send(200, "application/json", json.dumps(body) + "\n")

    def _mps_stats(self):
        """The listing endpoint again, in the other format's field names.

        No block counts are read for this one: the format carries blocks in a
        second endpoint, so asking the table here would be two queries to
        throw one away.
        """
        body = mps_stats(pool_api(fetch_stats(), fetch_blocks(), None))
        return self._send(200, "application/json", json.dumps(body) + "\n")

    def _mps_blocks(self):
        """And the blocks, from the stored verdicts like everything else."""
        body = mps_blocks(history.listed(MPS_BLOCKS))
        return self._send(200, "application/json", json.dumps(body) + "\n")

    def do_POST(self):
        if self.path.split("?", 1)[0] == "/api/settings":
            status, body = pool_settings.handle_post(
                self.headers, self.client_address[0], self.rfile.read)
            if status >= 403:
                # Logged, so a refusal from an unexpected peer is visible
                print("web: settings write refused from %s: %s"
                      % (self.client_address[0], body.get("error")), flush=True)
            # Closed after an error: an unread body would be parsed as the next request
            if status != 200:
                self.close_connection = True
            return self._send(status, "application/json", json.dumps(body) + "\n")
        self._send(405, "text/plain; charset=utf-8", "GET only\n")

    def do_PUT(self):
        self._send(405, "text/plain; charset=utf-8", "GET only\n")

    do_DELETE = do_PUT
    do_PATCH = do_PUT

    def log_message(self, fmt, *args):
        # One line per request, without the default's timestamp noise.
        print("web: " + (fmt % args), flush=True)


def main():
    # Before the server, and not on the first request, because the point of
    # it is to observe the pool whether or not anybody has the page open.
    history.History(fetch=fetch_stats, fetch_blocks=fetch_blocks).start()
    api = github_release_api(MINER_DOWNLOAD_URL)
    if api:
        threading.Thread(target=hiveos_refresher, args=(api,),
                         daemon=True).start()
        print("web: resolving the HiveOS package from %s" % api, flush=True)
    server = ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler)
    print("web: serving on 0.0.0.0:%d, reading %s and %s"
          % (LISTEN_PORT, POOL_STATS, RESOLVER_BLOCKS or "no resolver"),
          flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
