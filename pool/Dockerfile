# syntax=docker/dockerfile:1
#
# The Avian Stratum v2 solo pool (avian-sv2-solo), for linux/amd64 and linux/arm64.
#
# Both sources come from git at pinned commits. The pool links avian-pow, which compiles
# Avian Core's own src/algo rather than reimplementing X16RT or MinotaurX; without those
# sources it builds a stub and refuses to start.
#
#   docker buildx build -f pool/Dockerfile .

ARG DEBIAN_VERSION=bookworm-20250929-slim
ARG RUST_VERSION=1.90-bookworm

FROM rust:${RUST_VERSION} AS build

ARG AVIAN_SV2_REPO=https://github.com/cdonnachie/avian-sv2.git
ARG AVIAN_SV2_REF=9ea14d5ffebff69739a9a742d428526120d9da84
# v5.0.6
ARG AVIAN_REPO=https://github.com/AvianNetwork/Avian.git
ARG AVIAN_REF=e9d52a981afa7b91e48cbea1059bf5f068121063

RUN apt-get update && apt-get install --no-install-recommends -y git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /avian
RUN git init -q . && git remote add origin "${AVIAN_REPO}" \
    && git fetch -q --depth 1 origin "${AVIAN_REF}" && git checkout -q --detach FETCH_HEAD

WORKDIR /src
RUN git init -q . && git remote add origin "${AVIAN_SV2_REPO}" \
    && git fetch -q --depth 1 origin "${AVIAN_SV2_REF}" && git checkout -q --detach FETCH_HEAD

ENV AVIAN_SRC=/avian/src
RUN cargo build --release --locked -p avian-sv2-solo \
    && strip target/release/avian-sv2-solo

FROM debian:${DEBIAN_VERSION}

RUN apt-get update && apt-get install --no-install-recommends -y libstdc++6 \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --system --create-home --home-dir /data --uid 10002 pool

COPY --from=build /src/target/release/avian-sv2-solo /usr/local/bin/avian-sv2-solo
COPY --chmod=0755 pool/entrypoint.sh /usr/local/bin/entrypoint.sh

USER pool
WORKDIR /data
# The pool's authority key lives here; miners pin it, so it must survive a restart
VOLUME ["/data"]

# Only the mining port. The stats port is not declared, so `docker run -P` cannot publish it.
EXPOSE 3333
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
