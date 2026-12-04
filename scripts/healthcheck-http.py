#!/usr/bin/env python3
"""Does this service answer its own /healthz?

Shared by the web page and the resolver, which are the same shape on purpose
and both serve the same endpoint. The port comes from LISTEN_PORT, the one
variable the service itself reads for it, so a health check cannot end up
asking a port the service is not on. Each image sets a default for it.

A file in the image rather than a command in compose.yaml and the quadlet
unit, because a health command written into a unit file does not survive
quadlet: it eats the trailing double quote of the value and hands /bin/sh an
unterminated string. That is not a theory. Nine consecutive failures on this
page's container read "Syntax error: Unterminated quoted string" while the
page itself was serving. One word in the unit has nothing left to quote.

No try/except. urlopen raises, python exits non-zero, and the traceback is
what podman records as the check's output, which says more about why than any
message written here would.
"""

import os
import sys
import urllib.request

port = os.environ.get("LISTEN_PORT")
if not port:
    sys.exit("healthcheck: LISTEN_PORT is unset, so there is no port to ask")

urllib.request.urlopen("http://127.0.0.1:%s/healthz" % port, timeout=3)
