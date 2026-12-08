"""Pool settings the page may change, where a deployment turns them on.

Off unless SETTINGS_FILE is set, so a public deployment stays read-only. The
Umbrel app sets it: the file lives on this service's volume, the pool mounts
that volume read-only, and the pool's entrypoint restarts the pool whenever the
file changes. The entrypoint checks every line again, so this module is the
friendly check and not the only one.

Writes are refused unless they come through the proxy that holds the login
(TRUSTED_PROXY), carry JSON, and name this page's own host as their Origin.
Other containers on the same network can reach this port without any login.
"""

import hashlib
import json
import os
import socket

SETTINGS_FILE = os.environ.get("SETTINGS_FILE", "").strip()
TRUSTED_PROXY = [s.strip() for s in os.environ.get("TRUSTED_PROXY", "").split(",")
                 if s.strip()]
NETWORK = os.environ.get("NETWORK", "").strip().lower()

# The coinbase tag is /avian-sv2/<name>/<install id>/, and only the name is a setting.
# The id is the install's 8 hex digits, kept so that two installs with the same name
# do not list each other's blocks. The pool's limit is 83 bytes (avian-tdp
# MAX_COINBASE_TAG: a 100-byte scriptSig less the height push and an extended
# channel's 12-byte extranonce), which leaves 62.
MAX_TAG = 83
TAG_PREFIX = "/avian-sv2/"
INSTALL_ID_LEN = 8
MAX_TAG_NAME = MAX_TAG - len(TAG_PREFIX) - 1 - INSTALL_ID_LEN - 1
MAX_FEE_BP = 1000     # 10%; the pool allows the whole coinbase, this page does not
SPM_MIN, SPM_MAX, SPM_DEFAULT = 0.5, 60.0, 4.5
MAX_BODY = 4096

KEYS = ("coinbase_tag_name", "shares_per_minute", "operator_fee_address", "operator_fee_bp")
DEFAULTS = {"coinbase_tag_name": "", "shares_per_minute": SPM_DEFAULT,
            "operator_fee_address": "", "operator_fee_bp": 0}


def enabled():
    return bool(SETTINGS_FILE)


# --- Addresses, by the same rules as avian-sv2's Address::decode ----------------

BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
BECH32_HRPS = ("avn", "tavn", "tavn4", "avnrt")


def chain_params(network=None):
    """(pubkey prefix, script prefix, bech32 hrp) for the page's NETWORK."""
    network = NETWORK if network is None else network
    if network in ("mainnet", "main"):
        return 60, 122, "avn"
    hrp = {"testnet4": "tavn4", "regtest": "avnrt"}.get(network, "tavn")
    return 111, 196, hrp


def _base58check(text):
    number = 0
    for char in text:
        digit = BASE58.find(char)
        if digit < 0:
            raise ValueError("it has a character base58 does not use: %r" % char)
        number = number * 58 + digit
    body = number.to_bytes((number.bit_length() + 7) // 8, "big") if number else b""
    raw = b"\0" * (len(text) - len(text.lstrip("1"))) + body
    if len(raw) < 5:
        raise ValueError("it is too short")
    payload, check = raw[:-4], raw[-4:]
    if hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4] != check:
        raise ValueError("its checksum is wrong; check for a typing mistake")
    return payload


def _polymod(values):
    generator = (0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3)
    check = 1
    for value in values:
        top = check >> 25
        check = (check & 0x1ffffff) << 5 ^ value
        for i in range(5):
            if (top >> i) & 1:
                check ^= generator[i]
    return check


def _bech32(text, hrp_expected):
    if text.lower() != text and text.upper() != text:
        raise ValueError("it mixes upper and lower case")
    lower = text.lower()
    at = lower.rfind("1")
    hrp, data = lower[:at], lower[at + 1:]
    if not hrp or len(data) < 6:
        raise ValueError("it is not a valid bech32 address")
    if hrp != hrp_expected:
        raise ValueError("it is for another network (%s1..., this pool needs %s1...)"
                         % (hrp, hrp_expected))
    values = []
    for char in data:
        if char not in BECH32:
            raise ValueError("it has a character bech32 does not use: %r" % char)
        values.append(BECH32.index(char))
    if values[0] != 0:
        raise ValueError("witness version %d is not supported; use a avn1q... address"
                         % values[0])
    expanded = [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]
    if _polymod(expanded + values) != 1:
        raise ValueError("its checksum is wrong; check for a typing mistake")
    acc = bits = 0
    program = []
    for value in values[1:-6]:
        acc = (acc << 5) | value
        bits += 5
        while bits >= 8:
            bits -= 8
            program.append((acc >> bits) & 0xff)
    if bits >= 5 or (acc << (8 - bits)) & 0xff:
        raise ValueError("it is not a valid bech32 address")
    if len(program) not in (20, 32):
        raise ValueError("a %d-byte witness program is not supported" % len(program))


def check_address(text, network=None):
    """None when the pool will accept text as a payout address, else why not."""
    pubkey, script, hrp = chain_params(network)
    try:
        if not text:
            raise ValueError("it is empty")
        if len(text) > 90:
            raise ValueError("it is too long")
        if any(text.lower().startswith(h + "1") for h in BECH32_HRPS):
            _bech32(text, hrp)
        else:
            payload = _base58check(text)
            if len(payload) != 21:
                raise ValueError("it is not an address")
            if payload[0] not in (pubkey, script):
                raise ValueError("it is for another network")
    except ValueError as exc:
        return "That address cannot be used: %s." % exc
    return None


# --- Reading, checking and writing -------------------------------------------

def read():
    """The saved values over the defaults, and whether a file exists."""
    values = dict(DEFAULTS)
    try:
        with open(SETTINGS_FILE, encoding="ascii", errors="replace") as handle:
            lines = handle.read(MAX_BODY).splitlines()
    except OSError:
        return values, False
    for line in lines:
        key, sep, value = line.partition("=")
        if not sep or key not in KEYS:
            continue
        if key == "shares_per_minute":
            try:
                values[key] = float(value)
            except ValueError:
                pass
        elif key == "operator_fee_bp":
            if value.isdigit():
                values[key] = int(value)
        else:
            values[key] = value
    return values, True


def validate(data):
    """Clean values from a request body, or raise ValueError with a message."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object.")
    tag = data.get("coinbase_tag_name", "")
    if not isinstance(tag, str):
        raise ValueError("The tag name must be text.")
    tag = tag.strip()
    if any(not 0x20 <= ord(c) <= 0x7e for c in tag) or "/" in tag:
        raise ValueError("The tag name may use plain ASCII letters, digits, spaces "
                         "and punctuation other than /.")
    if len(tag) > MAX_TAG_NAME:
        raise ValueError("The tag name is %d characters; the most is %d."
                         % (len(tag), MAX_TAG_NAME))
    spm = data.get("shares_per_minute", SPM_DEFAULT)
    if isinstance(spm, bool) or not isinstance(spm, (int, float)) \
            or not SPM_MIN <= spm <= SPM_MAX:
        raise ValueError("Shares per minute must be between %g and %g." % (SPM_MIN, SPM_MAX))
    spm = round(float(spm), 2)
    address = data.get("operator_fee_address", "")
    if not isinstance(address, str):
        raise ValueError("The address must be text.")
    address = address.strip()
    bp = data.get("operator_fee_bp", 0)
    if isinstance(bp, bool) or not isinstance(bp, int) or not 0 <= bp <= MAX_FEE_BP:
        raise ValueError("The fee must be between 0 and %g%%." % (MAX_FEE_BP / 100))
    if address:
        problem = check_address(address)
        if problem:
            raise ValueError(problem)
    elif bp:
        raise ValueError("A fee needs an address to pay it to.")
    return {"coinbase_tag_name": tag, "shares_per_minute": spm,
            "operator_fee_address": address, "operator_fee_bp": bp}


def write(values):
    """Atomically, so the pool never reads half a file."""
    text = "".join("%s=%s\n" % (key, values[key]) for key in KEYS)
    temp = SETTINGS_FILE + ".tmp"
    with open(temp, "w", encoding="ascii") as handle:
        handle.write(text)
    os.chmod(temp, 0o644)
    os.replace(temp, SETTINGS_FILE)


def info():
    if not enabled():
        return {"enabled": False}
    values, saved = read()
    return {"enabled": True, "saved": saved, "values": values,
            "tag_prefix": TAG_PREFIX,
            "limits": {"tag_name": MAX_TAG_NAME, "spm_min": SPM_MIN, "spm_max": SPM_MAX,
                       "spm_default": SPM_DEFAULT, "fee_bp_max": MAX_FEE_BP},
            "hrp": chain_params()[2]}


# --- Who may write -----------------------------------------------------------

def default_gateway():
    """The container's default gateway: where umbrelOS 1.x's proxy connects from."""
    try:
        with open("/proc/net/route") as handle:
            for line in handle.read().splitlines()[1:]:
                fields = line.split()
                if len(fields) > 2 and fields[1] == "00000000":
                    return socket.inet_ntoa(bytes.fromhex(fields[2])[::-1])
    except (OSError, ValueError):
        pass
    return None


def trusted(peer):
    """Whether peer is the proxy that holds the login."""
    if peer.startswith("::ffff:"):
        peer = peer[7:]
    for entry in TRUSTED_PROXY:
        if entry == "gateway":
            if peer == default_gateway():
                return True
            continue
        try:
            addresses = {info[4][0] for info in socket.getaddrinfo(entry, None)}
        except OSError:
            continue
        if peer in addresses:
            return True
    return False


def same_origin(headers):
    origin = headers.get("Origin") or ""
    host = headers.get("Host") or ""
    if "://" not in origin or not host:
        return False
    return origin.split("://", 1)[1].rstrip("/") == host


def handle_post(headers, peer, read_body):
    """(status, body dict) for a POST to /api/settings."""
    if not enabled():
        return 404, {"error": "Settings are not enabled here."}
    content_type = (headers.get("Content-Type") or "").split(";")[0].strip().lower()
    if content_type != "application/json" or not same_origin(headers):
        return 403, {"error": "Refused."}
    if not trusted(peer):
        return 403, {"error": "Settings can only be changed through the app's own page."}
    try:
        length = int(headers.get("Content-Length") or "0")
    except ValueError:
        length = -1
    if not 0 < length <= MAX_BODY:
        return 400, {"error": "The request is empty or too large."}
    try:
        values = validate(json.loads(read_body(length).decode("utf-8")))
    except (ValueError, UnicodeDecodeError) as exc:
        return 400, {"error": str(exc)}
    try:
        write(values)
    except OSError as exc:
        return 500, {"error": "The settings could not be saved (%s)." % exc.strerror}
    return 200, {"ok": True, "values": values}
