# The one service that may ask the node what became of a block.
#
# Python's standard library only, so this needs no package index at build time
# and has no dependency to go stale. Same base and same shape as the web
# service, deliberately: this exists so that the service with the published
# port does not hold the node's RPC credentials, and that argument is only
# worth making if this one is no harder to audit.

FROM python:3.13-slim-bookworm

RUN useradd --system --create-home --home-dir /app --uid 10004 resolver

COPY resolver/resolver.py /app/resolver.py
# Shared with the web service, which serves the same endpoint. It reads the
# port out of LISTEN_PORT, which is why that is set below rather than left to
# resolver.py's own default: one value, read by both the server and the thing
# that checks it.
COPY scripts/healthcheck-http.py /usr/local/bin/healthcheck
RUN chmod 0444 /app/resolver.py && chmod 0555 /usr/local/bin/healthcheck

USER resolver
WORKDIR /app

# No EXPOSE, for the same reason the pool does not declare its stats port:
# `docker run -P` publishes every exposed port, and a published port on the
# one container holding RPC credentials is the single thing this service was
# built to avoid. Not declaring it cannot be overridden by a flag.
ENV LISTEN_PORT=3335
ENV PYTHONUNBUFFERED=1
# /app is this user's home and so the one writable thing in the image. One
# module is not worth a __pycache__ in it.
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "/app/resolver.py"]
