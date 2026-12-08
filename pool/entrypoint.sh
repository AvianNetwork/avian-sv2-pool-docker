#!/bin/sh
# Starts the solo pool, with the settings that cannot be written as fixed flags in a
# compose file assembled here instead, and restarts it when the settings file changes.
#
# The operator fee is either absent or an address and a rate: an empty --operator-fee= is
# an error, not "no fee", so it is passed as AVIAN_SV2_ variables, where blank means unset.
#
# SETTINGS_FILE (optional) is written by the web page's Settings section. Its lines win
# over the environment, each checked against a strict pattern. When the file changes the
# pool is stopped and started again with the new values. If the pool refuses them and
# exits straight away, it starts again without them until the file changes.
set -eu

# The pool stamps every line it prints, in UTC, on stderr; these lines match it.
say() {
  echo "[$(date -u '+%Y-%m-%d %H:%M:%SZ')] pool: $*" >&2
}

case "${1:-}" in
  -h|--help) exec avian-sv2-solo "$@" ;;
esac

BASE_TAG="${AVIAN_SV2_COINBASE_TAG:-}"
BASE_SPM="${AVIAN_SV2_SHARES_PER_MINUTE:-}"
BASE_ADDRESS="${OPERATOR_FEE_ADDRESS:-}"
BASE_BP="${OPERATOR_FEE_BP:-0}"
SETTINGS_FILE="${SETTINGS_FILE:-}"

# A tag of this install's own, made once and kept beside the pool key. The resolver finds
# blocks by walking the chain for the tag, so a tag shared with other pools would list
# their blocks as this pool's.
if [ -z "$BASE_TAG" ] && [ -n "${COINBASE_TAG_FILE:-}" ]; then
  if [ ! -s "$COINBASE_TAG_FILE" ]; then
    printf '/avian-sv2/%s/\n' "$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')" > "$COINBASE_TAG_FILE"
  fi
  BASE_TAG="$(head -n1 "$COINBASE_TAG_FILE")"
fi

# The install's id, the hex of that tag. A name set on the page goes before it rather than
# replacing it, so two installs that pick the same name still stamp different tags.
INSTALL_ID=""
case "$BASE_TAG" in
  /avian-sv2/????????/)
    INSTALL_ID="${BASE_TAG#/avian-sv2/}"; INSTALL_ID="${INSTALL_ID%/}"
    case "$INSTALL_ID" in *[!0-9a-f]*) INSTALL_ID="" ;; esac ;;
esac

# One setting's value, if its line matches the pattern exactly
setting() {
  LC_ALL=C grep -E "^$1=$2\$" "$SETTINGS_FILE" 2>/dev/null | head -n1 | cut -d= -f2-
}

fingerprint() {
  if [ -n "$SETTINGS_FILE" ] && [ -f "$SETTINGS_FILE" ]; then cksum < "$SETTINGS_FILE"; fi
}

# Sets the pool's variables for one start. $1 = 1 to apply the settings file.
configure() {
  TAG="$BASE_TAG"; SPM="$BASE_SPM"; ADDRESS="$BASE_ADDRESS"; BP="$BASE_BP"
  if [ "$1" = 1 ] && [ -n "$SETTINGS_FILE" ] && [ -f "$SETTINGS_FILE" ]; then
    # The name goes between /avian-sv2/ and the install id: at most 62 printable
    # characters, no slash, so the tag stays within the pool's 83 bytes (71 without an id)
    if [ -n "$INSTALL_ID" ]; then
      name=$(setting coinbase_tag_name '[ -.0-~]{1,62}')
      if [ -n "$name" ]; then TAG="/avian-sv2/$name/$INSTALL_ID/"; fi
    else
      name=$(setting coinbase_tag_name '[ -.0-~]{1,71}')
      if [ -n "$name" ]; then TAG="/avian-sv2/$name/"; fi
    fi
    v=$(setting shares_per_minute '[0-9]{1,2}(\.[0-9]{1,2})?')
    if [ -n "$v" ]; then SPM="$v"; fi
    v=$(setting operator_fee_bp '[0-9]{1,4}')
    if [ -n "$v" ]; then BP="$v"; fi
    v=$(setting operator_fee_address '[A-Za-z0-9]{25,90}')
    if grep -q '^operator_fee_address=' "$SETTINGS_FILE"; then ADDRESS="$v"; fi
    say "settings from $SETTINGS_FILE"
  fi

  case "$BP" in
    ''|*[!0-9]*)
      say "the fee is hundredths of a percent as a whole number, not '$BP'"
      return 1 ;;
  esac
  if [ -n "$ADDRESS" ]; then
    # The pool pays donations to the fee address: an address with a fee of 0 is the
    # donations-only setup.
    if [ "$BP" -gt 0 ]; then
      say "fee and donations to $ADDRESS, fee $((BP / 100)).$(printf '%02d' $((BP % 100)))%"
    else
      say "no fee; donations to $ADDRESS"
    fi
  elif [ "$BP" -gt 0 ]; then
    say "a fee of $BP hundredths of a percent and no address to pay it to"
    return 1
  else
    say "no fee address, so nothing is taken from anyone and a donate/<percent>/"
    say "prefix is logged and then ignored"
    BP=""
  fi
  export AVIAN_SV2_COINBASE_TAG="$TAG" AVIAN_SV2_SHARES_PER_MINUTE="$SPM"
  export AVIAN_SV2_OPERATOR_FEE="$ADDRESS" AVIAN_SV2_OPERATOR_FEE_BP="$BP"
}

# Without a settings file there is nothing to watch: hand over to the pool as before
if [ -z "$SETTINGS_FILE" ]; then
  configure 0 || exit 2
  exec avian-sv2-solo "$@"
fi

stopping=0; pid=""
trap 'stopping=1; if [ -n "$pid" ]; then kill -TERM "$pid" 2>/dev/null || true; fi' TERM INT
ignored=""   # the fingerprint of settings the pool refused
while :; do
  seen=$(fingerprint)
  apply=1
  if [ -n "$seen" ] && [ "$seen" = "$ignored" ]; then apply=0; fi
  if ! configure "$apply"; then
    if [ "$apply" = 1 ]; then
      say "the saved settings cannot be used; starting without them"
      ignored="$seen"; continue
    fi
    exit 2
  fi
  started=$(date +%s)
  avian-sv2-solo "$@" &
  pid=$!
  restart=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 2 & wait $! || true
    if [ "$stopping" = 1 ]; then break; fi
    if [ "$(fingerprint)" != "$seen" ]; then
      say "the settings changed; restarting"
      restart=1
      kill -TERM "$pid" 2>/dev/null || true
      break
    fi
  done
  status=0; wait "$pid" || status=$?
  pid=""
  if [ "$stopping" = 1 ]; then exit "$status"; fi
  if [ "$restart" = 1 ]; then continue; fi
  if [ "$apply" = 1 ] && [ -n "$seen" ] && [ $(( $(date +%s) - started )) -lt 15 ]; then
    say "the pool stopped at once with the saved settings (status $status); starting without them"
    ignored="$seen"; continue
  fi
  exit "$status"
done
