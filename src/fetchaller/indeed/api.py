"""Transport and parsing for ca.indeed.com.

Structured data only: no API key, and no browser unless Indeed challenges.

**One request per search, because the second one stopped paying.** A probe run
found the default page was 100% sponsored while ``start=1`` returned a disjoint
all-organic 15 — two requests for thirty postings. On re-test hours later
``start=1`` and ``start=2`` both returned the login wall ("To see more than one
page of jobs"), 131,902 bytes and zero cards, every time.

So the offset is not a stable surface. The client fetches the one page that
reliably answers and reports that it stopped there. If a future probe shows an
offset working again, verify it in the same session as the default page before
trusting it — the difference between the two runs was not the URL.

``page``, ``p``, ``offset`` and ``pagenum`` are silently ignored and return the
default page byte-for-byte. ``filter=0`` and ``limit=50`` are fingerprinted: on
a *fresh* session ``&limit=50`` drew a deterministic Cloudflare 403 while the
byte-identical URL without it returned 200 eight seconds later on that same
session, so it is the parameter, not reputation or rate.

**Search** embeds its result set as JSON in
``window.mosaic.providerData["mosaic-provider-jobcards"]``. Each card already
carries the salary band as numbers (``extractedSalary: {min, max, type}``), so a
search does not need to open 25 postings to report pay.

**A posting** is read as the JSON the results page opens it with
(``/viewjob?viewtype=embedded&jk=<key>&spa=1``), which answers a plain request:
title, company, location, pay band, job type, description, an expired flag and
a relative age, but **no posting date and no expiry**. An unknown key is a 404;
an expired posting answers 200 with the flag set. The posting page itself
(``/viewjob?jk=<key>``, HTTP 401 to a sign-in on 2026-12-24) is the fallback: its
JSON-LD when it has any (the one source of ``validThrough``), else the same data
in ``window._rootProps.preloadedVJData``. Never parse the visible markup.
"""

from __future__ import annotations

import asyncio
import html
import json
import logging
import math
import re
import urllib.parse
from datetime import timedelta

import wafer

from ..config import get_wafer_cache_dir
from ..content._html_text import strip_markup
from ..content._json_extract import extract_json_object
from ..ratelimit import indeed_limiter

logger = logging.getLogger(__name__)

SITE = "https://ca.indeed.com"
SEARCH_URL = f"{SITE}/jobs"
VIEWJOB_URL = f"{SITE}/viewjob"

PAGE_SIZE = 15
_MAX_RESPONSE = 16 * 1024 * 1024
_REQUEST_TIMEOUT = 90

_session: wafer.AsyncSession | None = None
_session_lock = asyncio.Lock()


class IndeedBlockedError(Exception):
    """Indeed refused the request or served a challenge."""


class IndeedUnavailableError(Exception):
    """Indeed failed to answer, as distinct from refusing."""


class IndeedNotFoundError(IndeedUnavailableError):
    """Indeed answered 404: measured for a posting key it does not have."""


# A challenge, not merely the presence of Cloudflare's script. `challenge-
# platform` appears on every ordinary Indeed page and is NOT evidence of a
# block — keying on it would report a working board as blocked.
_CHALLENGE_MARKERS = (
    "just a moment",
    "verify you are human",
    "additional verification required",
    "px-captcha",
    "/cdn-cgi/challenge-platform/h/b/orchestrate/managed/",
)


async def _get_session(browser_solver=None) -> wafer.AsyncSession:
    global _session
    if _session is None:
        async with _session_lock:
            if _session is None:
                _session = wafer.AsyncSession(
                    browser_solver=browser_solver,
                    timeout=timedelta(seconds=_REQUEST_TIMEOUT),
                    cache_dir=get_wafer_cache_dir(),
                    max_response_size=_MAX_RESPONSE,
                )
    return _session


async def close_session() -> None:
    global _session
    _session = None


async def _get(session, url: str) -> str:
    await indeed_limiter.wait()
    try:
        resp = await session.get(url)
    except wafer.ChallengeDetected as exc:
        raise IndeedBlockedError(str(exc)) from exc
    if resp.status_code >= 500:
        raise IndeedUnavailableError(f"Indeed returned {resp.status_code}")
    if resp.status_code == 404:
        # Its "Not found" page, for a key it does not have: not a refusal.
        raise IndeedNotFoundError("Indeed returned 404")
    if resp.status_code >= 400:
        raise IndeedBlockedError(f"Indeed returned {resp.status_code}")
    body = resp.text or ""
    lowered = body[:200_000].lower()
    if not lowered.lstrip().startswith("{") and any(
        marker in lowered for marker in _CHALLENGE_MARKERS
    ):
        raise IndeedBlockedError("Indeed served a bot challenge")
    return body


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------

_MOSAIC_MARKER = 'mosaic-provider-jobcards'
_MOSAIC_ASSIGNMENT = 'window.mosaic.providerData["mosaic-provider-jobcards"]'
_MAX_MOSAIC_CHARS = 4_000_000
_JOBKEY_RE = re.compile(r'data-jk="([a-z0-9]+)"')
_TOTAL_RE = re.compile(r'"totalJobCount"\s*:\s*(\d+)')
# A search that matched nothing (2026-12-10): no job-card provider at all, the
# "The search … did not match any jobs." block, and the page data counting 0.
_NO_RESULT_MARKER = 'class="jobsearch-NoResult-messageContainer'
_ZERO_TOTAL_RE = re.compile(r'"totalJobCount"\s*:\s*0\b')


def search_url(
    *, query: str = "", location: str = "", start: int | None = None, radius: int = 0
) -> str:
    params: dict[str, str] = {}
    if query:
        params["q"] = query
    if location:
        params["l"] = location
    if radius:
        params["radius"] = str(radius)
    if start is not None:
        params["start"] = str(start)
    return f"{SEARCH_URL}?{urllib.parse.urlencode(params)}"


def _pay_amount(value):
    """A finite positive pay figure, or None.

    Indeed uses -1 as a missing range endpoint. Treat only finite positive
    numbers as pay; otherwise a one-sided band rendered as "$35 - $-1".
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) and value > 0 else None


def dollars(amount) -> str:
    """``$80,000`` or ``$37.40``: cents kept when the figure has them.

    Rounded to whole dollars, Indeed's "$37.40–$38.64 an hour" read
    "$37 - $39", a ceiling the employer never set.
    """
    return f"${amount:,.0f}" if float(amount).is_integer() else f"${amount:,.2f}"


def _salary(card: dict) -> str:
    """Human-readable band from the numeric fields, not the display string.

    ``extractedSalary`` is numbers; ``salarySnippet.text`` is a pre-formatted
    string that is sometimes an estimate rather than the employer's own figure.
    Preferring the numbers keeps a reported band traceable to the posting.
    """
    extracted = card.get("extractedSalary") or {}
    low, high = _pay_amount(extracted.get("min")), _pay_amount(extracted.get("max"))
    unit = str(extracted.get("type") or "").lower()
    suffix = {"hourly": "hourly", "yearly": "annually", "monthly": "monthly"}.get(unit, unit)
    if low and high and low != high:
        return f"{dollars(low)} - {dollars(high)} {suffix}".strip()
    single = low or high
    if single:
        return f"{dollars(single)} {suffix}".strip()
    snippet = (card.get("salarySnippet") or {}).get("text") or ""
    return " ".join(html.unescape(snippet).split())


class IndeedUnrecognisedPageError(Exception):
    """A 200 whose structure is not a search page."""


def parse_search(body: str) -> tuple[list[dict], int]:
    """``(jobs, board_total)`` from one search page.

    Raises ``IndeedUnrecognisedPageError`` when the page carries no result
    container at all. A login shell, a soft 404 and a markup change all arrive
    as HTTP 200 and all previously parsed to ``jobs=[], total=0`` — reported to
    the caller as a confident "No matching postings" for a search that never
    ran. A genuinely empty result set carries no container either (it once
    did): it is recognised by Indeed's own "did not match any jobs" block and a
    count of 0, and anything else without the container is not the page we
    asked for.
    """
    if _MOSAIC_MARKER not in body:
        if _NO_RESULT_MARKER in body and _ZERO_TOTAL_RE.search(body):
            return [], 0
        raise IndeedUnrecognisedPageError(
            "Indeed returned a page with no job-card container"
        )
    results: list[dict] = []
    assignment = body.find(_MOSAIC_ASSIGNMENT)
    blob = None
    if assignment >= 0:
        equals = body.find("=", assignment + len(_MOSAIC_ASSIGNMENT))
        if equals >= 0:
            start = equals + 1
            while start < len(body) and body[start].isspace():
                start += 1
            if start < len(body) and body[start] == "{":
                blob = extract_json_object(body, start, _MAX_MOSAIC_CHARS)
    if blob is not None:
        results = (
            ((blob.get("metaData") or {}).get("mosaicProviderJobCardsModel") or {}).get(
                "results"
            )
            or []
        )
    elif assignment >= 0:
        logger.debug("Indeed mosaic blob did not parse")

    jobs: list[dict] = []
    seen: set[str] = set()
    for card in results:
        if not isinstance(card, dict):
            continue
        key = str(card.get("jobkey") or "")
        title = " ".join(html.unescape(str(card.get("title") or "")).split())
        # The key is remote JSON and becomes a URL that is rendered as a
        # markdown link. Unvalidated, a key like `x) [click](javascript:...)`
        # breaks out of the link, and a multi-megabyte one bypasses every field
        # cap. Indeed's keys are short hex; anything else is not one.
        if not key.isalnum() or len(key) > 32:
            continue
        if not title or key in seen:
            continue
        seen.add(key)
        jobs.append(
            {
                "job_key": key,
                "title": title,
                "employer": " ".join(html.unescape(str(card.get("company") or "")).split()),
                "location": " ".join(
                    html.unescape(str(card.get("formattedLocation") or "")).split()
                ),
                "salary": _salary(card),
                "posted": str(card.get("formattedRelativeTime") or "").strip(),
                "url": f"{VIEWJOB_URL}?jk={key}",
            }
        )

    total_match = _TOTAL_RE.search(body)
    total = int(total_match.group(1)) if total_match else 0
    if total > 0 and not jobs:
        raise IndeedUnrecognisedPageError(
            "Indeed reported matching postings but rendered no valid job cards"
        )
    return jobs, total


async def search_page(
    *, session, query: str = "", location: str = "", start: int | None = None, radius: int = 0
) -> str:
    return await _get(
        session, search_url(query=query, location=location, start=start, radius=radius)
    )


async def search_all(
    *, session, query: str = "", location: str = "", radius: int = 0, max_records: int
) -> tuple[list[dict], int, bool]:
    """The one page that reliably answers.

    Deliberately a single request: every offset now returns the login wall, so a
    second fetch would cost a request per search and return nothing. See the
    module docstring for what was measured.

    Returns ``(jobs, board_total, complete)``.
    """
    body = await search_page(session=session, query=query, location=location, radius=radius)
    jobs, total = parse_search(body)
    complete = len(jobs) >= total if total else True
    return jobs[:max_records], total, complete


# --------------------------------------------------------------------------
# Posting detail
# --------------------------------------------------------------------------

# Located by a linear scan, not a regex.
#
# A lazy `<script ...>(.*?)</script>` over remote HTML is quadratic: 20,000
# unterminated openers made each candidate rescan the body, costing 35s of
# synchronous CPU and stalling the event loop for every concurrent request.
# Bounding the window helped but not enough — 20,000 candidates times any useful
# window is still quadratic. str.find() walks the document once.
_LD_OPEN_RE = re.compile(r'<script[^>]+type="application/ld\+json"[^>]*>', re.I)
_LD_CLOSE = "</script>"
_MAX_LD_BLOCKS = 40
_MAX_LD_BLOCK_CHARS = 400_000


def _iter_ld_blocks(body: str):
    """Each JSON-LD payload, found in one pass."""
    pos = 0
    seen = 0
    while seen < _MAX_LD_BLOCKS:
        opener = _LD_OPEN_RE.search(body, pos)
        if not opener:
            return
        end = body.find(_LD_CLOSE, opener.end())
        if end == -1:
            return
        if end - opener.end() <= _MAX_LD_BLOCK_CHARS:
            seen += 1
            yield body[opener.end() : end]
        pos = end + len(_LD_CLOSE)


_WS_RE = re.compile(r"[\s\xa0]+")


def _plain(fragment: str) -> str:
    return _WS_RE.sub(" ", html.unescape(strip_markup(fragment or ""))).strip()


_ROOT_PROPS_RE = re.compile(r"window\._rootProps\s*=\s*(?=\{)")
_MAX_ROOT_PROPS_CHARS = 4_000_000
_PAY_UNITS = {"YEARLY": "YEAR", "HOURLY": "HOUR", "MONTHLY": "MONTH", "WEEKLY": "WEEK", "DAILY": "DAY"}


def _as_dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _short_text(value, limit: int = 500) -> str:
    if not isinstance(value, str) or len(value) > limit:
        return ""
    return _plain(value)


def _parse_page_data(body: str) -> dict | None:
    """The posting from ``window._rootProps.preloadedVJData``. None if absent."""
    match = _ROOT_PROPS_RE.search(body)
    if match is None:
        return None
    root = _as_dict(extract_json_object(body, match.end(), _MAX_ROOT_PROPS_CHARS))
    return _posting_fields(_as_dict(root.get("preloadedVJData")))


def parse_job_answer(body: str) -> dict | None:
    """The posting from the JSON answer. None when the answer is not a posting."""
    try:
        answer = _as_dict(json.loads(body))
    except (ValueError, RecursionError):
        return None
    if answer.get("status") != "success":
        return None
    return _posting_fields(_as_dict(answer.get("body")))


def _posting_fields(data: dict) -> dict | None:
    """The posting, flattened. None without a title.

    ``data`` is the ``body`` of the JSON answer, or a posting page's
    ``window._rootProps.preloadedVJData``. It has no posting date and no expiry,
    only a relative age and an expired flag, so neither date is reported from it.
    """
    info = _as_dict(_as_dict(data.get("jobInfoWrapperModel")).get("jobInfoModel"))
    header = _as_dict(info.get("jobInfoHeaderModel"))
    title = _short_text(header.get("jobTitle"))
    if not title:
        return None

    salary = _as_dict(data.get("salaryInfoModel"))
    low = _pay_amount(salary.get("salaryMin"))
    high = _pay_amount(salary.get("salaryMax"))
    unit = salary.get("salaryType")
    currency = salary.get("salaryCurrency")
    if low is None and high is None:
        low, high = _pay_amount(header.get("salaryMin")), _pay_amount(header.get("salaryMax"))
        unit, currency = header.get("salaryType"), header.get("salaryCurrency")
    unit = _short_text(unit, 32).upper()
    currency = _short_text(currency, 8).upper()

    employment = _as_dict(info.get("jobMetadataHeaderModel")).get("jobType")
    if not isinstance(employment, str):
        types = _as_dict(_as_dict(info.get("structuredDataJobSummaryModel")).get("jobTypeAndShiftSectionApp")).get("jobType")
        employment = ", ".join(t for t in types if isinstance(t, str)) if isinstance(types, list) else ""
    age = _as_dict(data.get("hiringInsightsModel")).get("age") or _as_dict(data.get("jobMetadataFooterModel")).get("age")
    details = _as_dict(_as_dict(info.get("jobDescriptionSectionModel")).get("jobDetailsSection"))
    expired = (
        details.get("isJobExpired") is True
        or info.get("showExpiredHeader") is True
        or bool(_as_dict(info.get("expiredJobMetadataModel")))
    )
    description = info.get("sanitizedJobDescription")
    return {
        "title": title,
        "employer": _short_text(header.get("companyName")),
        "location": _short_text(header.get("formattedLocation")),
        "salary_min": low,
        "salary_max": high,
        "salary_unit": _PAY_UNITS.get(unit, unit),
        "currency": currency if re.fullmatch(r"[A-Z]{3}", currency or "") else "",
        "employment_type": _short_text(employment),
        "posted": _short_text(age, 64),
        "valid_through": "",
        "expired": expired,
        # Whole: the page is size-capped, and render cuts it and says so.
        "description": _plain(description if isinstance(description, str) else ""),
    }


def parse_job(body: str) -> dict | None:
    """The posting, flattened. None when the page is not a posting.

    JobPosting JSON-LD when the page carries it (with ``datePosted`` and
    ``validThrough``), otherwise the page's own data (``_parse_page_data``).
    """
    for block in _iter_ld_blocks(body):
        try:
            data = json.loads(block)
        except (ValueError, TypeError):
            continue
        candidates = data if isinstance(data, list) else [data]
        for entry in candidates:
            if not isinstance(entry, dict) or entry.get("@type") != "JobPosting":
                continue
            location = entry.get("jobLocation")
            if isinstance(location, list):
                location = location[0] if location else {}
            address = (location or {}).get("address") or {}
            salary = entry.get("baseSalary") or {}
            value = salary.get("value") or {}
            employment = entry.get("employmentType")
            if isinstance(employment, list):
                employment = ", ".join(str(item) for item in employment)
            return {
                "title": _plain(str(entry.get("title") or "")),
                "employer": _plain(str((entry.get("hiringOrganization") or {}).get("name") or "")),
                "location": " ".join(
                    part
                    for part in (
                        address.get("addressLocality"),
                        address.get("addressRegion"),
                    )
                    if part
                ),
                "salary_min": value.get("minValue"),
                "salary_max": value.get("maxValue"),
                "salary_unit": value.get("unitText"),
                "currency": salary.get("currency"),
                "employment_type": _plain(str(employment or "")),
                "posted": str(entry.get("datePosted") or "")[:10],
                # No other board indexed here publishes an expiry. It is the
                # direct answer to indexes that list filled requisitions as open.
                "valid_through": str(entry.get("validThrough") or "")[:10],
                "description": _plain(str(entry.get("description") or "")),
            }
    return _parse_page_data(body)


async def fetch_job(job_key: str, *, session, failures: list[str] | None = None) -> dict | None:
    """One posting. None when Indeed has no posting under this key (404).

    The JSON address is asked first and the posting page only when that fails.
    What each one answered is added to ``failures``, which the caller can pass
    to keep it through a timeout, and is in the exception raised when both fail.
    """
    url = f"{VIEWJOB_URL}?jk={job_key}"
    failures = [] if failures is None else failures
    refused = False
    for source, address, parse in (
        ("JSON address", f"{VIEWJOB_URL}?viewtype=embedded&jk={job_key}&spa=1", parse_job_answer),
        ("posting page", url, parse_job),
    ):
        try:
            job = parse(await _get(session, address))
        except IndeedNotFoundError:
            return None
        except (IndeedBlockedError, IndeedUnavailableError, wafer.WaferError) as exc:
            refused = refused or isinstance(exc, (IndeedBlockedError, wafer.RateLimited))
            failures.append(f"its {source}: {exc}")
        else:
            if job is not None:
                job["job_key"] = job_key
                job["url"] = url
                return job
            failures.append(f"its {source}: answered without a posting")
        logger.warning("Indeed posting %s, %s", job_key, failures[-1])
    error = IndeedBlockedError if refused else IndeedUnavailableError
    raise error("; ".join(failures))
