#!/bin/sh
# Starts the solo pool, with the one pair of flags that cannot be written in
# compose.yaml assembled here instead.
#
# Every other flag the pool takes is a fixed line in the compose command,
# because every deployment passes it. The operator fee is different: it is
# either absent or a pair of flags, and an empty --operator-fee= is not the
# same as no --operator-fee at all. The pool refuses an empty address, which
# is right, so a `${OPERATOR_FEE_ADDRESS:-}` in an exec-form command list
# would turn "charge nothing" into a pool that will not start.
set -eu

# The pool stamps every line it prints, in UTC, and prints all of them on
# stderr. These lines match it on both counts: one stream and one time
# format, so the container log reads in order and lines up against a node's
# debug.log and a miner's output, which is the whole point of the stamp.
say() {
  echo "[$(date -u '+%Y-%m-%d %H:%M:%SZ')] pool: $*" >&2
}

# Help is the pool's to print, and nothing of this script's belongs in front
# of it. `docker run avian-sv2-solo --help` is how someone finds out what the
# flags below even are.
case "${1:-}" in
  -h|--help) exec avian-sv2-solo "$@" ;;
esac

# A tag of this install's own, made once and kept beside the pool key. The resolver finds
# blocks by walking the chain for the tag, so a tag shared with other pools would list
# their blocks as this pool's.
if [ -z "${AVIAN_SV2_COINBASE_TAG:-}" ] && [ -n "${COINBASE_TAG_FILE:-}" ]; then
  if [ ! -s "$COINBASE_TAG_FILE" ]; then
    printf '/avian-sv2/%s/\n' "$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')" > "$COINBASE_TAG_FILE"
  fi
  AVIAN_SV2_COINBASE_TAG="$(head -n1 "$COINBASE_TAG_FILE")"
  export AVIAN_SV2_COINBASE_TAG
fi

ADDRESS="${OPERATOR_FEE_ADDRESS:-}"
BP="${OPERATOR_FEE_BP:-0}"

set -- avian-sv2-solo "$@"

case "$BP" in
  ''|*[!0-9]*)
    say "OPERATOR_FEE_BP is hundredths of a percent as a whole number, not '$BP'"
    exit 2
    ;;
esac

if [ -n "$ADDRESS" ]; then
  # One address for two things, because the pool pays donations to the fee
  # address. A `donate/<percent>/` prefix on a miner's --sv2-user is parsed
  # whether or not this is set; what changes is whether there is anywhere to
  # send it. An address with OPERATOR_FEE_BP at 0 is the donations-only
  # setup: nothing is taken from anyone, and a miner that chooses to leave
  # some of its reward has somewhere to leave it.
  set -- "$@" --operator-fee="$ADDRESS" --operator-fee-bp="$BP"
  if [ "$BP" -gt 0 ]; then
    say "fee and donations to $ADDRESS, fee $((BP / 100)).$(printf '%02d' $((BP % 100)))%"
  else
    say "no fee; donations to $ADDRESS"
  fi
elif [ "$BP" -gt 0 ]; then
  say "OPERATOR_FEE_BP is $BP and there is no OPERATOR_FEE_ADDRESS to pay it to"
  exit 2
else
  say "no OPERATOR_FEE_ADDRESS, so nothing is taken from anyone and a"
  say "donate/<percent>/ prefix is logged and then ignored"
fi

exec "$@"
