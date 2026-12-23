"""The AUR's RPC interface (aurweb, version 5): package information and search
(docs/design/library.md, step 4).

At $AUR_LOCATION, else https://aur.archlinux.org, as aurutils' aur query. Information is asked for
by POST, a hundred names a request, so long lists stay within the limits of a URL.
"""

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from typing import Any

from pkgkiln import network

# The fields a search can look by (aurweb's by=)
SEARCH_FIELDS = (
    "name",
    "name-desc",
    "maintainer",
    "depends",
    "makedepends",
    "optdepends",
    "checkdepends",
    "submitter",
    "provides",
    "conflicts",
    "replaces",
    "keywords",
    "groups",
    "comaintainers",
)

BATCH = 100


class AurError(Exception):
    """The AUR couldn't be asked, or answered with an error."""


class AurUnreachable(AurError, network.Unreachable):
    """The AUR couldn't be asked: no network, or it's down for now."""


def location() -> str:
    """The AUR's address, as aurutils takes it."""
    return os.environ.get("AUR_LOCATION", "https://aur.archlinux.org").rstrip("/")


def call(path: str, data: dict[str, Any] | list[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    """The results of a request to the RPC, GET without data, else POST."""
    url = f"{location()}/rpc/v5/{path}"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    request = urllib.request.Request(url, data=body, headers={"User-Agent": "pkgkiln"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        kind = AurUnreachable if error.code == 429 or error.code >= 500 else AurError
        raise kind(f"the AUR didn't answer: {error}") from error
    except (OSError, http.client.HTTPException) as error:
        raise AurUnreachable(f"Can't reach the AUR: {getattr(error, 'reason', error)}") from error
    except ValueError as error:
        raise AurError(f"the AUR didn't answer: {error}") from error
    if not isinstance(answer, dict) or answer.get("type") == "error":
        raise AurError(
            f"the AUR answered with an error: {answer.get('error') if isinstance(answer, dict) else answer}"
        )
    return list(answer.get("results", []))


def flagged(record: dict[str, Any]) -> str:
    """Since when a package is flagged out of date, empty if it isn't."""
    since = record.get("OutOfDate")
    return f"flagged out of date since {time.strftime('%Y-%m-%d', time.gmtime(since))}" if since else ""


def info(names: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The AUR's packages of names, by pkgname; a name the AUR doesn't have is left out."""
    names = sorted(set(names))
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(names), BATCH):
        for package in call("info", [("arg[]", name) for name in names[start : start + BATCH]]):
            found[package["Name"]] = package
    return found


def search(term: str, by: str = "name-desc") -> list[dict[str, Any]]:
    """The AUR's packages a search finds, by a field of SEARCH_FIELDS."""
    if by not in SEARCH_FIELDS:
        raise ValueError(f"not a field to search by: {by} ({', '.join(SEARCH_FIELDS)})")
    return call(f"search/{urllib.parse.quote(term, safe='')}?by={by}")


def answers() -> bool:
    """Whether the AUR answers at all, e.g. not during an outage of the network or its DNS."""
    try:
        call("info", [("arg[]", "aurutils")])
    except AurError:
        return False
    return True
