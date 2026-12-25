"""Indeed posting links, recognised for the fetch tool."""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

_KEY = re.compile(r"[0-9a-f]{16}")


def extract_indeed_job_key(url: str) -> str | None:
    """The key in an Indeed ``/viewjob?jk=<key>`` link, else None.

    Any country's site will do: a key names the same posting on all of them.
    """
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").rstrip(".").casefold()
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not (host == "indeed.com" or host.endswith(".indeed.com")):
        return None
    if parsed.path.rstrip("/") not in ("/viewjob", "/m/viewjob"):
        return None
    key = (parse_qs(parsed.query).get("jk") or [""])[0]
    return key if _KEY.fullmatch(key) else None
