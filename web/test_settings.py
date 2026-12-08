#!/usr/bin/env python3
"""Checks the Settings section's rules: addresses the pool accepts, and the values it saves.

The address cases are avian-sv2's own test vectors, so the page and the pool agree on what
is an address. Run from the repository root:

    python3 web/test_settings.py
"""

import hashlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings  # noqa: E402

FAILED = []


def says(what, got, want):
    if got != want:
        FAILED.append(what)
        print("FAIL %s: got %r, want %r" % (what, got, want))


def base58check(payload):
    alphabet = settings.BASE58
    data = payload + hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    number = int.from_bytes(data, "big")
    out = ""
    while number:
        number, digit = divmod(number, 58)
        out = alphabet[digit] + out
    return "1" * (len(data) - len(data.lstrip(b"\0"))) + out


ok = lambda text, network: settings.check_address(text, network) is None  # noqa: E731

# Mainnet: avian-sv2's descriptor vector, and base58 under both of mainnet's prefixes
says("mainnet bech32", ok("avn1qmyqedhpwefp8qgpdd4enxe043nxe8kulvmavrx", "mainnet"), True)
says("mainnet bech32 upper case",
     ok("AVN1QMYQEDHPWEFP8QGPDD4ENXE043NXE8KULVMAVRX", "mainnet"), True)
says("mainnet p2pkh", ok(base58check(bytes([60]) + b"\x11" * 20), "mainnet"), True)
says("mainnet p2sh", ok(base58check(bytes([122]) + b"\x22" * 20), "mainnet"), True)
says("mainnet wrong prefix", ok(base58check(bytes([0]) + b"\x11" * 20), "mainnet"), False)
says("mainnet bad checksum", ok("avn1qmyqedhpwefp8qgpdd4enxe043nxe8kulvmavry", "mainnet"), False)
says("mixed case", ok("avn1QMYQEDHPWEFP8QGPDD4ENXE043NXE8KULVMAVRX", "mainnet"), False)
says("regtest address on mainnet",
     ok("avnrt1qmyfxjmnhquher0k8lhrpg082rv4j7thpf3suvx", "mainnet"), False)

# Regtest, avian-sv2's vectors
says("regtest p2pkh", ok("mnPBEVKjU1zz9214C7M7Zp4FuurUAsU6ZS", "regtest"), True)
says("regtest p2sh", ok("2N7bauzAGSJTusSf3TUDQzpSDs6hH5qFGjs", "regtest"), True)
says("regtest bech32", ok("avnrt1qmyfxjmnhquher0k8lhrpg082rv4j7thpf3suvx", "regtest"), True)
says("mainnet address on regtest",
     ok("avn1qmyqedhpwefp8qgpdd4enxe043nxe8kulvmavrx", "regtest"), False)
says("not base58", ok("mnPBEVKjU1zz9214C7M7Zp4FuurUAsU6Z0", "regtest"), False)
says("empty", ok("", "regtest"), False)
# Witness v1 is refused by version, as the pool does
says("taproot refused", "witness version" in (settings.check_address(
    "avnrt1pmyfxjmnhquher0k8lhrpg082rv4j7thpf3suvx", "regtest") or ""), True)

# validate()
settings.NETWORK = "regtest"
good = {"coinbase_tag_name": " my pool ", "shares_per_minute": 6,
        "operator_fee_address": "mnPBEVKjU1zz9214C7M7Zp4FuurUAsU6ZS", "operator_fee_bp": 125}
says("valid values", settings.validate(good),
     {"coinbase_tag_name": "my pool", "shares_per_minute": 6.0,
      "operator_fee_address": "mnPBEVKjU1zz9214C7M7Zp4FuurUAsU6ZS", "operator_fee_bp": 125})


def refused(change):
    try:
        settings.validate(dict(good, **change))
    except ValueError:
        return True
    return False


says("slash in tag name", refused({"coinbase_tag_name": "a/b"}), True)
says("non-ASCII tag name", refused({"coinbase_tag_name": "café"}), True)
says("tag name at the limit", refused({"coinbase_tag_name": "x" * 62}), False)
says("tag name over the limit", refused({"coinbase_tag_name": "x" * 63}), True)
says("the longest full tag fits the pool's 83 bytes",
     len(settings.TAG_PREFIX + "x" * settings.MAX_TAG_NAME + "/" + "0" * 8 + "/"), 83)
says("spm too low", refused({"shares_per_minute": 0.1}), True)
says("spm as text", refused({"shares_per_minute": "6"}), True)
says("spm as bool", refused({"shares_per_minute": True}), True)
says("fee too high", refused({"operator_fee_bp": 1001}), True)
says("fee as float", refused({"operator_fee_bp": 1.5}), True)
says("fee without address", refused({"operator_fee_address": ""}), True)
says("no fee, no address", refused({"operator_fee_address": "", "operator_fee_bp": 0}), False)
says("donations only", refused({"operator_fee_bp": 0}), False)
try:
    settings.validate([])
    says("not an object", "accepted", "refused")
except ValueError:
    pass

# Origin must name this page's own host
says("same origin", settings.same_origin({"Origin": "http://umbrel.local:7898",
                                          "Host": "umbrel.local:7898"}), True)
says("other origin", settings.same_origin({"Origin": "http://evil.example",
                                           "Host": "umbrel.local:7898"}), False)
says("no origin", settings.same_origin({"Host": "umbrel.local:7898"}), False)

if FAILED:
    sys.exit("%d failed" % len(FAILED))
print("all passed")
