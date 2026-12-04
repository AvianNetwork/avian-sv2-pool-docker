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
| `COINBASE_TAG_FILE` | Path for a tag of this install's own (`/avian-sv2/<8 hex>/`), made on first start. The resolver finds blocks by walking the chain for the pool's tag, so pools that share a tag see each other's blocks. `AVIAN_SV2_COINBASE_TAG` wins over it. |
| `OPERATOR_FEE_ADDRESS`, `OPERATOR_FEE_BP` | An operator fee in hundredths of a percent, and where donations go. Unset takes nothing. |

## Building locally

From the repository root:

```
docker build -f pool/Dockerfile -t avian-sv2-pool .
docker build -f resolver/Dockerfile -t avian-sv2-pool-resolver .
docker build -f web/Dockerfile -t avian-sv2-pool-web .
```

The web page reads its settings from the environment; see the top of `web/app.py` and `web/history.py`. `NETWORK=mainnet` gives the mainnet identity (anything else is a test chain), `MINING_HINT` and `MINING_HINT_X16RT` are the connect commands, with `HOST`, `ADDRESS` and `POOL` as placeholders, and `NODE_NOTE` replaces the sentence about not needing your own node, for a pool that runs on the miner's own node.

`pool/Dockerfile` takes `AVIAN_SV2_REF` and `AVIAN_REF` build arguments, the avian-sv2 and Avian Core commits it builds from.

Tests for the page and resolver need only Python:

```
python3 web/test_app.py
python3 web/test_history.py
python3 resolver/test_resolver.py
```

## Publishing

Run the **Publish images** workflow with a version (for example `1.0.0`). It builds each image on native amd64 and arm64 runners and prints the multi-arch digest that the Umbrel package pins.

## Licence

MIT, see [LICENSE](LICENSE).
