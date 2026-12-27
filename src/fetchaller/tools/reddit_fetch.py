"""Structured ``fetch`` support for normal Reddit URLs."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from math import isfinite
from urllib.parse import (
    parse_qs,
    quote,
    unquote,
    urlencode,
    urlparse,
    urlunparse,
)

import wafer

from ..config import Config
from ..content._bounded import bounded
from ..content.reddit import (
    COMMENT_STREAM_REFUSED,
    RedditRoute,
    normalize_moderator_roster_children,
    parse_reddit_related_html,
    parse_reddit_wiki_page_html,
    parse_reddit_wiki_page_tree,
    parse_reddit_wiki_pages_html,
    parse_reddit_wiki_revisions,
    post_link_key,
    render_reddit_route,
    route_reddit_url,
    valid_wiki_revision_cursor,
)
from ..content.reddit_graphql import (
    RedditGraphQLRequest,
    account_cake_day,
    account_cake_day_request,
    comments_by_ids_things,
    feed_cursor_fullname,
    graphql_request,
    post_comments_listing,
    posts_by_ids_request,
    posts_by_ids_things,
    search_posts_listing,
    search_posts_request,
    search_scope,
    user_profile_about,
    user_profile_request,
    valid_comment_cursor,
    valid_search_cursor,
)
from ..queue.reddit_queue import RedditReadHeldError, RedditRequestQueue, parse_retry_after
from ..ratelimit import reddit_limiter
from .browse_reddit import (
    _feed_notice,
    _get_session,
    fetch_reddit_graphql,
    fetch_reddit_json,
    fetch_subreddit_feed,
)

_MODERATOR_AUTH_REQUIRED = (
    "Reddit requires a logged-in account for exact moderator rosters, and "
    "fetchaller reads Reddit anonymously only. No moderator names were guessed "
    "or reconstructed."
)


def valid_moderator_roster(value: object) -> bool:
    """Require the UserList shape before handing it to the renderer."""
    if (
        not isinstance(value, dict)
        or value.get("error")
        or value.get("kind") != "UserList"
    ):
        return False
    return normalize_moderator_roster_children(value, allow_wrapped=False) is not None
_MODERATOR_CURSOR = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_MAX_MODERATOR_PAGES = 20
_REDUX_ASSIGNMENT = "window.___r = "
_SCRIPT_OPEN = re.compile(r"<script(?:\s[^<>]{0,4096})?>\Z", re.IGNORECASE)
_SCRIPT_CLOSE = re.compile(r"</script\s*>\Z", re.IGNORECASE)
_DIRECTORY_USERNAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_THING_FULLNAME = re.compile(r"t[13]_[A-Za-z0-9]{2,16}\Z")
_PAGINATION_FULLNAME = re.compile(r"t[1-6]_[A-Za-z0-9]{2,16}\Z")
_COMMENT_FULLNAME = re.compile(r"t1_[A-Za-z0-9]{2,16}\Z")
_POST_FULLNAME = re.compile(r"t3_[A-Za-z0-9]{2,16}\Z")
_GLOBAL_COMMENTS_MIN_TRANSFER = 25
_SHREDDIT_GRAPHQL_URL = "https://www.reddit.com/svc/shreddit/graphql"
_WIKI_PAGE_TREE_OPERATION = "WikiPageRevisionsV2"
_CSRF_TOKEN_RE = re.compile(r"[A-Fa-f0-9]{20,80}\Z")
_MAX_WIKI_PAGE_TREE_BYTES = 4 * 1024 * 1024


def _nonempty_string(value: object, *, maximum: int = 4096) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= maximum


def _finite_number(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _valid_thing_identity(data: dict, prefix: str) -> bool:
    thing_id = data.get("id")
    fullname = data.get("name")
    valid_id = (
        isinstance(thing_id, str)
        and re.fullmatch(r"[A-Za-z0-9]{2,16}", thing_id) is not None
    )
    valid_fullname = (
        isinstance(fullname, str)
        and re.fullmatch(rf"{prefix}_[A-Za-z0-9]{{2,16}}", fullname) is not None
    )
    if thing_id is not None and not valid_id:
        return False
    if fullname is not None and not valid_fullname:
        return False
    if valid_id and valid_fullname and fullname != f"{prefix}_{thing_id}":
        return False
    return valid_id or valid_fullname


def _valid_optional_fields(
    data: dict,
    *,
    strings: tuple[str, ...] = (),
    numbers: tuple[str, ...] = (),
    mappings: tuple[str, ...] = (),
    lists: tuple[str, ...] = (),
) -> bool:
    return (
        all(
            field not in data
            or data[field] is None
            or isinstance(data[field], str)
            for field in strings
        )
        and all(
            field not in data
            or data[field] is None
            or _finite_number(data[field])
            for field in numbers
        )
        # Reddit marks an absent structured field with ``false`` as readily as
        # with ``null`` -- ``poll_data`` on a moderator-removed post is the case
        # that bit us. Only ``false`` is tolerated; any other non-mapping value
        # is still malformed.
        and all(
            field not in data
            or data[field] is None
            # ``false`` means "absent" for every one of these, not just
            # poll_data (where it was first observed): the same Reddit
            # serializer produces gallery_data/gildings/media_embed. Narrowing
            # this to poll_data was tried and reverted -- rejecting the field
            # fails the WHOLE listing, so the user gets nothing instead of a
            # post without its gallery. Only ``False`` is tolerated; any other
            # non-mapping is still malformed.
            or data[field] is False
            or isinstance(data[field], dict)
            for field in mappings
        )
        and all(
            field not in data
            or data[field] is None
            or isinstance(data[field], list)
            for field in lists
        )
    )


def _valid_media_metadata(metadata: object) -> bool:
    if metadata is None:
        return True
    if not isinstance(metadata, dict):
        return False
    for media in metadata.values():
        if not isinstance(media, dict):
            return False
        source = media.get("s")
        if source is not None and not isinstance(source, dict):
            return False
        for container in (media, source or {}):
            if any(
                key in container
                and container[key] is not None
                and not isinstance(container[key], str)
                for key in (
                    "u",
                    "gif",
                    "mp4",
                    "hlsUrl",
                    "dashUrl",
                    "hls_url",
                    "dash_url",
                )
            ):
                return False
    return True


def _valid_media_container(container: object) -> bool:
    if container is None:
        return True
    if not isinstance(container, dict):
        return False
    for name in ("reddit_video", "oembed"):
        nested = container.get(name)
        if nested is not None and not isinstance(nested, dict):
            return False
    video = container.get("reddit_video") or {}
    oembed = container.get("oembed") or {}
    return all(
        field not in video
        or video[field] is None
        or isinstance(video[field], str)
        for field in ("fallback_url", "hls_url", "dash_url")
    ) and all(
        field not in oembed
        or oembed[field] is None
        or isinstance(oembed[field], str)
        for field in ("provider_name", "title")
    )


def _valid_poll_data(poll: object) -> bool:
    # Reddit sends ``"poll_data": false`` -- not null -- on moderator-removed
    # posts, the same false-means-absent idiom it uses for ``edited``. Treating
    # that as malformed failed the post, and because every child must validate,
    # two removed posts discarded a user's entire 100-item activity listing.
    if poll is None or poll is False:
        return True
    if not isinstance(poll, dict):
        return False
    options = poll.get("options")
    if options is not None and (
        not isinstance(options, list)
        or any(
            not isinstance(option, dict)
            or (
                option.get("text") is not None
                and not isinstance(option.get("text"), str)
            )
            or (
                option.get("vote_count") is not None
                and not _finite_number(option.get("vote_count"))
            )
            for option in options
        )
    ):
        return False
    return all(
        field not in poll
        or poll[field] is None
        or _finite_number(poll[field])
        for field in ("total_vote_count", "voting_end_timestamp")
    )


def _is_post_data(
    data: dict,
    *,
    require_identity: bool = True,
    validate_crossposts: bool = True,
) -> bool:
    if not (
        (not require_identity or _valid_thing_identity(data, "t3"))
        and (
            not require_identity
            or _nonempty_string(data.get("title"), maximum=1000)
        )
        and _valid_optional_fields(
            data,
            strings=(
                "title",
                "author",
                "permalink",
                "selftext",
                "subreddit",
                "subreddit_name_prefixed",
                "url",
                "url_overridden_by_dest",
                "link_flair_text",
                "author_flair_text",
            ),
            numbers=(
                "score",
                "upvote_ratio",
                "num_comments",
                "created_utc",
                "total_awards_received",
            ),
            mappings=(
                "gallery_data",
                "media_metadata",
                "secure_media",
                "media",
                "poll_data",
                "gildings",
            ),
            lists=(
                "crosspost_parent_list",
                "all_awardings",
                "link_flair_richtext",
                "author_flair_richtext",
            ),
        )
    ):
        return False
    edited = data.get("edited")
    if edited is not None and edited is not False and not _finite_number(edited):
        return False
    gallery = data.get("gallery_data")
    if isinstance(gallery, dict):
        items = gallery.get("items")
        if items is not None and (
            not isinstance(items, list)
            or any(
                not isinstance(item, dict)
                or (
                    item.get("media_id") is not None
                    and not isinstance(item.get("media_id"), str)
                )
                or (
                    item.get("caption") is not None
                    and not isinstance(item.get("caption"), str)
                )
                or (
                    item.get("outbound_url") is not None
                    and not isinstance(item.get("outbound_url"), str)
                )
                for item in items
            )
        ):
            return False
    metadata = data.get("media_metadata")
    if not _valid_media_metadata(metadata):
        return False
    for container_name in ("secure_media", "media"):
        if not _valid_media_container(data.get(container_name)):
            return False
    if not _valid_poll_data(data.get("poll_data")):
        return False
    crossposts = data.get("crosspost_parent_list")
    if not isinstance(crossposts, list):
        return True
    if not all(isinstance(parent, dict) for parent in crossposts):
        return False
    return not validate_crossposts or all(
        _is_post_data(
            parent,
            require_identity=False,
            validate_crossposts=False,
        )
        for parent in crossposts
    )


def _is_idless_deleted_comment(data: dict) -> bool:
    """A GraphQL ``DeletedComment`` with no replies: Reddit selects no id for
    it, and nothing about it is claimed beyond that it was deleted."""

    return (
        data.get("_fetchaller_reddit_provenance") == "graphql"
        and "id" not in data
        and "name" not in data
        and "permalink" not in data
        and data.get("author") == "[deleted]"
        and data.get("body") in {"[deleted]", "[removed]"}
    )


def _is_comment_data(data: dict) -> bool:
    return (
        (_valid_thing_identity(data, "t1") or _is_idless_deleted_comment(data))
        and isinstance(data.get("body"), str)
        and _valid_optional_fields(
            data,
            strings=(
                "author",
                "body_html",
                "permalink",
                "subreddit",
                "subreddit_name_prefixed",
                "link_title",
                "author_flair_text",
            ),
            numbers=(
                "score",
                "created_utc",
                "total_awards_received",
            ),
            mappings=("media_metadata", "gildings"),
            lists=("all_awardings", "author_flair_richtext"),
        )
        and (
            data.get("edited") is None
            or data.get("edited") is False
            or _finite_number(data.get("edited"))
        )
        and _valid_media_metadata(data.get("media_metadata"))
    )


def _is_more_data(data: dict) -> bool:
    children = data.get("children")
    count = data.get("count")
    return (
        isinstance(children, list)
        and all(
            isinstance(child, str)
            and re.fullmatch(r"[A-Za-z0-9]{2,16}", child) is not None
            for child in children
        )
        and (count is None or (_finite_number(count) and float(count) >= 0))
    )


def _is_user_data(data: dict) -> bool:
    prefixed = data.get("display_name_prefixed")
    profile_path = data.get("url")
    return (
        _nonempty_string(data.get("name"), maximum=64)
        or (
            isinstance(prefixed, str)
            and re.fullmatch(r"u/[A-Za-z0-9_-]{1,64}", prefixed, re.IGNORECASE)
            is not None
        )
        or (
            isinstance(profile_path, str)
            and re.fullmatch(
                r"/(?:user|u)/[A-Za-z0-9_-]{1,64}/?",
                profile_path,
                re.IGNORECASE,
            )
            is not None
        )
    )


def _directory_username(data: dict, kind: object) -> str | None:
    """Extract a canonical public username without trusting the t5 fullname."""

    account_name = data.get("name")
    if (
        kind == "t2"
        and isinstance(account_name, str)
        and _DIRECTORY_USERNAME.fullmatch(account_name)
    ):
        return account_name
    prefixed = data.get("display_name_prefixed")
    if isinstance(prefixed, str) and prefixed.casefold().startswith("u/"):
        candidate = prefixed[2:]
        if _DIRECTORY_USERNAME.fullmatch(candidate):
            return candidate
    profile_path = data.get("url")
    if isinstance(profile_path, str):
        match = re.fullmatch(
            r"/(?:user|u)/([A-Za-z0-9_-]{1,64})/?",
            profile_path,
            re.IGNORECASE,
        )
        if match is not None:
            return match.group(1)
    return None


def _valid_directory_user_about(payload: object, username: str) -> bool:
    """Require the exact account fields absent from Reddit's t5 directory card."""

    if not (
        isinstance(payload, dict)
        and payload.get("kind") == "t2"
        and isinstance(payload.get("data"), dict)
    ):
        return False
    data = payload["data"]
    created = data.get("created_utc") or data.get("created")
    return (
        isinstance(data.get("name"), str)
        and data["name"].casefold() == username.casefold()
        and _finite_number(data.get("link_karma"))
        and _finite_number(data.get("comment_karma"))
        and (
            (_finite_number(created) and float(created) > 0)
            # An account without a profile is dated only by its cake day.
            or (
                isinstance(data.get("cake_day"), str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2}", data["cake_day"])
                is not None
            )
        )
    )


async def _hydrate_user_directory(
    payload: object,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """Hydrate every bounded directory card with its exact public account."""

    if not isinstance(payload, dict):
        return {"error": "Reddit user directory returned an invalid response."}
    listing_data = payload.get("data")
    children = (
        listing_data.get("children")
        if isinstance(listing_data, dict)
        else None
    )
    if not isinstance(children, list):
        return {"error": "Reddit user directory returned an invalid response."}

    enriched_children: list[dict] = []
    for child in children:
        card = child.get("data") if isinstance(child, dict) else None
        username = (
            _directory_username(card, child.get("kind"))
            if isinstance(card, dict)
            else None
        )
        if username is None:
            return {
                "error": (
                    "Reddit user directory profile hydration lacked an exact "
                    "username."
                )
            }
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {
                "error": "Reddit user directory profile hydration timed out."
            }
        result = await _fetch_user_about(
            username,
            session=session,
            queue=queue,
            deadline=deadline,
        )
        if "error" in result:
            detail = _bounded_related_detail(result["error"])
            return {
                "error": (
                    "Reddit user directory profile hydration failed "
                    f"({detail})"
                )
            }
        about = result.get("data")
        if not _valid_directory_user_about(about, username):
            return {
                "error": (
                    "Reddit user directory profile hydration returned a "
                    "substituted or incomplete account."
                )
            }
        about_data = about["data"]
        enriched_card = dict(card)
        for field in (
            "link_karma",
            "comment_karma",
            "created_utc",
            "created",
            "cake_day",
        ):
            if field in about_data:
                enriched_card[field] = about_data[field]
        enriched_child = dict(child)
        enriched_child["data"] = enriched_card
        enriched_children.append(enriched_child)

    enriched = dict(payload)
    enriched_data = dict(listing_data)
    enriched_data["children"] = enriched_children
    enriched["data"] = enriched_data
    return {"data": enriched}


def _is_community_data(data: dict) -> bool:
    prefixed = data.get("display_name_prefixed")
    return _nonempty_string(data.get("display_name"), maximum=100) or (
        isinstance(prefixed, str)
        and re.fullmatch(r"r/[A-Za-z0-9_+/-]{1,100}", prefixed, re.IGNORECASE)
        is not None
    )


def _is_wiki_revision_data(data: dict) -> bool:
    author = data.get("author")
    return (
        _nonempty_string(
            data.get("id") or data.get("revision_id"),
            maximum=128,
        )
        and _nonempty_string(data.get("page"), maximum=1024)
        and (
            data.get("timestamp") is None
            or _finite_number(data.get("timestamp"))
        )
        and (
            author is None
            or (
                isinstance(author, dict)
                and _is_user_data(
                    author["data"]
                    if isinstance(author.get("data"), dict)
                    else author
                )
            )
        )
    )


def _is_live_update_data(data: dict) -> bool:
    return (
        _nonempty_string(data.get("id"), maximum=128)
        and isinstance(data.get("body"), str)
    )


def _is_listing_child(child: object, allowed_kinds: frozenset[str]) -> bool:
    if not isinstance(child, dict) or not isinstance(child.get("data"), dict):
        return False
    kind = child.get("kind")
    if kind not in allowed_kinds:
        return False
    data = child["data"]
    validators = {
        "t1": _is_comment_data,
        "t2": _is_user_data,
        "t3": _is_post_data,
        "t5": lambda value: _is_community_data(value) or _is_user_data(value),
        "more": _is_more_data,
        "WikiRevision": _is_wiki_revision_data,
        "LiveUpdate": _is_live_update_data,
    }
    validator = validators.get(str(kind))
    return validator is not None and validator(data)


def _is_listing_payload(
    payload: object,
    *,
    allowed_kinds: frozenset[str],
    require_nonempty: bool = False,
) -> bool:
    if not isinstance(payload, dict):
        return False
    data = payload.get("data")
    if not isinstance(data, dict):
        return False
    children = data.get("children")
    return (
        isinstance(children, list)
        and (not require_nonempty or bool(children))
        and all(
            _is_listing_child(child, allowed_kinds)
            for child in children
        )
    )


def _is_comment_listing_payload(payload: object) -> bool:
    """Validate nested t1/more trees iteratively to avoid recursion hazards."""

    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return False
    children = payload["data"].get("children")
    if not isinstance(children, list):
        return False
    pending = list(children)
    visited = 0
    while pending:
        child = pending.pop()
        visited += 1
        if visited > 100_000 or not _is_listing_child(
            child,
            frozenset({"t1", "more"}),
        ):
            return False
        if child["kind"] != "t1":
            continue
        replies = child["data"].get("replies")
        if replies in (None, ""):
            continue
        if not isinstance(replies, dict) or not isinstance(
            replies.get("data"),
            dict,
        ):
            return False
        nested = replies["data"].get("children")
        if not isinstance(nested, list):
            return False
        pending.extend(nested)
    return True


def _is_wiki_revision_listing_payload(payload: object) -> bool:
    """Accept Reddit's real flat WikiRevision children and wrapped fixtures."""

    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return False
    children = payload["data"].get("children")
    if not isinstance(children, list):
        return False
    return all(
        (
            _is_listing_child(child, frozenset({"WikiRevision"}))
            if isinstance(child, dict) and "kind" in child
            else isinstance(child, dict) and _is_wiki_revision_data(child)
        )
        for child in children
    )


def _is_data_object(payload: object) -> bool:
    return isinstance(payload, dict) and isinstance(payload.get("data"), dict)


def _has_data_field(payload: object, field: str, expected_type: type) -> bool:
    return _is_data_object(payload) and isinstance(
        payload["data"].get(field),
        expected_type,
    )


def _has_nonempty_data_string(
    payload: object,
    field: str,
    *,
    maximum: int = 4096,
) -> bool:
    return _is_data_object(payload) and _nonempty_string(
        payload["data"].get(field),
        maximum=maximum,
    )


def _is_trophy_payload(payload: object) -> bool:
    if not _is_data_object(payload):
        return False
    trophies = payload["data"].get("trophies")
    return isinstance(trophies, list) and all(
        isinstance(trophy, dict)
        and isinstance(trophy.get("data"), dict)
        and _nonempty_string(trophy["data"].get("name"), maximum=256)
        for trophy in trophies
    )


def _is_multi_payload(payload: object) -> bool:
    if not _is_data_object(payload):
        return False
    data = payload["data"]
    subreddits = data.get("subreddits")
    identity = data.get("display_name") or data.get("name") or data.get("path")
    return (
        _nonempty_string(identity, maximum=512)
        and isinstance(subreddits, list)
        and all(
            isinstance(subreddit, dict)
            and _nonempty_string(
                subreddit.get("name") or subreddit.get("display_name"),
                maximum=100,
            )
            for subreddit in subreddits
        )
    )


def _is_rules_payload(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and isinstance(payload.get("rules"), list)
        and all(
            isinstance(rule, dict)
            and _nonempty_string(rule.get("short_name"), maximum=256)
            and (
                rule.get("description") is None
                or isinstance(rule.get("description"), str)
            )
            and (
                rule.get("description_html") is None
                or isinstance(rule.get("description_html"), str)
            )
            for rule in payload["rules"]
        )
        and isinstance(payload.get("site_rules"), list)
        and all(
            _nonempty_string(rule, maximum=1024)
            for rule in payload["site_rules"]
        )
    )


def _is_wiki_pages_payload(payload: object) -> bool:
    return (
        isinstance(payload, dict)
        and payload.get("kind") == "wikipagelisting"
        and isinstance(payload.get("data"), list)
        and all(
            _nonempty_string(page, maximum=1024)
            and all(part not in {"", ".", ".."} for part in page.split("/"))
            and "\\" not in page
            and all(
                ord(character) > 0x20 and ord(character) != 0x7F
                for character in page
            )
            for page in payload["data"]
        )
    )


def _is_live_contributors_payload(payload: object) -> bool:
    if not _is_data_object(payload):
        return False
    children = payload["data"].get("children")
    if not isinstance(children, list):
        return False
    return all(
        isinstance(child, dict)
        and _is_user_data(
            child["data"]
            if isinstance(child.get("data"), dict)
            else child
        )
        for child in children
    )


def _is_moderated_list_payload(payload: object) -> bool:
    """Validate Reddit's real ``ModeratedList`` profile subresource."""

    return (
        isinstance(payload, dict)
        and payload.get("kind") == "ModeratedList"
        and isinstance(payload.get("data"), list)
        and all(
            isinstance(community, dict)
            and _is_community_data(community)
            for community in payload["data"]
        )
    )


def _valid_morechildren_things(value: object) -> bool:
    """Validate every nested Thing while tolerating Reddit's command arrays."""

    pending = [value]
    visited = 0
    while pending:
        current = pending.pop()
        visited += 1
        if visited > 100_000:
            return False
        if isinstance(current, list):
            pending.extend(current)
            continue
        if not isinstance(current, dict):
            continue
        if "kind" in current and not _is_listing_child(
            current,
            frozenset({"t1", "more"}),
        ):
            return False
        pending.extend(current.values())
    return True


def _is_morechildren_payload(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    if payload.get("success") is False:
        return False
    jquery = payload.get("jquery")
    if isinstance(jquery, list):
        return (
            payload.get("success") is True
            and all(isinstance(command, list) for command in jquery)
            and _valid_morechildren_things(jquery)
        )
    json_wrapper = payload.get("json")
    if isinstance(json_wrapper, dict):
        data = json_wrapper.get("data")
        things = data.get("things") if isinstance(data, dict) else None
        return isinstance(things, list) and all(
            _is_listing_child(thing, frozenset({"t1", "more"}))
            for thing in things
        )
    return False


def _is_collection_payload(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    link_ids = payload.get("link_ids")
    title = payload.get("title")
    description = payload.get("description")
    return (
        isinstance(link_ids, list)
        and 1 <= len(link_ids) <= 1000
        and all(
            isinstance(link_id, str)
            and re.fullmatch(r"t3_[A-Za-z0-9]{2,16}", link_id) is not None
            for link_id in link_ids
        )
        and len(set(link_ids)) == len(link_ids)
        and isinstance(title, str)
        and bool(title.strip())
        and len(title) <= 1000
        and (
            description is None
            or (
                isinstance(description, str)
                and len(description) <= 100_000
            )
        )
    )


def _payload_schema_error(
    route: RedditRoute,
    index: int,
    payload: object,
) -> str | None:
    """Name malformed 2xx JSON instead of rendering it as an empty success."""

    kind = route.kind
    label = kind.replace("_", " ")
    valid = True
    listing_kinds = {
        "listing": frozenset({"t1", "t3"}),
        "domain_listing": frozenset({"t3"}),
        "comment_listing": frozenset({"t1", "t3"}),
        "search": frozenset({"t2", "t3", "t5"}),
        "user_listing": frozenset({"t1", "t3"}),
        "subreddit_directory": frozenset({"t5"}),
        "user_directory": frozenset({"t2", "t5"}),
        "wiki_discussions": frozenset({"t3"}),
        "live_update": frozenset({"LiveUpdate"}),
    }
    if kind in listing_kinds:
        valid = _is_listing_payload(
            payload,
            allowed_kinds=listing_kinds[kind],
            require_nonempty=kind == "live_update",
        )
    elif kind == "thread":
        valid = (
            isinstance(payload, list)
            and len(payload) >= 2
            and _is_listing_payload(
                payload[0],
                allowed_kinds=frozenset({"t3"}),
                require_nonempty=True,
            )
            and _is_comment_listing_payload(payload[1])
        )
    elif kind == "wiki_revisions":
        valid = _is_wiki_revision_listing_payload(payload)
    elif kind == "user_profile":
        validators = (
            lambda value: _has_nonempty_data_string(
                value,
                "name",
                maximum=64,
            ),
            lambda value: _is_listing_payload(
                value,
                allowed_kinds=frozenset({"t1", "t3"}),
            ),
            _is_trophy_payload,
            lambda value: isinstance(value, list)
            and all(_is_multi_payload(item) for item in value),
            # Reddit answers `{}` for an account that moderates nothing --
            # confirmed on both bh-alienux and AutoModerator, while a real
            # moderator gets a ModeratedList. That is an empty result, not a
            # malformed one.
            lambda value: value == {}
            or _is_listing_payload(value, allowed_kinds=frozenset({"t5"}))
            or _is_moderated_list_payload(value),
        )
        valid = index < len(validators) and validators[index](payload)
        label = (
            "user profile details",
            "user profile activity",
            "user trophies",
            "public multireddits",
            "moderated communities",
        )[index]
    elif kind == "user_about":
        valid = _has_nonempty_data_string(payload, "name", maximum=64)
    elif kind == "subreddit_about":
        valid = _has_nonempty_data_string(
            payload,
            "display_name",
            maximum=100,
        )
    elif kind == "wiki":
        valid = _has_data_field(payload, "content_md", str)
    elif kind == "live_about":
        valid = _has_nonempty_data_string(payload, "title", maximum=1000)
    elif kind == "rules":
        valid = _is_rules_payload(payload)
    elif kind == "wiki_diff":
        valid = _has_data_field(payload, "content_md", str)
        label = f"wiki revision {index + 1}"
    elif kind == "wiki_pages":
        valid = _is_wiki_pages_payload(payload)
    elif kind == "trophies":
        valid = _is_trophy_payload(payload)
    elif kind == "multi_about":
        valid = _is_multi_payload(payload)
    elif kind == "multi_profile":
        valid = (
            _is_multi_payload(payload)
            if index == 0
            else _is_listing_payload(
                payload,
                allowed_kinds=frozenset({"t1", "t3"}),
            )
        )
        label = "multireddit details" if index == 0 else "multireddit feed"
    elif kind == "moderators":
        # Exact field validation and pagination are handled separately.
        return None
    elif kind == "related":
        valid = _is_listing_payload(
            payload,
            allowed_kinds=frozenset({"t3"}),
            require_nonempty=True,
        )
        label = "related-post source"
    elif kind == "live":
        valid = (
            _has_nonempty_data_string(payload, "title", maximum=1000)
            if index == 0
            else _is_listing_payload(
                payload,
                allowed_kinds=frozenset({"LiveUpdate"}),
            )
        )
        label = "live thread details" if index == 0 else "live updates"
    elif kind == "live_contributors":
        valid = _is_live_contributors_payload(payload)
    elif kind == "morechildren":
        valid = _is_morechildren_payload(payload)
    elif kind == "collection":
        valid = _is_collection_payload(payload)
    return None if valid else f"Reddit returned an invalid {label} response."


def _global_comments_transfer(
    route: RedditRoute,
    request_url: str,
) -> tuple[str, int] | None:
    """Overfetch the live global comment feed without changing page semantics."""

    if (
        route.kind != "comment_listing"
        or route.label != "comments"
        or urlparse(route.canonical_url).path.rstrip("/") != "/comments"
    ):
        return None
    parsed = urlparse(request_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    values = query.get("limit")
    if (
        not values
        or not values[0].isdigit()
        or not 1 <= int(values[0]) <= 500
    ):
        return None
    requested_limit = int(values[0])
    query["limit"] = [str(max(requested_limit, _GLOBAL_COMMENTS_MIN_TRANSFER))]
    # The current /r/all/comments JSON backend accepts the canonical t1
    # fullname in rendered Reddit URLs but only paginates when its API request
    # receives the bare base36 id. Keep the public cursor canonical and adapt
    # only the fixed-origin backend request.
    for cursor_name in ("after", "before"):
        cursor_values = query.get(cursor_name)
        if (
            cursor_values
            and _COMMENT_FULLNAME.fullmatch(cursor_values[0]) is not None
        ):
            query[cursor_name] = [cursor_values[0].removeprefix("t1_")]
    transfer_url = urlunparse(
        parsed._replace(query=urlencode(query, doseq=True)),
    )
    return transfer_url, requested_limit


def _slice_global_comments_page(
    payload: object,
    requested_limit: int,
) -> dict | None:
    """Retain the caller's page size and cursor to the last visible comment."""

    if not isinstance(payload, dict) or not isinstance(payload.get("data"), dict):
        return None
    children = payload["data"].get("children")
    if not isinstance(children, list):
        return None
    retained = children[:requested_limit]
    if retained:
        last = retained[-1]
        last_data = last.get("data") if isinstance(last, dict) else None
        fullname = last_data.get("name") if isinstance(last_data, dict) else None
        if (
            not isinstance(last, dict)
            or last.get("kind") != "t1"
            or not isinstance(fullname, str)
            or _COMMENT_FULLNAME.fullmatch(fullname) is None
        ):
            return None
    else:
        fullname = None
    sliced = dict(payload)
    sliced_data = dict(payload["data"])
    sliced_data["children"] = retained
    sliced_data["dist"] = len(retained)
    # Reddit's small-limit global comment feed can return an empty page. The
    # transfer therefore asks for at least 25, but pagination must start after
    # the last comment actually shown or the hidden comments would be skipped.
    sliced_data["after"] = fullname
    sliced["data"] = sliced_data
    return sliced


def _restore_reverse_listing_after(
    payload: object,
    request_url: str,
) -> object:
    """Restore forward navigation after Reddit serves a ``before`` page.

    Some anonymous listing endpoints return the correct earlier items and a
    correct ``before`` cursor, but omit ``data.after``.  A valid ``before``
    request proves that later content exists.  The last exact fullname on the
    returned page is therefore the canonical forward cursor back to it.
    Thread/duplicates JSON wraps the paginated listing in an array, so the
    final eligible listing in that exact response receives the same repair.
    """

    query = parse_qs(
        urlparse(request_url).query,
        keep_blank_values=True,
    )
    before_values = query.get("before") or []
    if (
        len(before_values) != 1
        or _PAGINATION_FULLNAME.fullmatch(before_values[0]) is None
        or query.get("after")
    ):
        return payload
    if isinstance(payload, list):
        for index in range(len(payload) - 1, -1, -1):
            candidate = payload[index]
            if not (
                isinstance(candidate, dict)
                and candidate.get("kind") == "Listing"
                and isinstance(candidate.get("data"), dict)
            ):
                continue
            restored_child = _restore_reverse_listing_after(
                candidate,
                request_url,
            )
            if restored_child is candidate:
                return payload
            restored_payload = list(payload)
            restored_payload[index] = restored_child
            return restored_payload
        return payload
    if (
        not isinstance(payload, dict)
        or payload.get("kind") != "Listing"
        or not isinstance(payload.get("data"), dict)
        or payload["data"].get("after") is not None
    ):
        return payload
    children = payload["data"].get("children")
    if not isinstance(children, list) or not children:
        return payload
    last = children[-1]
    last_data = last.get("data") if isinstance(last, dict) else None
    fullname = last_data.get("name") if isinstance(last_data, dict) else None
    if (
        not isinstance(last, dict)
        or re.fullmatch(r"t[1-6]", str(last.get("kind") or "")) is None
        or not isinstance(fullname, str)
        or _PAGINATION_FULLNAME.fullmatch(fullname) is None
        or not fullname.startswith(f"{last['kind']}_")
    ):
        return payload
    restored = dict(payload)
    restored_data = dict(payload["data"])
    restored_data["after"] = fullname
    restored["data"] = restored_data
    return restored


def _slice_randomrising_page(payload: object, route: RedditRoute) -> dict | None:
    """Apply a stable pseudo-random order to the exact current rising pool."""

    if not (
        isinstance(payload, dict)
        and payload.get("kind") == "Listing"
        and isinstance(payload.get("data"), dict)
        and isinstance(payload["data"].get("children"), list)
        and (route.label or "").endswith("randomrising")
    ):
        return None
    children = payload["data"]["children"]
    fullnames: list[str] = []
    for child in children:
        data = child.get("data") if isinstance(child, dict) else None
        fullname = data.get("name") if isinstance(data, dict) else None
        if (
            not isinstance(child, dict)
            or child.get("kind") != "t3"
            or not isinstance(fullname, str)
            or re.fullmatch(r"t3_[A-Za-z0-9]{2,16}", fullname) is None
            or fullname in fullnames
        ):
            return None
        fullnames.append(fullname)
    scope = urlparse(route.canonical_url).path.rstrip("/").casefold()
    ordered = sorted(
        zip(fullnames, children),
        key=lambda pair: hashlib.sha256(
            (
                "fetchaller-randomrising-v1\0"
                + scope
                + "\0"
                + pair[0]
            ).encode()
        ).digest(),
    )
    query = parse_qs(
        urlparse(route.canonical_url).query,
        keep_blank_values=True,
    )
    raw_limit = (query.get("limit") or [""])[0]
    requested_limit = (
        min(100, int(raw_limit))
        if raw_limit.isdigit() and int(raw_limit) > 0
        else 25
    )
    requested_after = (query.get("after") or [None])[0]
    requested_before = (query.get("before") or [None])[0]
    ordered_fullnames = [pair[0] for pair in ordered]
    start = 0
    end = len(ordered)
    if requested_after is not None:
        if requested_after not in ordered_fullnames:
            return None
        start = ordered_fullnames.index(requested_after) + 1
    elif requested_before is not None:
        if requested_before not in ordered_fullnames:
            return None
        end = ordered_fullnames.index(requested_before)
        start = max(0, end - requested_limit)
    bounded = ordered[start : min(end, start + requested_limit)]
    bounded_end = start + len(bounded)
    result = dict(payload)
    data = dict(payload["data"])
    data.update(
        {
            "children": [pair[1] for pair in bounded],
            "dist": len(bounded),
            "after": (
                bounded[-1][0]
                if bounded and bounded_end < len(ordered)
                else None
            ),
            "before": (
                bounded[0][0]
                if bounded and start > 0
                else None
            ),
        }
    )
    result["data"] = data
    return result


def _multi_feed_scope_error(metadata: object, listing: object) -> str | None:
    """Reject a multireddit feed that escapes its exact community membership."""

    if not isinstance(metadata, dict) or not isinstance(metadata.get("data"), dict):
        return "Reddit returned invalid multireddit details."
    members = {
        str(subreddit.get("name") or subreddit.get("display_name")).casefold()
        for subreddit in metadata["data"].get("subreddits") or []
        if isinstance(subreddit, dict)
        and _nonempty_string(
            subreddit.get("name") or subreddit.get("display_name"),
            maximum=100,
        )
    }
    if not isinstance(listing, dict) or not isinstance(listing.get("data"), dict):
        return "Reddit returned an invalid multireddit feed."
    children = listing["data"].get("children")
    if not isinstance(children, list):
        return "Reddit returned an invalid multireddit feed."
    for child in children:
        data = child.get("data") if isinstance(child, dict) else None
        subreddit = data.get("subreddit") if isinstance(data, dict) else None
        if (
            not isinstance(subreddit, str)
            or not subreddit
            or subreddit.casefold() not in members
        ):
            return (
                "Reddit returned an item outside the requested "
                "multireddit communities."
            )
    return None


async def _paginate_anonymous_moderators(
    first_payload: dict,
    *,
    subreddit: str,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """Merge an anonymously readable roster without silently losing pages."""

    first_data = first_payload.get("data")
    if not isinstance(first_data, dict):
        return {"error": "Reddit moderator roster returned an invalid response."}
    first_children = first_data.get("children")
    if not isinstance(first_children, list):
        return {"error": "Reddit moderator roster returned an invalid response."}

    children = list(first_children)
    after = first_data.get("after")
    seen: set[str] = set()
    for _page in range(1, _MAX_MODERATOR_PAGES):
        if after is None:
            merged = dict(first_payload)
            merged_data = dict(first_data)
            merged_data["children"] = children
            merged_data["after"] = None
            merged["data"] = merged_data
            return {"data": merged}
        if (
            not isinstance(after, str)
            or not _MODERATOR_CURSOR.fullmatch(after)
            or after in seen
        ):
            return {
                "error": (
                    "Reddit moderator roster returned an invalid pagination "
                    "cursor."
                )
            }
        seen.add(after)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"error": "Reddit moderator roster request timed out."}
        page_url = (
            f"https://www.reddit.com/r/{quote(subreddit)}/"
            "about/moderators.json?"
            + urlencode(
                {
                    "limit": "500",
                    "raw_json": "1",
                    "after": after,
                }
            )
        )
        result = await fetch_reddit_json(
            page_url,
            session,
            queue,
            remaining,
            auth_required_on_403=True,
        )
        if "data" not in result:
            return result
        page_payload = result["data"]
        if not valid_moderator_roster(page_payload):
            return {
                "error": "Reddit moderator roster returned an invalid response."
            }
        page_data = page_payload["data"]
        page_children = page_data["children"]
        children.extend(page_children)
        after = page_data.get("after")

    if after is not None:
        return {
            "error": (
                "Reddit moderator roster exceeded the bounded pagination limit."
            )
        }
    merged = dict(first_payload)
    merged_data = dict(first_data)
    merged_data["children"] = children
    merged_data["after"] = None
    merged["data"] = merged_data
    return {"data": merged}


def _is_fixed_new_reddit_html_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        parsed = urlparse(value)
        port = parsed.port
    except (TypeError, ValueError):
        return False
    return not (
        len(value) > 8192
        or not value.isascii()
        or any(
            ord(character) <= 0x20
            or ord(character) == 0x7F
            or character == "\\"
            for character in value
        )
        or parsed.scheme != "https"
        or (parsed.hostname or "").rstrip(".").casefold()
        != "www.reddit.com"
        or port not in (None, 443)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.params
        or parsed.fragment
    )


def _is_exact_wiki_pages_html_route(source_url: str, response_url: str) -> bool:
    """Pin the wiki OAuth boundary to one unchanged anonymous HTML route."""

    if not (
        _is_fixed_new_reddit_html_url(source_url)
        and _is_fixed_new_reddit_html_url(response_url)
    ):
        return False
    source = urlparse(source_url)
    response = urlparse(response_url)
    pattern = re.compile(
        r"/r/(?P<subreddit>[a-zA-Z0-9][a-zA-Z0-9_]{0,20})/"
        r"wiki/pages/\Z"
    )
    source_match = pattern.fullmatch(source.path)
    response_match = pattern.fullmatch(response.path)
    return (
        source_match is not None
        and response_match is not None
        and not source.query
        and not response.query
        and source_match.group("subreddit").casefold()
        == response_match.group("subreddit").casefold()
    )


async def _fetch_reddit_html(
    url: str,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    *,
    auth_required_on_403: bool = False,
    accept: str | None = None,
) -> dict:
    """Fetch one fixed-origin New Reddit HTML document under the shared budget.

    A page keeps the browser identity's own Accept; ``accept`` is for a partial.
    """

    if not _is_fixed_new_reddit_html_url(url):
        return {"error": "Invalid New Reddit HTML URL."}

    async def _get():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise wafer.WaferTimeout(url, 0)
        return await session.get(
            url,
            headers={"Referer": "https://www.reddit.com/", **({"Accept": accept} if accept else {})},
            timeout=remaining,
        )

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": "Request timed out."}
    try:
        if queue is not None:
            response = await queue.enqueue(_get, _queue_timeout=remaining, _budget="web")
        else:
            await asyncio.wait_for(reddit_limiter.wait(), timeout=remaining)
            response = await _get()
    except RedditReadHeldError as exc:
        return {"error": str(exc)}
    except (TimeoutError, wafer.WaferTimeout):
        return {"error": "Request timed out."}
    except wafer.ResponseTooLarge:
        return {"error": "Reddit response too large (exceeds 50MB limit)."}
    except wafer.RateLimited as exc:
        # A raised 429 sets the same backoff as a returned one.
        applied_delay = 60.0 if exc.retry_after is None else exc.retry_after
        if queue is not None:
            queue.set_backoff(429, retry_after=exc.retry_after, budget="web")
        else:
            reddit_limiter.defer(applied_delay)
        return {"error": f"Rate limited by Reddit. Retry after {applied_delay:g}s."}
    except Exception:
        return {"error": "New Reddit HTML fetch failed."}

    response_url = str(getattr(response, "url", url))
    if not _is_fixed_new_reddit_html_url(response_url):
        return {"error": "New Reddit HTML fetch left the fixed Reddit origin."}
    retry_after = parse_retry_after(response.headers.get("retry-after"))
    if response.status_code == 429:
        applied_delay = 60.0 if retry_after is None else retry_after
        if queue is not None:
            queue.set_backoff(429, retry_after=retry_after, budget="web")
        else:
            reddit_limiter.defer(applied_delay)
        return {
            "error": f"Rate limited by Reddit. Retry after {applied_delay:g}s."
        }
    if response.status_code == 403:
        payload = None
        try:
            payload = response.json()
        except Exception:
            pass
        if (
            auth_required_on_403
            and _is_exact_wiki_pages_html_route(url, response_url)
            and (payload is None or payload == {} or payload == [])
        ):
            # This exact anonymous boundary is account-gated by Reddit.
            # It is not a transport block and must not poison the shared queue.
            return {"auth_required": True}
        applied_delay = 300.0 if retry_after is None else retry_after
        if queue is not None:
            queue.set_backoff(403, retry_after=retry_after)
        else:
            reddit_limiter.defer(applied_delay)
    if response.status_code >= 400:
        return {"error": f"Reddit returned HTTP {response.status_code}."}
    content_type = str(response.headers.get("content-type") or "").lower()
    mime = content_type.partition(";")[0].strip()
    if mime not in {"text/html", "application/xhtml+xml"} and not mime.endswith(
        "+html"
    ):
        return {"error": "Reddit returned a non-HTML response."}
    return {"html": response.text}


async def _fetch_reddit_wiki_page_tree(
    subreddit: str,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """Read the wiki page index from New Reddit's own anonymous GraphQL route."""

    result = await _post_wiki_page_revisions(
        subreddit, "index", None, session, queue, deadline
    )
    if "error" in result:
        return result
    pages = parse_reddit_wiki_page_tree(result["payload"], subreddit)
    if pages is None:
        return {
            "error": (
                "Reddit returned an invalid anonymous wiki page tree for "
                f"r/{subreddit}."
            )
        }
    return {"pages": pages}


async def _post_wiki_page_revisions(
    subreddit: str,
    page: str,
    after: str | None,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """POST ``WikiPageRevisionsV2`` to New Reddit's own anonymous GraphQL.

    This is the logged-out path the wiki UI itself uses, so it needs no OAuth
    scope and no browser. It answers a page's revision history (``after``
    pages it) with the community's page tree. It only works with the CSRF
    token Reddit hands the same session, so the caller must already have
    loaded a New Reddit document; a missing or malformed token is reported
    instead of retried without one. Returns ``{"payload"}`` or ``{"error"}``.
    """

    if re.fullmatch(r"[A-Za-z0-9_]{1,21}", subreddit) is None:
        return {"error": "Invalid subreddit for the Reddit wiki page index."}
    if not _safe_wiki_page(page):
        return {"error": "Invalid Reddit wiki page name."}
    variables = {"subredditName": subreddit, "wikiPageName": page}
    if after is not None:
        variables["after"] = after
    csrf_token = session.get_cookie("csrf_token", "https://www.reddit.com/")
    if not isinstance(csrf_token, str) or _CSRF_TOKEN_RE.fullmatch(csrf_token) is None:
        return {
            "error": (
                "Reddit did not issue the CSRF token its anonymous wiki page "
                "index requires."
            )
        }

    async def _post():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise wafer.WaferTimeout(_SHREDDIT_GRAPHQL_URL, 0)
        return await session.post(
            _SHREDDIT_GRAPHQL_URL,
            json={
                "operation": _WIKI_PAGE_TREE_OPERATION,
                "variables": variables,
                "csrf_token": csrf_token,
            },
            headers={
                "Accept": "*/*",
                "Origin": "https://www.reddit.com",
                "Referer": f"https://www.reddit.com/r/{quote(subreddit, safe='')}/wiki/pages/",
            },
            timeout=remaining,
            max_response_size=_MAX_WIKI_PAGE_TREE_BYTES,
        )

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": "Request timed out."}
    try:
        if queue is not None:
            response = await queue.enqueue(_post, _queue_timeout=remaining, _budget="web")
        else:
            await asyncio.wait_for(reddit_limiter.wait(), timeout=remaining)
            response = await _post()
    except RedditReadHeldError as exc:
        return {"error": str(exc)}
    except (TimeoutError, wafer.WaferTimeout):
        return {"error": "Request timed out."}
    except wafer.ResponseTooLarge:
        return {"error": "Reddit wiki page index response too large."}
    except wafer.RateLimited as exc:
        applied_delay = 60.0 if exc.retry_after is None else exc.retry_after
        if queue is not None:
            queue.set_backoff(429, retry_after=exc.retry_after, budget="web")
        else:
            reddit_limiter.defer(applied_delay)
        return {"error": f"Rate limited by Reddit. Retry after {applied_delay:g}s."}
    except Exception:
        return {"error": "Reddit anonymous wiki page index fetch failed."}

    response_url = str(getattr(response, "url", _SHREDDIT_GRAPHQL_URL))
    if response_url.split("?", 1)[0].split("#", 1)[0] != _SHREDDIT_GRAPHQL_URL:
        return {
            "error": "Reddit wiki page index left its fixed anonymous route."
        }
    retry_after = parse_retry_after(response.headers.get("retry-after"))
    if response.status_code in {403, 429}:
        applied_delay = (
            (60.0 if response.status_code == 429 else 300.0)
            if retry_after is None
            else retry_after
        )
        if queue is not None:
            queue.set_backoff(response.status_code, retry_after=retry_after, budget="web")
        else:
            reddit_limiter.defer(applied_delay)
    if response.status_code != 200:
        return {
            "error": f"Reddit wiki page index returned HTTP {response.status_code}."
        }
    mime = str(response.headers.get("content-type") or "").partition(";")[0].strip()
    if mime.lower() != "application/json":
        return {"error": "Reddit wiki page index returned a non-JSON response."}
    try:
        payload = response.json()
    except Exception:
        return {"error": "Reddit wiki page index returned unparsable JSON."}
    return {"payload": payload}


def _safe_wiki_page(page: str) -> bool:
    """A decoded wiki page path, as the router accepts it (it is sent as a
    JSON variable, never spliced into a URL)."""

    return (
        isinstance(page, str)
        and 0 < len(page) <= 1024
        and all(
            part not in {"", ".", ".."}
            and len(part) <= 256
            and all(ord(character) >= 0x20 and ord(character) != 0x7F for character in part)
            for part in page.split("/")
        )
    )


def _bounded_related_detail(detail: object) -> str:
    text = re.sub(r"\s+", " ", str(detail)).strip() or "unknown error"
    kept, cut_marker = bounded(text, 300)
    return kept + cut_marker


def _add_related_notice(listing: dict, count: int, detail: object) -> None:
    if count <= 0:
        return
    notices = listing.setdefault("_enrichment_notices", [])
    if isinstance(notices, list):
        notices.append(
            {
                "count": count,
                "detail": _bounded_related_detail(detail),
            }
        )


async def _enrich_related_listing(
    listing: dict,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """Replace partial cards with authoritative post JSON without reordering."""

    data = listing.get("data")
    children = data.get("children") if isinstance(data, dict) else None
    if not isinstance(children, list) or not children:
        return listing

    enriched = dict(listing)
    enriched_data = dict(data)
    enriched_children = list(children)
    enriched_data["children"] = enriched_children
    enriched["data"] = enriched_data

    for batch_start in range(0, len(children), 100):
        batch = children[batch_start : batch_start + 100]
        fullnames = [
            str(child["data"].get("name") or f"t3_{child['data']['id']}")
            for child in batch
        ]
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            _add_related_notice(
                enriched,
                len(children) - batch_start,
                "the overall Reddit request timed out before enrichment",
            )
            break
        # /api/info, and /by_id for more than one post, are refused to
        # logged-out clients; PostsByIds reads the batch in one request.
        result = await _fetch_post_listing(fullnames, session, queue, remaining)
        if "error" in result:
            _add_related_notice(enriched, len(batch), result["error"])
            continue
        authoritative_payload = result["data"]
        if not _is_listing_payload(
            authoritative_payload,
            allowed_kinds=frozenset({"t3"}),
        ):
            _add_related_notice(
                enriched,
                len(batch),
                "Reddit returned an invalid related-post detail response",
            )
            continue
        authoritative: dict[str, dict] = {}
        for child in authoritative_payload["data"]["children"]:
            child_data = child["data"]
            fullname = str(
                child_data.get("name") or f"t3_{child_data['id']}"
            )
            if fullname in fullnames and fullname not in authoritative:
                authoritative[fullname] = child

        missing = 0
        for offset, fullname in enumerate(fullnames):
            replacement = authoritative.get(fullname)
            if replacement is None:
                missing += 1
                continue
            enriched_children[batch_start + offset] = replacement
        _add_related_notice(
            enriched,
            missing,
            "Reddit omitted the requested post details",
        )
    return enriched


async def _fetch_post_listing(
    fullnames: list[str],
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    timeout: float,
) -> dict:
    """Several posts in one read, as a REST post Listing in request order.

    ``/by_id`` serves one post but refuses a list (and ``/api/info``) to
    logged-out clients, so a batch is the app's ``PostsByIds``. Posts Reddit
    returns nothing for are left out; callers already name what is missing.
    """

    if not fullnames or not all(_POST_FULLNAME.fullmatch(value) for value in fullnames):
        return {"error": "Invalid Reddit post ID batch."}
    result = await fetch_reddit_graphql(
        posts_by_ids_request([value[3:] for value in fullnames]),
        session,
        queue,
        timeout,
    )
    if "error" in result:
        return result
    converted = posts_by_ids_things(result["data"], fullnames)
    if "error" in converted:
        return converted
    things = converted["things"]
    return {
        "data": {
            "kind": "Listing",
            "data": {
                "children": [things[value] for value in fullnames if value in things],
                "after": None,
                "before": None,
            },
        }
    }


def _refused_detail(result: dict, what: str) -> dict:
    """Name the read Reddit refused, keeping the refusal marker."""

    if result.get("reddit_refused"):
        return {"error": f"{what}: {result['error']}", "reddit_refused": True}
    return result


def _markdown(route: RedditRoute, content: str) -> dict:
    return {
        "content": content,
        "content_type": "markdown",
        "url": route.canonical_url,
    }


async def _fetch_user_about(
    username: str,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
) -> dict:
    """A user's about payload, read the way the Reddit app reads it.

    ``/user/<name>/about.json`` is refused to logged-out clients, so this is
    the app's ``UserProfile`` operation in the REST ``t2`` shape. An account
    without a profile has no profile date; its account-level cake day is then
    read with one more call so the profile still says when it was created.
    """

    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": "Request timed out."}
    result = await fetch_reddit_graphql(
        user_profile_request(username),
        session,
        queue,
        remaining,
    )
    if "error" in result:
        return result
    converted = user_profile_about(result["data"], username)
    if "error" in converted:
        return converted
    if "content_state" in converted:
        return {"data": {"_reddit_content_state": converted["content_state"]}}
    about = converted["data"]
    account_id = converted.get("needs_cake_day")
    remaining = deadline - time.monotonic()
    if isinstance(account_id, str) and remaining > 0:
        cake = await fetch_reddit_graphql(
            account_cake_day_request(account_id),
            session,
            queue,
            remaining,
        )
        day = account_cake_day(cake.get("data"), account_id)
        if day is not None:
            about["data"]["cake_day"] = day
    return {"data": about}


async def _fetch_reddit_thread(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    timeout: float,
    max_tokens: int,
    chars_per_token: int,
    comments_mode: str = "fast",
) -> dict:
    """A thread: its post over ``/by_id``, its comments over GraphQL.

    The two are joined into the REST thread's two-Listing shape, so the
    renderer and its rules (score as score, ``upvote_ratio`` only when
    returned) are unchanged. A pinned-post route first resolves Reddit's
    sticky redirect, then reads the thread it names.
    """

    if route.label == "sticky":
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        resolved = await fetch_reddit_json(
            route.requests[0],
            session,
            queue,
            remaining,
            resolve_sticky=True,
        )
        if "error" in resolved:
            return resolved
        data = resolved.get("data")
        if isinstance(data, dict) and data.get("_reddit_content_state"):
            return _markdown(route, f"# Reddit\n\n{data['_reddit_content_state']}")
        target = urlparse(str(resolved.get("sticky_thread") or ""))
        match = re.fullmatch(
            r"/r/([A-Za-z0-9][A-Za-z0-9_]{0,20})/comments/([A-Za-z0-9]{2,16})/"
            r"[^/]{1,512}/\.json",
            target.path,
        )
        if match is None:
            return {
                "error": "Reddit did not name a pinned thread for this community."
            }
        query = parse_qs(urlparse(route.canonical_url).query, keep_blank_values=True)
        kept = {
            name: values[0]
            for name, values in query.items()
            if name in {"sort", "limit", "depth"} and values
        }
        thread_url = (
            f"https://www.reddit.com/r/{match.group(1)}/comments/{match.group(2)}/"
            + (f"?{urlencode(kept)}" if kept else "")
        )
        resolved_route = route_reddit_url(thread_url, max_tokens=max_tokens)
        if resolved_route is None or resolved_route.kind != "thread":
            return {"error": "Reddit named an unreadable pinned thread."}
        route = resolved_route

    post_payload: object = None
    comment_payload: object = {}
    for request in route.requests:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        if isinstance(request, RedditGraphQLRequest):
            post_id = str(request.variables.get("id") or "").removeprefix("t3_")
            result = await fetch_reddit_graphql(request, session, queue, remaining)
            if "error" in result:
                return _refused_detail(result, "Reddit thread comments")
            converted = post_comments_listing(result["data"], post_id=post_id)
            if "content_state" in converted:
                return _markdown(route, "# Reddit thread\n\nPost not found.")
            if "error" in converted:
                return converted
            if not _is_comment_listing_payload(converted["data"]):
                return {"error": "Reddit returned an invalid thread response."}
            comment_payload = converted["data"]
            continue
        result = await fetch_reddit_json(request, session, queue, remaining)
        if "error" in result:
            return _refused_detail(result, "Reddit thread post")
        data = result["data"]
        if isinstance(data, dict) and data.get("_reddit_content_state"):
            return _markdown(route, f"# Reddit\n\n{data['_reddit_content_state']}")
        if not _is_listing_payload(data, allowed_kinds=frozenset({"t3"})):
            return {"error": "Reddit returned an invalid thread response."}
        if not data["data"]["children"]:
            return _markdown(route, "# Reddit thread\n\nPost not found.")
        post_payload = data
    comments_request = next(
        (r for r in route.requests if isinstance(r, RedditGraphQLRequest)), None
    )
    if (
        comments_request is not None
        and isinstance(comment_payload, dict)
        and isinstance(comment_payload.get("data"), dict)
    ):
        if comments_mode == "more":
            await _load_more_comments(
                route,
                comments_request,
                post_payload,
                comment_payload,
                session=session,
                queue=queue,
                deadline=deadline,
                max_chars=max(1, max_tokens * chars_per_token),
            )
        elif _comment_continuations(
            comment_payload, top_level=route.selected_comment_id is None
        ):
            comment_payload["_fetchaller_notice"] = (
                "[More comments are linked below. Reddit returns at most 200 "
                "per read; fetch with redditComments \"more\" to follow the "
                "links automatically.]"
            )
    content = render_reddit_route(
        route,
        [[post_payload, comment_payload]],
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return _markdown(route, content)


# redditComments="more": Reddit returns at most 200 comments per PostComments
# read whatever ``count`` asks for (measured 2026-10-31 at 500, 1,000 and
# 2,000), so a fuller thread is the forest's own continuations followed in
# turn. Bounded by reads, the caller's output budget and its deadline.
REDDIT_COMMENT_MODES = frozenset({"fast", "more"})
_MORE_COMMENT_READS = 5
_MORE_COMMENT_PAGE = 200
# Leave room for the shared queue's pacing (~6 s) plus the read itself, so an
# extra read is never cut off by the caller's own timeout -- which would lose
# everything already loaded, not just that read.
_MORE_COMMENT_MIN_REMAINING = 8.0
_MORE_COMMENT_MARGIN = 1.5


def _comment_continuations(listing: dict, *, top_level: bool) -> list[tuple[list, int]]:
    """``(siblings, index)`` of each cursor stub, top-level page first.

    The top-level page is worth up to 200 comments a read; a nested "more
    replies" stub measured 25. So the top-level continuation comes first and
    nested ones follow in reading order.
    """

    top: list[tuple[list, int]] = []
    nested: list[tuple[list, int]] = []
    pending: list[tuple[list, int, bool]] = [(listing["data"]["children"], 0, True)]
    while pending:
        siblings, index, is_top = pending.pop()
        if index >= len(siblings):
            continue
        pending.append((siblings, index + 1, is_top))
        child = siblings[index]
        data = child.get("data") if isinstance(child, dict) else None
        if not isinstance(data, dict):
            continue
        if child.get("kind") == "more" and valid_comment_cursor(data.get("cursor")):
            (top if is_top else nested).append((siblings, index))
        elif child.get("kind") == "t1" and isinstance(data.get("replies"), dict):
            pending.append((data["replies"]["data"]["children"], 0, False))
    return (top if top_level else []) + nested


def _rendered_thread_length(route: RedditRoute, post: object, comments: dict) -> int:
    return len(
        render_reddit_route(route, [[post, comments]], max_tokens=10**8)
    )


async def _load_more_comments(
    route: RedditRoute,
    request: RedditGraphQLRequest,
    post_payload: object,
    comments: dict,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    max_chars: int,
) -> None:
    """Follow the forest's continuations into ``comments`` until full.

    Stops at the read cap, when the rendered thread already fills the
    caller's budget, before the deadline, or at the first failed read, and
    says how many extra reads were made. What it does not load keeps its link.
    """

    post_id = str(request.variables.get("id") or "").removeprefix("t3_")
    base = {
        key: value
        for key, value in request.variables.items()
        if key not in {"after", "focusedCommentContext", "numParents"}
    }
    base["count"] = _MORE_COMMENT_PAGE
    reads = 0
    stopped = ""
    while reads < _MORE_COMMENT_READS:
        stubs = _comment_continuations(
            comments,
            # A focused permalink is about one comment's thread; its top-level
            # continuation is the rest of the post, not more of that thread.
            top_level=route.selected_comment_id is None,
        )
        if not stubs:
            break
        if _rendered_thread_length(route, post_payload, comments) >= max_chars:
            stopped = "the output budget is full"
            break
        remaining = deadline - time.monotonic()
        if remaining < _MORE_COMMENT_MIN_REMAINING:
            stopped = "the request's timeout is near (raise timeout for more)"
            break
        siblings, index = stubs[0]
        stub = siblings[index]["data"]
        result = await fetch_reddit_graphql(
            graphql_request("PostComments", {**base, "after": stub["cursor"]}),
            session,
            queue,
            remaining - _MORE_COMMENT_MARGIN,
        )
        converted = (
            post_comments_listing(result["data"], post_id=post_id)
            if "data" in result
            else result
        )
        page = converted.get("data")
        if not isinstance(page, dict) or not _is_comment_listing_payload(page):
            stopped = "a continuation read failed: " + _bounded_related_detail(
                converted.get("error") or converted.get("content_state") or "invalid"
            )
            break
        siblings[index : index + 1] = page["data"]["children"]
        reads += 1
    left = _comment_continuations(
        comments, top_level=route.selected_comment_id is None
    )
    if left and not stopped:
        stopped = f"the {_MORE_COMMENT_READS}-read limit was reached"
    comments["_fetchaller_notice"] = (
        f"[redditComments=more: followed {reads} continuation "
        f"{'read' if reads == 1 else 'reads'}"
        + (f"; stopped because {stopped}" if stopped else "")
        + (
            "; the rest are linked below]"
            if left
            else "; every comment Reddit lists here is loaded]"
        )
    )


def _requested_fullnames(route: RedditRoute) -> list[str]:
    parts = [part for part in urlparse(route.canonical_url).path.split("/") if part]
    raw = unquote(parts[1]) if len(parts) == 2 else ""
    return list(
        dict.fromkeys(
            value
            for value in re.split(r"[\s,]+", raw)
            if _THING_FULLNAME.fullmatch(value)
        )
    )


def _missing_notice(missing: list[str]) -> str | None:
    if not missing:
        return None
    shown = ", ".join(missing[:10])
    more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
    return (
        f"Reddit returned nothing for {len(missing)} requested "
        f"{'item' if len(missing) == 1 else 'items'} (deleted, removed or "
        f"never existed): {shown}{more}."
    )


async def _fetch_items_by_id(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    timeout: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """``/by_id`` with comments: one GraphQL batch plus one ``/by_id`` read.

    The two answers are merged back into the order the URL asked for, and any
    fullname Reddit returned nothing for is named rather than dropped.
    """

    requested = _requested_fullnames(route)
    things: dict[str, dict] = {}
    for request in route.requests:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        if isinstance(request, RedditGraphQLRequest):
            fullnames = [str(value) for value in request.variables.get("ids") or []]
            is_posts = request.operation == "PostsByIds"
            result = await fetch_reddit_graphql(request, session, queue, remaining)
            if "error" in result:
                return _refused_detail(
                    result,
                    "Reddit post lookup" if is_posts else "Reddit comment lookup",
                )
            converted = (
                posts_by_ids_things if is_posts else comments_by_ids_things
            )(result["data"], fullnames)
            if "error" in converted:
                return converted
            things.update(converted["things"])
            continue
        result = await fetch_reddit_json(request, session, queue, remaining)
        if "error" in result:
            return _refused_detail(result, "Reddit post lookup")
        data = result["data"]
        if isinstance(data, dict) and data.get("_reddit_content_state"):
            continue
        if not _is_listing_payload(data, allowed_kinds=frozenset({"t3"})):
            return {"error": "Reddit returned an invalid listing response."}
        for child in data["data"]["children"]:
            child_data = child["data"]
            fullname = str(child_data.get("name") or f"t3_{child_data.get('id')}")
            if fullname in requested and fullname not in things:
                things[fullname] = child
    children = [things[fullname] for fullname in requested if fullname in things]
    listing_data: dict[str, object] = {
        "children": children,
        "after": None,
        "before": None,
    }
    notice = _missing_notice([value for value in requested if value not in things])
    if notice:
        listing_data["_fetchaller_notice"] = notice
    listing = {"kind": "Listing", "data": listing_data}
    if not _is_listing_payload(listing, allowed_kinds=frozenset({"t1", "t3"})):
        return {"error": "Reddit returned an invalid listing response."}
    content = render_reddit_route(
        route,
        [listing],
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return _markdown(route, content)


_SEARCH_SPLIT_NOTICE = (
    "Reddit answers a logged-out search for posts, communities and accounts "
    "as separate searches, so each was read on its own and they cannot share "
    "one page cursor. To read further, search one type at a time "
    "(type=link, type=sr or type=user)."
)


def _unfollowable_search_cursor(route: RedditRoute) -> str | None:
    """Why a search URL's page cursor cannot be followed, or None.

    The router drops a cursor the read cannot carry; reading page one in its
    place would answer a different page as though it were the one asked for.
    """

    query = parse_qs(urlparse(route.canonical_url).query)
    asked = {name for name in ("after", "before") if query.get(name)}
    if not asked:
        return None
    if len(route.requests) > 1:
        return (
            "A Reddit search for several kinds is one read per kind, which "
            "cannot share a page cursor; page one kind at a time (type=link, "
            "type=sr or type=user)."
        )
    request = route.requests[0]
    if isinstance(request, RedditGraphQLRequest):
        if "before" in asked:
            return (
                "Reddit's post search pages forward only: a `before` cursor "
                "cannot be followed. Use `after`."
            )
        if "afterCursor" not in request.variables:
            return (
                "Reddit's post search pages with its own cursor (opaque base64, "
                "e.g. OQ==, from a previous fetchaller page); this `after` is "
                "not one."
            )
        return None
    sent = parse_qs(urlparse(request).query)
    if any(name not in sent for name in asked):
        return "This Reddit search cannot follow that page cursor."
    return None


async def _fetch_search(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    timeout: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """A search: ``SearchPosts`` for posts, the directory searches for
    communities and accounts (``/search.json`` is refused logged out)."""

    if not route.requests:
        return {"error": "Invalid Reddit search route."}
    single = len(route.requests) == 1
    if (unfollowable := _unfollowable_search_cursor(route)) is not None:
        return {"error": unfollowable}
    children: list[dict] = []
    after = before = None
    for request in route.requests:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        if isinstance(request, RedditGraphQLRequest):
            if request.operation != "SearchPosts":
                return {"error": "Invalid Reddit search route."}
            result = await fetch_reddit_graphql(request, session, queue, remaining)
            if "error" in result:
                return _refused_detail(result, "Reddit post search")
            converted = search_posts_listing(
                result["data"], subreddits=search_scope(request)
            )
            if "error" in converted:
                return converted
            data = converted["listing"]
        else:
            result = await fetch_reddit_json(request, session, queue, remaining)
            if "error" in result:
                return _refused_detail(result, "Reddit search")
            data = result["data"]
            if isinstance(data, dict) and data.get("_reddit_content_state"):
                if single:
                    return _markdown(
                        route,
                        render_reddit_route(
                            route,
                            [data],
                            max_tokens=max_tokens,
                            chars_per_token=chars_per_token,
                        ),
                    )
                continue
            if not _is_listing_payload(data, allowed_kinds=frozenset({"t2", "t5"})):
                return {"error": "Reddit returned an invalid search response."}
        children.extend(data["data"]["children"])
        if single:
            after = data["data"].get("after")
            before = data["data"].get("before")
    listing_data: dict[str, object] = {
        "children": children,
        "after": after,
        "before": before,
        "dist": len(children),
    }
    if not single:
        listing_data["_fetchaller_notice"] = _SEARCH_SPLIT_NOTICE
    listing = {"kind": "Listing", "data": listing_data}
    if not _is_listing_payload(listing, allowed_kinds=frozenset({"t2", "t3", "t5"})):
        return {"error": "Reddit returned an invalid search response."}
    return _markdown(
        route,
        render_reddit_route(
            route,
            [listing],
            max_tokens=max_tokens,
            chars_per_token=chars_per_token,
        ),
    )


_FEED_DEFAULT_POSTS = 25


async def _fetch_duplicates(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    timeout: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """A post's other discussions, from Reddit's search for its link.

    ``/duplicates/<id>`` is refused to logged-out clients (2026-12-24). A
    crosspost carries the link of the post it came from, so the search finds
    crossposts as well as separate posts of the link; a text post, or a
    crosspost of one, has none, and only Reddit's count of its crossposts is
    known. The search matches words, so it also returns longer links.
    """

    def rendered(listing: dict) -> dict:
        return _markdown(
            route,
            render_reddit_route(
                route,
                [[source, listing]],
                max_tokens=max_tokens,
                chars_per_token=chars_per_token,
            ),
        )

    query = parse_qs(urlparse(route.canonical_url).query)
    after = (query.get("after") or [None])[0]
    if query.get("before") or (after and not valid_search_cursor(after)):
        return {
            "error": (
                "Reddit serves a post's other discussions to logged-out clients "
                "only through its search, which pages forward with its own "
                "cursor (opaque base64, e.g. OQ==, from a previous fetchaller "
                "page)."
            )
        }
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": f"Request timed out ({timeout:g}s limit)"}
    result = await fetch_reddit_json(route.requests[0], session, queue, remaining)
    if "error" in result:
        return _refused_detail(result, "The post")
    source = result["data"]
    if isinstance(source, dict) and source.get("_reddit_content_state"):
        return _markdown(route, f"# Reddit\n\n{source['_reddit_content_state']}")
    if not _is_listing_payload(source, allowed_kinds=frozenset({"t3"})):
        return {"error": "Reddit returned an invalid post response."}
    if not source["data"]["children"]:
        return _markdown(route, "# Reddit post\n\nPost not found.")
    post = source["data"]["children"][0]["data"]
    original = (post.get("crosspost_parent_list") or [post])[0]
    is_text = post.get("is_self") or original.get("is_self")
    link = "" if is_text else post_link_key(str(post.get("url") or ""))
    if not link:
        named = f"{'this' if original is post else 'the original'} {'text ' if is_text else ''}post"
        count = None if original is post and post.get("crosspost_parent") else original.get("num_crossposts")
        if count == 0:
            notice = f"Reddit counts no crossposts of {named}."
            return rendered({"kind": "Listing", "data": {"children": [], "_fetchaller_notice": notice}})
        counted = f"{count} crosspost{'' if count == 1 else 's'}" if isinstance(count, int) else "the crossposts"
        return {
            "error": (
                f"Reddit counts {counted} of {named} but refuses their list to logged-out clients, and "
                "without a link its search cannot look for them. The post is "
                f"https://www.reddit.com/comments/{post.get('id')}/."
            )
        }
    phrase = link.replace('"', "%22")
    phrase = f'url:"{phrase if len(phrase) <= 500 else phrase.partition("?")[0][:500]}"'
    requested = (query.get("limit") or [""])[0]
    try:
        request = search_posts_request(
            phrase,
            sort="new" if query.get("sort") == ["new"] else "comments",
            subreddits=query.get("sr") or (),
            limit=min(100, int(requested)) if requested.isdigit() and int(requested) else _FEED_DEFAULT_POSTS,
            after=after,
        )
    except ValueError as exc:
        return {"error": f"Reddit's search cannot list this post's other discussions: {exc}."}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": f"Request timed out ({timeout:g}s limit)"}
    result = await fetch_reddit_graphql(request, session, queue, remaining)
    if "error" in result:
        return _refused_detail(result, "Reddit post search")
    converted = search_posts_listing(result["data"], subreddits=search_scope(request))
    if "error" in converted:
        return converted
    found = converted["listing"]["data"]
    others = [child for child in found["children"] if child["data"].get("id") != post.get("id")]
    same = [
        child
        for child in others
        if unquote(post_link_key(str(child["data"].get("url") or ""))) == unquote(link)
    ]
    crossposts_only = (query.get("crossposts_only") or [""])[0].casefold() in {"1", "true"}
    listed = [child for child in same if not crossposts_only or child["data"].get("crosspost_parent")]
    notice = (
        "Reddit refuses its own list of these to logged-out clients. They are "
        "the posts its search finds with the same link, NSFW ones left out."
    )
    if len(listed) < len(same):
        notice += f" Left out because they are not crossposts: {len(same) - len(listed)}."
    if len(same) < len(others):
        notice += (
            f" Left out on this page because their link differs: {len(others) - len(same)}. The search: "
            f"https://www.reddit.com/search/?{urlencode({'q': phrase, 'sort': 'comments'})}"
        )
    whole = not (after or found["after"] or query.get("sr") or post.get("over_18"))
    if whole and len(others) == len(found["children"]):
        notice += " The search did not find this post itself, so the list may be incomplete."
    found["children"] = listed
    found["_fetchaller_notice"] = notice
    return rendered(converted["listing"])


async def _fetch_subreddit_feed_listing(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    timeout: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """``/r/<sub>/new`` or ``/rising``: the app's community feed, hydrated."""

    request = route.requests[0]
    if (
        len(route.requests) != 1
        or not isinstance(request, RedditGraphQLRequest)
        or route.subreddit is None
        or route.label not in {"new", "rising"}
    ):
        return {"error": "Invalid Reddit feed route."}
    query = parse_qs(urlparse(route.canonical_url).query)
    if query.get("before") and not query.get("after"):
        return {
            "error": (
                f"Reddit serves r/{route.subreddit}/{route.label} to logged-out "
                "clients only as the app's community feed, which pages forward: "
                "a `before` cursor cannot be followed. Use `after`."
            )
        }
    requested = (query.get("limit") or [""])[0]
    wanted = (
        min(100, int(requested))
        if requested.isdigit() and int(requested) > 0
        else _FEED_DEFAULT_POSTS
    )
    cursor = request.variables.get("after")
    after = None
    if cursor is not None:
        after = feed_cursor_fullname(cursor)
    if query.get("after") and after is None:
        return {
            "error": (
                f"Reddit's r/{route.subreddit}/{route.label} feed pages after a "
                "post (after=t3_...); this `after` is not one."
            )
        }
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": f"Request timed out ({timeout:g}s limit)"}
    result = await fetch_subreddit_feed(
        route.subreddit,
        route.label,
        wanted=wanted,
        after=after,
        session=session,
        queue=queue,
        timeout=remaining,
    )
    if "error" in result:
        return _refused_detail(result, f"Reddit's r/{route.subreddit} feed")
    state = (result.get("data") or {}).get("_reddit_content_state")
    if state:
        # The community's own state (banned, private, not found), as every
        # other mapped route reports it.
        return _markdown(route, f"# Reddit\n\n{state}")
    payload = result["listing"]
    notice = _feed_notice(payload, wanted)
    if notice and isinstance(payload.get("data"), dict):
        payload["data"]["_fetchaller_notice"] = notice
    content = render_reddit_route(
        route,
        [payload],
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return _markdown(route, content)


def _refusal_hint(route: RedditRoute) -> str | None:
    """What is still readable when Reddit refuses a route outright.

    Each of these REST reads is refused to logged-out clients (2026-11-22)
    and has no logged-out equivalent: the app's community feed has no random
    order, New Reddit's wiki page ignores ``?v=`` and its revision history
    needs a page name, and nothing else lists a wiki page's discussions.
    """

    sub = route.subreddit
    if not sub:
        return None
    base = f"https://www.reddit.com/r/{sub}"
    if route.kind == "listing" and route.label == "randomrising":
        return (
            f"r/{sub}/randomrising shuffles the community's rising listing, "
            "which Reddit serves logged-out clients only as the app's feed, and "
            f"that feed has no random order; read {base}/rising/ instead."
        )
    if route.kind in {"wiki", "wiki_diff"} and route.label:
        return (
            "Reddit serves no earlier wiki revision to logged-out clients: the "
            "page's JSON is refused and its rendered page ignores ?v=. The "
            f"current page is {base}/wiki/{route.label}/ and its history "
            f"{base}/wiki/revisions/{route.label}/."
        )
    if route.kind == "wiki_revisions":
        return (
            "Reddit serves wiki revision history to logged-out clients one page "
            f"at a time; name the page, e.g. {base}/wiki/revisions/index/ "
            f"(pages are listed at {base}/wiki/pages/)."
        )
    if route.kind == "wiki_discussions":
        return (
            "Reddit has no logged-out source for the posts that discuss a wiki "
            "page."
        )
    return None


def _is_wiki_html_request(route: RedditRoute) -> bool:
    """A wiki route read from New Reddit's page rather than refused JSON."""

    request = route.requests[0] if len(route.requests) == 1 else None
    return (
        isinstance(request, str)
        and route.subreddit is not None
        and bool(route.label)
        and _is_fixed_new_reddit_html_url(request)
        and urlparse(request).path.endswith("/")
        and not urlparse(request).query
    )


async def _fetch_wiki_page_html(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """A wiki page from its server-rendered New Reddit document."""

    result = await _fetch_reddit_html(route.requests[0], session, queue, deadline)
    if "error" in result:
        return result
    parsed = parse_reddit_wiki_page_html(result["html"], route.subreddit, route.label)
    if parsed is None:
        return {
            "error": (
                f"Reddit's page for r/{route.subreddit}/wiki/{route.label} did not "
                "render a wiki page (the community may be private, banned, or "
                "have no wiki)."
            )
        }
    if parsed.get("missing"):
        return {
            "error": (
                f"Reddit says r/{route.subreddit} has no wiki page named "
                f'"{route.label}".'
            )
        }
    if parsed.get("disabled"):
        return {
            "error": (
                f"Reddit says the moderators of r/{route.subreddit} have "
                "disabled its wiki."
            )
        }
    content = render_reddit_route(
        route,
        [parsed],
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return _markdown(route, content)


async def _fetch_wiki_page_revisions(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """A page's revision history: ``WikiPageRevisionsV2`` after its page.

    The operation needs the CSRF cookie New Reddit hands an anonymous session
    with its first document, so the revisions page itself is read first when
    the session has none yet.
    """

    query = parse_qs(urlparse(route.canonical_url).query)
    if query.get("before"):
        return {
            "error": (
                "Reddit's wiki revision history pages forward only: a `before` "
                "cursor cannot be followed. Use `after`."
            )
        }
    after = (query.get("after") or [None])[0]
    if after is not None and not valid_wiki_revision_cursor(after):
        return {
            "error": (
                "Reddit's wiki revision history pages with its own cursor (from "
                "a previous fetchaller page); this `after` is not one."
            )
        }
    csrf_token = session.get_cookie("csrf_token", "https://www.reddit.com/")
    if not isinstance(csrf_token, str) or _CSRF_TOKEN_RE.fullmatch(csrf_token) is None:
        seeded = await _fetch_reddit_html(route.requests[0], session, queue, deadline)
        if "error" in seeded:
            return seeded
    result = await _post_wiki_page_revisions(
        route.subreddit, route.label, after, session, queue, deadline
    )
    if "error" in result:
        return result
    listing = parse_reddit_wiki_revisions(
        result["payload"], route.subreddit, route.label
    )
    if listing is None:
        return {
            "error": (
                "Reddit returned an invalid wiki revision history for "
                f"r/{route.subreddit}/wiki/{route.label}."
            )
        }
    page = (
        ((result["payload"].get("data") or {}).get("subreddit") or {}).get("wiki") or {}
    ).get("page")
    if not listing["data"]["children"] and not isinstance(page, dict):
        return {
            "error": (
                f"Reddit says r/{route.subreddit} has no wiki page named "
                f'"{route.label}".'
            )
        }
    content = render_reddit_route(
        route,
        [listing],
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return _markdown(route, content)


async def _fetch_morechildren(
    route: RedditRoute,
    *,
    session: wafer.AsyncSession,
    queue: RedditRequestQueue | None,
    deadline: float,
    timeout: float,
    max_tokens: int,
    chars_per_token: int,
) -> dict:
    """The comments a legacy ``/api/morechildren`` link names.

    The endpoint is refused to logged-out clients. The comments themselves
    come from one GraphQL batch; their replies are not part of that answer,
    and the output says so and points at each comment's permalink.
    """

    request = route.requests[0]
    if not isinstance(request, RedditGraphQLRequest):
        return {"error": "Invalid Reddit comment-expansion route."}
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return {"error": f"Request timed out ({timeout:g}s limit)"}
    result = await fetch_reddit_graphql(request, session, queue, remaining)
    if "error" in result:
        return _refused_detail(result, "Reddit comment lookup")
    fullnames = [str(value) for value in request.variables.get("ids") or []]
    converted = comments_by_ids_things(result["data"], fullnames)
    if "error" in converted:
        return converted
    things = [converted["things"][value] for value in fullnames if value in converted["things"]]
    notices = [
        "Reddit no longer serves /api/morechildren to logged-out clients, so "
        "these comments were read individually and their own replies are not "
        "included: open a comment's permalink to read its replies."
    ]
    missing = _missing_notice([value for value in fullnames if value not in converted["things"]])
    if missing:
        notices.append(missing)
    payload = {
        "json": {"data": {"things": things}},
        "_fetchaller_notice": "\n\n".join(notices),
    }
    if not _is_morechildren_payload(payload):
        return {"error": "Reddit returned an invalid comment-expansion response."}
    content = render_reddit_route(
        route,
        [payload],
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return _markdown(route, content)


async def fetch_mapped_reddit(
    route: RedditRoute,
    *,
    max_tokens: int,
    timeout: float,
    chars_per_token: int = 4,
    config: Config | None = None,
    queue: RedditRequestQueue | None = None,
    browser_solver=None,
    reddit_comments: str = "fast",
) -> dict:
    """Fetch every JSON leg for a mapped URL under one overall deadline.

    ``reddit_comments`` is ``"fast"`` (one comment read) or ``"more"``
    (follow a thread's continuations to fill ``max_tokens``).
    """

    if reddit_comments not in REDDIT_COMMENT_MODES:
        return {"error": "redditComments must be \"fast\" or \"more\"."}

    deadline = time.monotonic() + timeout
    payloads: list[object] = []
    session = await _get_session(browser_solver)

    if route.kind in {"wiki", "wiki_revisions"} and _is_wiki_html_request(route):
        fetcher = (
            _fetch_wiki_page_html if route.kind == "wiki" else _fetch_wiki_page_revisions
        )
        return await fetcher(
            route,
            session=session,
            queue=queue,
            deadline=deadline,
            max_tokens=max_tokens,
            chars_per_token=chars_per_token,
        )

    if route.kind == "wiki_pages":
        if route.subreddit is None or len(route.requests) != 1:
            return {"error": "Invalid New Reddit wiki-page tree route."}
        result = await _fetch_reddit_html(
            route.requests[0],
            session,
            queue,
            deadline,
            auth_required_on_403=True,
        )
        if "error" in result:
            return result
        pages = (
            None
            if result.get("auth_required")
            else parse_reddit_wiki_pages_html(
                result["html"],
                route.subreddit,
            )
        )
        provenance = "ssr"
        anonymous_detail = "the anonymous page tree was unavailable"
        if pages is None:
            # New Reddit no longer server-renders the page tree on every wiki
            # document, but it still answers the same logged-out GraphQL route
            # the wiki UI uses. The HTML fetch above seeded the CSRF cookie it
            # needs, so this stays anonymous.
            tree = await _fetch_reddit_wiki_page_tree(
                route.subreddit,
                session,
                queue,
                deadline,
            )
            if "pages" in tree:
                pages = tree["pages"]
                provenance = "graphql"
            else:
                anonymous_detail = _bounded_related_detail(
                    tree.get("error", "the anonymous page tree was unavailable")
                )
        if pages is not None:
            payload = {
                "kind": "wikipagelisting",
                "data": pages,
                "_fetchaller_reddit_provenance": provenance,
            }
        else:
            # Anonymous-only by design: the SSR page tree and the GraphQL route
            # above are the whole contract, so an unavailable tree is an honest
            # failure rather than a prompt for credentials fetchaller never has.
            return {
                "error": (
                    "Reddit did not return a public wiki-page tree: "
                    f"{anonymous_detail}"
                )
            }
        schema_error = _payload_schema_error(route, 0, payload)
        if schema_error is not None:
            return {"error": schema_error}
        content = render_reddit_route(
            route,
            [payload],
            max_tokens=max_tokens,
            chars_per_token=chars_per_token,
        )
        return {
            "content": content,
            "content_type": "markdown",
            "url": route.canonical_url,
        }

    # Reads Reddit serves logged-out clients only over GraphQL (or as a
    # GraphQL batch merged with /by_id) have their own fetchers.
    graphql_fetchers = {
        "thread": _fetch_reddit_thread,
        "morechildren": _fetch_morechildren,
        "search": _fetch_search,
        "duplicates": _fetch_duplicates,
    }
    if route.kind in graphql_fetchers or (
        route.kind == "listing"
        and any(isinstance(request, RedditGraphQLRequest) for request in route.requests)
    ):
        fetcher = graphql_fetchers.get(route.kind, _fetch_items_by_id)
        if any(
            isinstance(request, RedditGraphQLRequest)
            and request.operation == "SubredditFeedSdui"
            for request in route.requests
        ):
            fetcher = _fetch_subreddit_feed_listing
        extra = {"comments_mode": reddit_comments} if route.kind == "thread" else {}
        return await fetcher(
            route,
            session=session,
            queue=queue,
            deadline=deadline,
            timeout=timeout,
            max_tokens=max_tokens,
            chars_per_token=chars_per_token,
            **extra,
        )

    for index, request_url in enumerate(route.requests):
        global_comments_transfer = (
            _global_comments_transfer(route, request_url)
            if isinstance(request_url, str)
            else None
        )
        requested_global_comments_limit = None
        if global_comments_transfer is not None:
            request_url, requested_global_comments_limit = global_comments_transfer
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if route.kind in {"multi_profile", "user_profile", "live"} and payloads:
                payloads.extend(
                    {"_fetch_error": f"Request timed out ({timeout:g}s limit)"}
                    for _ in route.requests[index:]
                )
                break
            return {"error": f"Request timed out ({timeout:g}s limit)"}
        if isinstance(request_url, RedditGraphQLRequest):
            # The profile leg: /user/<name>/about.json is refused to
            # logged-out clients, so it is the app's UserProfile read.
            if request_url.operation != "UserProfile" or route.username is None:
                return {"error": "Invalid Reddit GraphQL route."}
            result = await _fetch_user_about(
                route.username,
                session=session,
                queue=queue,
                deadline=deadline,
            )
        else:
            result = await fetch_reddit_json(
                request_url,
                session,
                queue,
                remaining,
                auth_required_on_403=route.kind == "moderators",
                account_private_on_403=(
                    route.kind == "user_listing"
                    and route.label in {"upvoted", "downvoted"}
                ),
                # Reddit retired gilded listings and answers them itself (400,
                # a 404, a structured 403 on /comments/gilded, or a redirect to
                # the profile); that answer is reported as it is, and its 403
                # must not hold every other Reddit read for five minutes.
                forbidden_is_answer="gilded" in (route.label or ""),
            )
        if result.get("auth_required"):
            return {"error": _MODERATOR_AUTH_REQUIRED}
        if "error" in result:
            if route.kind == "comment_listing" and (result.get("reddit_refused") or result.get("token_withheld")):
                return {"error": COMMENT_STREAM_REFUSED}
            if result.get("reddit_refused") and (hint := _refusal_hint(route)):
                return {"error": f"{result['error']} {hint}", "reddit_refused": True}
            if route.kind in {"multi_profile", "user_profile", "live"}:
                payloads.append({"_fetch_error": result["error"]})
                continue
            # Reddit retired post collections (2024); its collection API now
            # answers 500, and that answer is reported as it is.
            return result
        if (
            isinstance(result["data"], dict)
            and result["data"].get("_reddit_content_state")
        ):
            payloads.append(result["data"])
            continue
        schema_error = _payload_schema_error(
            route,
            index,
            result["data"],
        )
        if schema_error is not None:
            if (
                route.kind == "morechildren"
                and isinstance(result["data"], dict)
                and result["data"].get("success") is False
            ):
                return {
                    "error": "Reddit reported that comment expansion failed."
                }
            if route.kind in {"multi_profile", "user_profile", "live"}:
                payloads.append({"_fetch_error": schema_error})
                continue
            return {"error": schema_error}
        if (
            route.kind == "moderators"
            and not (
                isinstance(result["data"], dict)
                and result["data"].get("_reddit_content_state")
            )
            and not valid_moderator_roster(result["data"])
        ):
            return {
                "error": (
                    "Reddit moderator roster returned an invalid response."
                )
            }
        if (
            (route.label or "").endswith("randomrising")
            and (
                route.kind != "multi_profile"
                or index == 1
            )
        ):
            sliced_randomrising = _slice_randomrising_page(
                result["data"],
                route,
            )
            if sliced_randomrising is None:
                return {
                    "error": (
                        "Reddit returned an invalid random-rising page."
                    )
                }
            result = dict(result)
            result["data"] = sliced_randomrising
        if requested_global_comments_limit is not None:
            sliced = _slice_global_comments_page(
                result["data"],
                requested_global_comments_limit,
            )
            if sliced is None:
                return {
                    "error": (
                        "Reddit returned an invalid global comment page."
                    )
                }
            result = dict(result)
            result["data"] = sliced
        result = dict(result)
        if isinstance(request_url, str):
            result["data"] = _restore_reverse_listing_after(
                result["data"],
                request_url,
            )
        if route.kind == "moderators" and route.subreddit is not None:
            result = await _paginate_anonymous_moderators(
                result["data"],
                subreddit=route.subreddit,
                session=session,
                queue=queue,
                deadline=deadline,
            )
            if result.get("auth_required"):
                return {"error": _MODERATOR_AUTH_REQUIRED}
            if "error" in result:
                return result
            if not valid_moderator_roster(result["data"]):
                return {
                    "error": (
                        "Reddit moderator roster returned an invalid response."
                    )
                }
        payloads.append(result["data"])

        # A suspended account serves its `about` payload and then 403s every
        # other profile source. Those 403s read as challenges, so the remaining
        # legs burn the whole deadline and the caller gets a timeout instead of
        # the one fact Reddit did return. Stop here and say why the rest are
        # missing rather than spending the budget to learn nothing.
        if (
            route.kind == "user_profile"
            and index == 0
            and isinstance(result["data"], dict)
            # Strictly ``is True``: nothing validates this field's type, and any
            # truthy value (Reddit's own string "false" included) would skip
            # every remaining activity leg and answer with fabricated errors.
            and (result["data"].get("data") or {}).get("is_suspended") is True
        ):
            payloads.extend(
                {"_fetch_error": "account is suspended; Reddit serves no public activity"}
                for _ in route.requests[index + 1 :]
            )
            break

    content_states = [
        str(payload["_reddit_content_state"])
        for payload in payloads
        if isinstance(payload, dict) and payload.get("_reddit_content_state")
    ]
    if content_states and len(content_states) == len(payloads):
        return {
            "content": "# Reddit\n\n" + "\n\n".join(dict.fromkeys(content_states)),
            "content_type": "markdown",
            "url": route.canonical_url,
        }
    payloads = [
        {
            "_fetch_error": payload["_reddit_content_state"],
            "_content_state": True,
        }
        if isinstance(payload, dict) and payload.get("_reddit_content_state")
        else payload
        for payload in payloads
    ]

    if (
        route.kind == "multi_profile"
        and len(payloads) >= 2
        and not (
            isinstance(payloads[0], dict)
            and payloads[0].get("_fetch_error")
        )
        and not (
            isinstance(payloads[1], dict)
            and payloads[1].get("_fetch_error")
        )
    ):
        scope_error = _multi_feed_scope_error(payloads[0], payloads[1])
        if scope_error is not None:
            return {"error": scope_error}

    if route.kind == "related" and payloads:
        source = payloads[0]
        source_children = (
            (source.get("data") or {}).get("children") or []
            if isinstance(source, dict)
            else []
        )
        source_data = (
            source_children[0].get("data") or {}
            if source_children and isinstance(source_children[0], dict)
            else {}
        )
        post_id = str(source_data.get("id") or "")
        subreddit = str(source_data.get("subreddit") or "")
        if not (
            re.fullmatch(r"[A-Za-z0-9]{2,16}", post_id)
            and re.fullmatch(r"[A-Za-z0-9_]{1,21}", subreddit)
        ):
            payloads.append(
                {
                    "_fetch_error": (
                        "Reddit did not return the source post needed to "
                        "resolve related posts."
                    )
                }
            )
        else:
            partial_url = (
                "https://www.reddit.com/svc/shreddit/pdp-right-rail/related/"
                f"{quote(subreddit, safe='')}/t3_{quote(post_id, safe='')}"
                "?render-mode=partial&"
                + urlencode({"referer": route.canonical_url})
            )
            partial = await _fetch_reddit_html(
                partial_url,
                session,
                queue,
                deadline,
                accept="text/html, application/xhtml+xml",
            )
            if "error" in partial:
                payloads.append({"_fetch_error": partial["error"]})
            else:
                query = parse_qs(
                    urlparse(route.canonical_url).query,
                    keep_blank_values=True,
                )
                raw_limit = (query.get("limit") or [""])[0]
                requested_limit = (
                    int(raw_limit)
                    if raw_limit.isdigit() and int(raw_limit) > 0
                    else None
                )
                transfer_limit = max(5, min(500, max_tokens // 100))
                if requested_limit is not None:
                    transfer_limit = min(transfer_limit, requested_limit)
                related_listing = parse_reddit_related_html(
                    partial["html"],
                    transfer_limit,
                )
                if not related_listing.get("_related_partial_valid"):
                    payloads.append(
                        {
                            "_fetch_error": (
                                "Reddit returned an invalid New Reddit "
                                "related-post partial."
                            )
                        }
                    )
                elif not _is_listing_payload(
                    related_listing,
                    allowed_kinds=frozenset({"t3"}),
                ):
                    payloads.append(
                        {
                            "_fetch_error": (
                                "Reddit returned malformed related-post "
                                "cards."
                            )
                        }
                    )
                else:
                    invalid_count = related_listing.get(
                        "_related_partial_invalid_count",
                    )
                    if isinstance(invalid_count, int):
                        _add_related_notice(
                            related_listing,
                            invalid_count,
                            "New Reddit returned malformed related-post cards",
                        )
                    payloads.append(
                        await _enrich_related_listing(
                            related_listing,
                            session=session,
                            queue=queue,
                            deadline=deadline,
                        )
                    )

    if route.kind == "collection" and payloads and isinstance(payloads[0], dict):
        if not isinstance(payloads[0].get("link_ids"), list):
            return {
                "error": (
                    "Reddit collection is unavailable: metadata returned an "
                    "invalid link_ids value."
                )
            }
        link_ids = payloads[0]["link_ids"]
        for batch_start in range(0, len(link_ids), 100):
            batch = link_ids[batch_start : batch_start + 100]
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "error": (
                        "Reddit collection is unavailable: current post "
                        f"hydration timed out ({timeout:g}s limit)."
                    )
                }
            if not all(
                isinstance(value, str) and _POST_FULLNAME.fullmatch(value)
                for value in batch
            ):
                return {
                    "error": (
                        "Reddit collection is unavailable: metadata returned an "
                        "invalid post ID."
                    )
                }
            result = await _fetch_post_listing(batch, session, queue, remaining)
            if "error" in result:
                detail = _bounded_related_detail(result["error"])
                return {
                    "error": (
                        "Reddit collection is unavailable: current post "
                        f"hydration failed ({detail})"
                    )
                }
            elif not _is_listing_payload(
                result["data"],
                allowed_kinds=frozenset({"t3"}),
            ):
                return {
                    "error": (
                        "Reddit collection is unavailable: current post "
                        "hydration returned an invalid response."
                    )
                }
            else:
                listing = result["data"]
                children = listing["data"]["children"]
                children_by_fullname: dict[str, dict] = {}
                for child in children:
                    child_data = child["data"]
                    fullname = child_data.get("name")
                    if not isinstance(fullname, str):
                        fullname = f"t3_{child_data['id']}"
                    if (
                        fullname not in batch
                        or fullname in children_by_fullname
                    ):
                        return {
                            "error": (
                                "Reddit collection is unavailable: current "
                                "post hydration substituted or duplicated "
                                "a collection post ID."
                            )
                        }
                    children_by_fullname[fullname] = child
                if set(children_by_fullname) != set(batch):
                    return {
                        "error": (
                            "Reddit collection is unavailable: current post "
                            "hydration omitted a collection post ID."
                        )
                    }
                ordered_listing = dict(listing)
                ordered_data = dict(listing["data"])
                ordered_data["children"] = [
                    children_by_fullname[fullname] for fullname in batch
                ]
                ordered_listing["data"] = ordered_data
                payloads.append(ordered_listing)

    if route.kind == "user_directory" and payloads:
        hydrated = await _hydrate_user_directory(
            payloads[0],
            session=session,
            queue=queue,
            deadline=deadline,
        )
        if "error" in hydrated:
            return hydrated
        payloads[0] = hydrated["data"]

    independent_kinds = {"multi_profile", "user_profile", "live"}
    if route.kind in independent_kinds and payloads and all(
        isinstance(payload, dict)
        and payload.get("_fetch_error")
        and not payload.get("_content_state")
        for payload in payloads
    ):
        errors = list(
            dict.fromkeys(str(payload["_fetch_error"]) for payload in payloads)
        )
        return {"error": "All Reddit data sources were unavailable: " + "; ".join(errors)}

    content = render_reddit_route(
        route,
        payloads,
        max_tokens=max_tokens,
        chars_per_token=chars_per_token,
    )
    return {
        "content": content,
        "content_type": "markdown",
        "url": route.canonical_url,
    }
