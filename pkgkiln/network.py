"""Losing the network: one error for it, whoever ran into it, and an exit code of its own.

pkgkiln.cli catches it for every command, so none ends in a traceback; the preparation's service tries
again after that exit code (system/pkgkiln-prepare@.service), but not after a build that failed.
"""

import os
import re
import socket
import subprocess
import sys
import urllib.parse

# EX_TEMPFAIL of sysexits.h: try again later
TRY_AGAIN = os.EX_TEMPFAIL

# What git says of a server it can't reach (curl's words, and ssh's), unlike one that refuses it
UNREACHABLE = re.compile(
    r"could not resolve|couldn't resolve|failed to connect|couldn't connect|could not connect|connection "
    r"(timed out|refused|reset)|operation timed out|timeout was reached|no route to host|network is unreachable"
    r"|temporary failure in name resolution|name or service not known|recv failure|gnutls recv error"
    r"|early eof|returned error: (429|5\d\d)",
    re.IGNORECASE,
)


class Unreachable(Exception):
    """A server couldn't be reached: no network, or it's down for now."""


def git(command: list[str], url: str) -> None:
    """Run a git command that talks to a remote (as another user, too); Unreachable if it can't."""
    result = subprocess.run(command, stderr=subprocess.PIPE, text=True, check=False)
    if result.returncode == 0:
        sys.stderr.write(result.stderr)
        return
    if found := next((line for line in result.stderr.splitlines() if UNREACHABLE.search(line)), None):
        # "fatal: unable to access 'https://…/': Could not resolve host: …": the last part says it
        reason = re.sub(r"^.*unable to access '[^']*': ", "", found)
        raise Unreachable(f"Can't reach {urllib.parse.urlsplit(url).hostname or url}: {reason}")
    sys.stderr.write(result.stderr)
    raise subprocess.CalledProcessError(result.returncode, command, stderr=result.stderr)


def online(url: str) -> bool:
    """Whether the server of a URL can be reached right now."""
    parts = urllib.parse.urlsplit(url)
    if not parts.hostname:
        return True  # a path or host:path, which says nothing about the network
    try:
        socket.create_connection((parts.hostname, parts.port or 443), timeout=10).close()
    except OSError:
        return False
    return True
