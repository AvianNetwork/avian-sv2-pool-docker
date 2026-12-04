# The read-only page over the pool's stats JSON.
#
# Python's standard library only, so this needs no package index at build time
# and has no dependency to go stale.

FROM python:3.13-slim-bookworm

RUN useradd --system --create-home --home-dir /app --uid 10003 web

COPY web/app.py /app/app.py
COPY web/history.py /app/history.py
COPY web/settings.py /app/settings.py
# The Avian Network brand files: logo and the two brand typefaces, served
# from this image so the page needs no CDN and the CSP can stay at 'self'.
# See web/assets/README.md.
COPY web/assets /app/assets
# Shared with the resolver, which serves the same endpoint. It reads the port
# out of LISTEN_PORT, which is why that is set below rather than left to
# app.py's own default: one value, read by both the server and the thing that
# checks it.
COPY scripts/healthcheck-http.py /usr/local/bin/healthcheck
RUN chmod 0444 /app/app.py /app/history.py /app/settings.py && chmod -R a-w /app/assets     && chmod 0555 /usr/local/bin/healthcheck

# The mount point for the history volume, owned by the service user.
# Docker copies this path's ownership into a fresh named volume; without
# it the volume arrives owned by root and the sampler, which does not run
# as root, has nowhere to write.
RUN install -d -o web -g web -m 0755 /data

USER web
WORKDIR /app

EXPOSE 8080
ENV LISTEN_PORT=8080
ENV PYTHONUNBUFFERED=1
# app.py imports history.py, and without this Python would write a
# __pycache__ into /app, which is the service user's home and so the one
# writable thing in the image. One small module is not worth caching.
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT ["python3", "/app/app.py"]
