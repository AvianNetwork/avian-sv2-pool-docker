![Avian Solo Pool](web/assets/pool-banner.jpg)

# Avian Stratum v2 solo pool images

Container images for a Stratum v2 solo pool on the Avian Network, as run by the **Avian Solo Pool** app in the [Avian umbrelOS app store](https://github.com/AvianNetwork/umbrel-app-store). They work anywhere Docker does, next to an Avian Core node with its Stratum v2 Template Provider turned on.

| Image | What it is |
|---|---|
| `ghcr.io/aviannetwork/avian-sv2-pool` | `avian-sv2-solo` from [avian-sv2](https://github.com/cdonnachie/avian-sv2), built against Avian Core's own proof of work code |
| `ghcr.io/aviannetwork/avian-sv2-pool-resolver` | Checks with the node what became of each block the pool submitted. The only service that holds RPC credentials |
| `ghcr.io/aviannetwork/avian-sv2-pool-web` | The read-only page: miners, hashrate, a week of charts, blocks found, and how to connect a miner |

All three are built for `linux/amd64` and `linux/arm64`. The web page and resolver use Python's standard library only.

## How they fit together

```
aviand (Template Provider)  --->  pool  --->  web
        ^                          |          ^
        |                          v          |
        \--------- RPC -------  resolver -----/
```

- The pool takes templates from the node over Stratum v2 and serves miners on port 3333. Its stats are JSON on port 3334, which should not be published.
- The resolver reads the pool's stats and asks the node over RPC whether each block connected. It serves `/blocks` on port 3335.
- The web page reads both and serves on port 8080. It needs no RPC credentials.

The node's Template Provider has no client authentication: anything that reaches its port can use it. Keep it on a private network and limit it with `-sv2allowip`.

## Running the pool

The pool's flags are in `avian-sv2-solo --help`; each also reads from an `AVIAN_SV2_` variable named after it. The Umbrel app runs:

```
--chain=main --connect=<node>:8442 --mining-bind=0.0.0.0:3333 --stats-bind=0.0.0.0:3334
--allow-public-bind --payout-state=/data/payout-state --insecure-tofu --pool-key=/data/pool-authority-key
```

Keep `/data` on a volume: miners pin the pool's authority key, and the payout state records which address each descriptor pays next.

| Variable | Purpose |
|---|---|
| `COINBASE_TAG_FILE` | Path for a tag of this install's own (`/avian-sv2/<8 hex>/`), made on first start. The resolver finds blocks by walking the chain for the pool's tag, so pools that share a tag see each other's blocks. A name set on the page goes before the hex, which stays. `AVIAN_SV2_COINBASE_TAG` wins over it. |
| `OPERATOR_FEE_ADDRESS`, `OPERATOR_FEE_BP` | An operator fee in hundredths of a percent, and where donations go. Unset takes nothing. |
| `SETTINGS_FILE` | The settings the web page saves (see below). Its values win over the variables above, and the pool restarts whenever the file changes. If the pool refuses them at start, it runs without them until the file changes again. |

## Settings from the page

With `SETTINGS_FILE` set on the web service, the page gets a Settings section: the coinbase tag's name (the tag is `/avian-sv2/<name>/<install id>/`, the install id being the 8 hex digits of `COINBASE_TAG_FILE`, so installs that pick the same name still stamp different tags; `/avian-sv2/<name>/` when the tag comes from `AVIAN_SV2_COINBASE_TAG` instead), shares per minute, and a fee and donation address with its fee (at most 10%). The page writes the file on its own volume; the pool mounts that volume read-only and reads the same path. Without the variable the page stays read-only, as on a public deployment.

Only requests through the proxy that holds the login may save: `TRUSTED_PROXY` lists host names, or `gateway` for the container's default gateway, which is where umbrelOS 1.x's proxy connects from. A save must also be JSON with an `Origin` naming the page's own host. Other containers on the same network can reach the page without any login, so the check matters.

The page checks addresses by the same rules as the pool, for the chain named in `NETWORK`.

## Building locally

From the repository root:

```
docker build -f pool/Dockerfile -t avian-sv2-pool .
docker build -f resolver/Dockerfile -t avian-sv2-pool-resolver .
docker build -f web/Dockerfile -t avian-sv2-pool-web .
```

The web page reads its settings from the environment; see the top of `web/app.py` and `web/history.py`. `NETWORK=mainnet` gives the mainnet identity (anything else is a test chain), `MINING_HINT` and `MINING_HINT_X16RT` are the connect commands, with `HOST`, `ADDRESS` and `POOL` as placeholders, and `HOME_POOL=1` words the page for a pool on its miners' own node: no case for a solo pool, a short "Good to know" list in place of the deployment's limits, and a footer without the wording meant for strangers' deployments.

`pool/Dockerfile` takes `AVIAN_SV2_REF` and `AVIAN_REF` build arguments, the avian-sv2 and Avian Core commits it builds from.

Tests for the page and resolver need only Python:

```
python3 web/test_app.py
python3 web/test_history.py
python3 web/test_settings.py
python3 resolver/test_resolver.py
```

## Publishing

Run the **Publish images** workflow with a version (for example `1.0.0`). It builds each image on native amd64 and arm64 runners and prints the multi-arch digest that the Umbrel package pins.

## Licence

MIT, see [LICENSE](LICENSE).
