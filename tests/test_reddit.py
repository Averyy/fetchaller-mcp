"""New Reddit anonymous JSON routing, rendering, and tool parity.

Every answer Reddit gives in these tests is a recording from 2026-12-10
(``Recorded``, ``tests/fixtures/reddit``): r/homelab's top listing, an
r/homelab thread and its continuation, an r/Python post search and new feed,
r/Python's wiki page, page tree and revision history, two profiles, a missing
community's redirect and a banned one's answer. Everything else is a
status-only answer, a wafer exception, or a hand-built hostile input
(malformed, substituted, off-origin or injected) that a defence must refuse.
"""

from __future__ import annotations

import base64
import json
import time
from html import escape
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, quote, urlencode, urlparse

import pytest
import wafer

from fetchaller.config import Config
from fetchaller.content.reddit import (
    RedditRoute,
    canonicalize_reddit_links,
    format_reddit_post,
    parse_reddit_related_html,
    parse_reddit_wiki_page_html,
    parse_reddit_wiki_pages_html,
    parse_reddit_wiki_revisions,
    render_reddit_route,
    route_reddit_url,
    valid_wiki_revision_cursor,
)
from fetchaller.content.reddit_graphql import RedditGraphQLRequest
from fetchaller.tools.browse_reddit import (
    REDDIT_REFUSED_MESSAGE,
    _get_session,
    _instrument_reddit_session,
    _reddit_json_transport_url,
    _validated_reddit_json_url,
    browse_reddit,
    close_session,
    fetch_reddit_json,
    format_reddit_http_error,
    reddit_session_audit,
)
from fetchaller.tools.reddit_fetch import (
    _hydrate_user_directory,
    _payload_schema_error,
    fetch_mapped_reddit,
)
from fetchaller.tools.search_reddit import search_reddit

_FIXTURES = Path(__file__).parent / "fixtures" / "reddit"
# The recorded wiki POST carried the anonymous session's CSRF token. Its
# fixture holds this placeholder instead, and the test session hands it back.
RECORDED_CSRF = "0" * 32


class Recorded:
    """A Reddit answer recorded live on 2026-12-10 (``tests/fixtures/reddit``;
    the ten-post ``/new`` feed, the missing wiki page and the two
    ``PostsByIds`` reads -- homelab/worldnews, and one naming a post that never
    existed -- on 2026-12-11, the r/macapps search on 2026-12-19, the two
    every-word searches on 2026-12-25; each meta file names its date).

    Bodies are as Reddit sent them, but for per-request ids, which are
    blanked: GraphQL's ``traceID``, a search's conversation id, and in the HTML
    documents (also trimmed of script and style bodies) the anonymous session's
    ids, render ids, CSP nonces, ad impression tokens and IP-derived country. A
    session replaying one checks that fetchaller asked exactly the recorded
    request, so no answer is served for another request.
    """

    def __init__(self, name: str):
        meta = json.loads((_FIXTURES / f"{name}.meta.json").read_text())
        self.name = name
        self.request = meta["request"]
        self.status_code = meta["status"]
        self.headers = dict(meta["headers"])
        self.url = meta["url"]
        self.emulation = meta["emulation"]
        self.text = (_FIXTURES / meta["body_file"]).read_text()

    def json(self):
        return json.loads(self.text)

    def check(self, method: str, url: str, kwargs: dict) -> None:
        assert (method, url) == (self.request["method"], self.request["url"]), self.name
        assert kwargs.get("json") == self.request["json"], self.name


def _comments_variables(route) -> dict:
    """The PostComments variables of a thread route (its last request)."""

    request = route.requests[-1]
    assert isinstance(request, RedditGraphQLRequest)
    assert request.operation == "PostComments"
    return request.variables


def _post(**overrides) -> dict:
    data = {
        "id": "post1",
        "title": "A compact Reddit post",
        "subreddit": "Python",
        "subreddit_name_prefixed": "r/Python",
        "author": "alice",
        "score": 123,
        "upvote_ratio": 0.96,
        "num_comments": 4,
        "created_utc": 1_700_000_000,
        "selftext": "Paragraph.\n\n- item\n\n```python\nprint('kept')\n```",
        "is_self": True,
        "permalink": "/r/Python/comments/post1/a_compact_reddit_post/",
        "url": "https://www.reddit.com/r/Python/comments/post1/a_compact_reddit_post/",
    }
    data.update(overrides)
    return {"kind": "t3", "data": data}


def _transport_url(url: str) -> str:
    transformed = _reddit_json_transport_url(url)
    assert transformed is not None
    return transformed


def _comment(comment_id: str, body: str, *, replies: list[dict] | None = None, **overrides) -> dict:
    data = {
        "id": comment_id,
        "author": "bob",
        "score": 9,
        "created_utc": 1_700_000_100,
        "body": body,
        "body_html": f'<div class="md"><p>{escape(body)}</p></div>',
        "replies": {"kind": "Listing", "data": {"children": replies or []}} if replies is not None else "",
    }
    data.update(overrides)
    return {"kind": "t1", "data": data}


def _thread(post: dict, comments: list[dict]) -> list[dict]:
    return [
        {"kind": "Listing", "data": {"children": [post]}},
        {"kind": "Listing", "data": {"children": comments}},
    ]


def _gql_post(
    post_id: str,
    title: str,
    *,
    author: str = "alice",
    subreddit: str = "Python",
    **overrides,
) -> dict:
    """A ``PostsByIds`` post node with the fields a listing card renders."""

    node = {
        "__typename": "SubredditPost",
        "id": f"t3_{post_id}",
        "postTitle": title,
        "authorInfo": {"__typename": "Redditor", "name": author},
        "createdAt": "2023-11-14T22:13:20.000000+0000",
        "editedAt": None,
        "score": 10,
        "upvoteRatio": 0.9,
        "commentCount": 2,
        "permalink": f"/r/{subreddit}/comments/{post_id}/title/",
        "subreddit": {"name": subreddit},
        "isSelfPost": True,
        "url": f"https://www.reddit.com/r/{subreddit}/comments/{post_id}/title/",
        "content": {"markdown": "Body"},
        "flair": None,
        "authorFlair": None,
        "awardings": [],
        "gallery": None,
        "media": None,
    }
    node.update(overrides)
    return node


def _search_answer(
    nodes: list[dict],
    *,
    end_cursor: object = None,
    has_next: bool = False,
    applied: list[tuple[str, str]] | None = None,
) -> dict:
    """A ``SearchPosts`` answer (search.general.posts)."""

    return {
        "data": {
            "search": {
                "general": {
                    "posts": {
                        "edges": [{"node": node} for node in nodes],
                        "pageInfo": {
                            "__typename": "PageInfo",
                            "hasNextPage": has_next,
                            "endCursor": end_cursor,
                        },
                        "feedMetadata": {
                            "appliedFilters": {
                                "edges": [
                                    {"node": {"key": key, "value": value}}
                                    for key, value in (applied or [])
                                ]
                            }
                        },
                    }
                }
            }
        }
    }


def _gql_profile(
    name: str,
    *,
    posts: int | float = 1,
    comments: int | float = 2,
    created: str | None = "2023-11-14T22:13:20.000000+0000",
    **overrides,
) -> dict:
    """A ``UserProfile`` answer (redditorInfoByName)."""

    info = {
        "__typename": "Redditor",
        "id": "t2_abc12",
        "name": name,
        "karma": {"fromPosts": posts, "fromComments": comments, "total": posts + comments},
        "isEmployee": False,
        "contributionStats": {"postCount": 3, "commentCount": 4},
        "profile": (
            {
                "createdAt": created,
                "title": f"{name} profile",
                "publicDescriptionText": "About me",
                "isNsfw": False,
                "styles": {
                    "legacyIcon": {"url": "https://styles.redditmedia.com/i.png"}
                },
            }
            if created is not None
            else None
        ),
        "profileInfo": {"__typename": "Profile"} if created is not None else None,
        "snoovatarIcon": None,
    }
    info.update(overrides)
    return {"data": {"redditorInfoByName": info}}


def _moderator_route() -> RedditRoute:
    return RedditRoute(
        "https://www.reddit.com/r/Python/about/moderators/",
        "moderators",
        (
            "https://www.reddit.com/r/Python/about/moderators.json?"
            "limit=500&raw_json=1",
        ),
        subreddit="Python",
    )


def _moderators_payload() -> dict:
    return {
        "kind": "UserList",
        "data": {
            "children": [
                {
                    "name": "exact_mod",
                    "mod_permissions": ["posts", "wiki"],
                    "date": 1_700_000_000,
                }
            ]
        },
    }


class TestRedditRouting:
    @pytest.mark.parametrize(
        ("url", "request_path"),
        [
            (
                # /r/all is refused to logged-out clients; /rising is served.
                "https://www.reddit.com/randomrising/",
                "/rising.json",
            ),
            (
                "https://www.reddit.com/r/Python/randomrising/",
                "/r/Python/rising.json",
            ),
        ],
    )
    def test_randomrising_uses_live_rising_source_with_distinct_scope(
        self,
        url,
        request_path,
    ):
        route = route_reddit_url(url)

        assert route is not None
        assert route.kind == "listing"
        assert route.label == "randomrising"
        assert urlparse(route.requests[0]).path == request_path
        assert parse_qs(urlparse(route.requests[0]).query)["limit"] == ["100"]

    def test_thread_and_comment_permalink_preserve_context(self):
        route = route_reddit_url(
            "https://old.reddit.com/r/Python/comments/abc123/title/def456/"
            "?context=5&sort=new&utm_source=test",
            max_tokens=800,
        )

        assert route is not None
        assert route.kind == "thread"
        assert route.canonical_url.startswith("https://www.reddit.com/")
        assert route.selected_comment_id == "def456"
        # The post is read over /by_id (still served); the thread JSON is
        # refused to logged-out clients, so comments are a focused
        # PostComments read with the permalink's context as its parent count.
        assert route.requests[0] == (
            "https://www.reddit.com/by_id/t3_abc123.json?raw_json=1"
        )
        assert _comments_variables(route) == {
            "id": "t3_abc123",
            "sortType": "NEW",
            "count": 8,
            "maxDepth": 1,
            "focusedCommentContext": {
                "commentId": "t1_def456",
                "isFocusedThreadOnly": True,
            },
            "numParents": 5,
            "includeConsistencyToken": False,
            "includePremiumAvatarTreatment": False,
        }
        assert "utm_source" not in str(route.requests)

    def test_thread_without_subreddit_maps_to_by_id_and_post_comments(self):
        route = route_reddit_url("https://reddit.com/comments/abc123/")

        assert route is not None
        assert route.kind == "thread"
        assert urlparse(route.requests[0]).path == "/by_id/t3_abc123.json"
        assert _comments_variables(route)["id"] == "t3_abc123"
        assert "focusedCommentContext" not in _comments_variables(route)

    def test_percent_encoded_safe_path_parts_are_decoded_once(self):
        route = route_reddit_url("https://www.reddit.com/r/%50ython/wiki/getting%2Dstarted/")

        assert route is not None
        # A wiki page is its server-rendered New Reddit document (the JSON
        # is refused to logged-out clients).
        assert route.requests == (
            "https://www.reddit.com/r/Python/wiki/getting-started/",
        )

    def test_post_search_is_the_app_graphql_read(self):
        """REST /search.json is refused logged out (2026-11-22), so a post
        search is SearchPosts, scoped by subreddit_names."""

        def variables(url):
            route = route_reddit_url(url)
            assert route is not None and route.kind == "search", url
            assert len(route.requests) == 1, url
            request = route.requests[0]
            assert isinstance(request, RedditGraphQLRequest), url
            assert request.operation == "SearchPosts"
            return request.variables

        def scope(values):
            return [
                entry["value"]
                for entry in values["filters"]
                if entry["key"] == "subreddit_names"
            ]

        subreddit = variables(
            "https://www.reddit.com/r/Python/search/?q=asyncio&sort=new&t=week&limit=5"
        )
        assert subreddit["query"] == "asyncio"
        assert subreddit["productSurface"] == "android"
        assert subreddit["sort"] == "NEW"
        assert subreddit["pageSize"] == 5
        assert {"key": "time_range", "value": "week"} in subreddit["filters"]
        assert {"key": "nsfw", "value": "0"} in subreddit["filters"]
        assert scope(subreddit) == ["Python"]
        assert "afterCursor" not in subreddit

        sitewide = variables("https://www.reddit.com/search/?q=asyncio")
        assert sitewide["sort"] == "RELEVANCE"
        assert {"key": "time_range", "value": "all"} in sitewide["filters"]
        assert scope(sitewide) == []
        assert scope(variables(
            "https://www.reddit.com/r/Python/search/?q=x&restrict_sr=false"
        )) == []
        assert scope(variables("https://www.reddit.com/r/all/search/?q=x")) == []
        assert scope(variables(
            "https://www.reddit.com/r/Python+learnpython/search/?q=x"
        )) == ["Python,learnpython"]

        # The cursor is SearchPosts' own opaque base64; a REST fullname or
        # anything else is not sent.
        assert variables(
            "https://www.reddit.com/search/?q=x&after=OQ%3D%3D"
        )["afterCursor"] == "OQ=="
        assert "afterCursor" not in variables(
            "https://www.reddit.com/search/?q=x&after=t3_abc123"
        )
        assert "afterCursor" not in variables(
            "https://www.reddit.com/search/?q=x&after=%7Bevil%7D"
        )

        # SearchPosts cannot exclude a community, and needs a query.
        for url in (
            "https://www.reddit.com/r/all-Python/search/?q=x",
            "https://www.reddit.com/search/?q=",
            "https://www.reddit.com/search/",
        ):
            route = route_reddit_url(url)
            assert route is not None and route.kind == "html_fallback", url

    def test_community_and_account_search_use_the_directory_searches(self):
        communities = route_reddit_url(
            "https://www.reddit.com/search/?q=python&type=sr&sort=relevance&after=t5_abc"
        )
        accounts = route_reddit_url("https://www.reddit.com/search/?q=python&type=user")
        mixed = route_reddit_url(
            "https://www.reddit.com/search/?q=python&type=link,sr,user&after=t5_abc"
        )

        assert communities is not None and communities.kind == "search"
        assert [urlparse(value).path for value in communities.requests] == [
            "/subreddits/search.json"
        ]
        assert parse_qs(urlparse(communities.requests[0]).query)["after"] == ["t5_abc"]
        assert accounts is not None
        assert [urlparse(value).path for value in accounts.requests] == [
            "/users/search.json"
        ]
        assert mixed is not None and len(mixed.requests) == 3
        assert mixed.requests[0].operation == "SearchPosts"
        assert [urlparse(value).path for value in mixed.requests[1:]] == [
            "/subreddits/search.json",
            "/users/search.json",
        ]
        # Kinds read separately cannot share one cursor.
        assert all(
            "after" not in parse_qs(urlparse(value).query) for value in mixed.requests[1:]
        )
        assert "afterCursor" not in mixed.requests[0].variables

    def test_public_url_matrix(self):
        cases = {
            "https://www.reddit.com/r/Python/": ("listing", "/r/Python/hot.json"),
            "https://www.reddit.com/r/Python/top/?t=week": ("listing", "/r/Python/top.json"),
            "https://www.reddit.com/r/Python/comments/": ("comment_listing", "/r/Python/comments.json"),
            "https://www.reddit.com/user/spez/overview/": ("user_listing", "/user/spez/overview.json"),
            "https://www.reddit.com/user/spez/submitted/": ("user_listing", "/user/spez/submitted.json"),
            "https://www.reddit.com/u/spez/comments/": ("user_listing", "/user/spez/comments.json"),
            "https://www.reddit.com/r/Python/about/": ("subreddit_about", "/r/Python/about.json"),
            "https://www.reddit.com/r/Python/about/rules/": ("rules", "/r/Python/about/rules.json"),
            "https://www.reddit.com/r/redditdev/wiki/oauth2/": ("wiki", "/r/redditdev/wiki/oauth2/"),
            "https://www.reddit.com/r/redditdev/wiki/": ("wiki", "/r/redditdev/wiki/index/"),
            "https://www.reddit.com/domain/github.com/": (
                "domain_listing",
                "/domain/github.com/hot.json",
            ),
            "https://www.reddit.com/domain/i.redd.it/top/?t=week": (
                "domain_listing",
                "/domain/i.redd.it/top.json",
            ),
        }

        for url, (kind, path) in cases.items():
            route = route_reddit_url(url)
            assert route is not None, url
            assert route.kind == kind, url
            assert urlparse(route.requests[0]).path == path, url

        domain_top = route_reddit_url("https://www.reddit.com/domain/i.redd.it/top/?t=week")
        assert domain_top is not None
        assert parse_qs(urlparse(domain_top.requests[0]).query)["t"] == ["week"]

    def test_invalid_domain_listing_falls_back_without_unsafe_mapping(self):
        route = route_reddit_url("https://www.reddit.com/domain/not_a_domain/")

        assert route is not None
        assert route.kind == "html_fallback"
        assert route.requests == ()

    def test_profile_root_uses_graphql_profile_and_bounded_overview(self):
        route = route_reddit_url("https://www.reddit.com/user/spez/?after=t3_abc")
        about = route_reddit_url("https://www.reddit.com/user/spez/about/")

        assert route is not None and about is not None
        assert route.kind == "user_profile"
        assert about.kind == "user_about"
        profile = RedditGraphQLRequest(
            "UserProfile",
            '{"includePremiumAvatarTreatment":false,"name":"spez"}',
        )
        assert about.requests == (profile,)
        assert route.requests == (
            profile,
            "https://www.reddit.com/user/spez/overview.json?limit=250&raw_json=1&after=t3_abc",
            "https://www.reddit.com/user/spez/trophies.json?raw_json=1",
            "https://www.reddit.com/api/multi/user/spez.json?raw_json=1",
            "https://www.reddit.com/user/spez/moderated_subreddits.json?raw_json=1",
        )

    def test_invalid_sorts_cursors_and_tracking_are_discarded(self):
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/top/?t=decade&after=evil&before=t3_good"
            "&limit=999&utm_campaign=x"
        )

        assert route is not None
        params = parse_qs(urlparse(route.requests[0]).query)
        assert params == {
            "limit": ["250"],
            "raw_json": ["1"],
            "before": ["t3_good"],
        }

    def test_transfer_bounds_scale_to_the_public_thread_baseline(self):
        small = route_reddit_url(
            "https://www.reddit.com/comments/abc123/",
            max_tokens=800,
        )
        large = route_reddit_url(
            "https://www.reddit.com/comments/abc123/",
            max_tokens=250_000,
        )

        assert small is not None and large is not None
        assert _comments_variables(small)["count"] == 8
        assert _comments_variables(large)["count"] == 500
        assert _comments_variables(large)["maxDepth"] == 10

    def test_lower_public_limits_depth_and_show_all_are_preserved(self):
        listing = route_reddit_url(
            "https://www.reddit.com/r/Python/top/"
            "?limit=7&show=all&t=week"
        )
        thread = route_reddit_url(
            "https://www.reddit.com/comments/abc123/"
            "?limit=6&depth=2"
        )
        wiki = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/revisions/"
            "?limit=4&show=all"
        )
        live = route_reddit_url(
            "https://www.reddit.com/live/abc123/?limit=3&show=all"
        )

        assert (
            listing is not None
            and thread is not None
            and wiki is not None
            and live is not None
        )
        assert parse_qs(urlparse(listing.requests[0]).query) == {
            "limit": ["7"],
            "raw_json": ["1"],
            "show": ["all"],
            "t": ["week"],
        }
        assert _comments_variables(thread)["count"] == 6
        assert _comments_variables(thread)["maxDepth"] == 2
        wiki_params = parse_qs(urlparse(wiki.requests[0]).query)
        assert wiki_params["limit"] == ["4"]
        assert wiki_params["show"] == ["all"]
        live_params = parse_qs(urlparse(live.requests[1]).query)
        assert live_params["limit"] == ["3"]
        assert live_params["show"] == ["all"]

    def test_public_query_controls_that_change_results_are_preserved(self):
        search_query_id = "8d253a42-57c7-11f1-b49a-ae675b7b52c3"
        hot = route_reddit_url(
            "https://www.reddit.com/hot/?g=CA&limit=4&sr_detail=true"
        )
        search = route_reddit_url(
            "https://www.reddit.com/r/Python/search/"
            "?q=asyncio&restrict_sr=false&category=dev"
            "&include_facets=true&type=link,user&sr_detail=false"
        )
        activity = route_reddit_url(
            "https://www.reddit.com/user/alice/gilded/"
            "?show=given&context=2"
        )
        directory = route_reddit_url(
            "https://www.reddit.com/subreddits/search/"
            "?q=python&sort=activity&show_users=true&typeahead_active=false"
            f"&search_query_id={search_query_id}&sr_detail=true"
        )

        assert (
            hot is not None
            and search is not None
            and activity is not None
            and directory is not None
        )
        assert parse_qs(urlparse(hot.requests[0]).query)["g"] == ["CA"]
        assert parse_qs(urlparse(hot.requests[0]).query)["sr_detail"] == ["true"]
        # Post search is SearchPosts (REST /search.json is refused logged
        # out): restrict_sr=false leaves it sitewide, and type=link,user is
        # one read per kind. REST's category/include_facets/sr_detail have no
        # SearchPosts variable and are not sent.
        posts, accounts = search.requests
        assert posts.operation == "SearchPosts"
        assert posts.variables["query"] == "asyncio"
        assert all(entry["key"] != "subreddit_names" for entry in posts.variables["filters"])
        assert urlparse(accounts).path == "/users/search.json"
        assert parse_qs(urlparse(accounts).query)["q"] == ["asyncio"]
        activity_params = parse_qs(urlparse(activity.requests[0]).query)
        assert activity_params["show"] == ["given"]
        assert activity_params["context"] == ["2"]
        directory_params = parse_qs(urlparse(directory.requests[0]).query)
        assert directory_params["q"] == ["python"]
        assert directory_params["sort"] == ["activity"]
        assert directory_params["show_users"] == ["true"]
        assert directory_params["typeahead_active"] == ["false"]
        assert directory_params["search_query_id"] == [search_query_id]
        assert directory_params["sr_detail"] == ["true"]

    def test_overlong_search_query_never_turns_into_an_unrelated_listing(self):
        route = route_reddit_url(
            "https://www.reddit.com/search/?q=" + "x" * 513
        )

        assert route is not None
        assert route.kind == "html_fallback"
        assert not route.requests

    def test_thread_truncate_is_bounded_and_rest_display_toggles_are_not_sent(self):
        route = route_reddit_url(
            "https://www.reddit.com/comments/abc123/"
            "?threaded=false&showmore=true&showmedia=false"
            "&showtitle=false&showedits=true&truncate=999"
        )

        assert route is not None
        variables = _comments_variables(route)
        assert variables["truncate"] == 50
        # REST's display toggles have no PostComments variable.
        for name in ("threaded", "showmore", "showmedia", "showtitle", "showedits"):
            assert name not in variables
        assert route.requests[0] == (
            "https://www.reddit.com/by_id/t3_abc123.json?raw_json=1"
        )

    def test_limits_cannot_expand_the_budget_derived_transfer_bound(self):
        listing = route_reddit_url(
            "https://www.reddit.com/r/Python/?limit=999",
            max_tokens=800,
        )
        thread = route_reddit_url(
            "https://www.reddit.com/comments/abc123/?limit=999&depth=999",
            max_tokens=800,
        )

        assert listing is not None and thread is not None
        assert parse_qs(urlparse(listing.requests[0]).query)["limit"] == ["8"]
        assert _comments_variables(thread)["count"] == 8
        assert _comments_variables(thread)["maxDepth"] == 1

    def test_thread_comment_query_preserves_selected_comment_context(self):
        route = route_reddit_url(
            "https://www.reddit.com/comments/abc123/"
            "?comment=def456&context=7"
        )

        assert route is not None
        assert route.selected_comment_id == "def456"
        variables = _comments_variables(route)
        assert variables["sortType"] == "CONFIDENCE"
        assert variables["count"] == 250
        assert variables["maxDepth"] == 10
        assert variables["focusedCommentContext"] == {
            "commentId": "t1_def456",
            "isFocusedThreadOnly": True,
        }
        assert variables["numParents"] == 7

    def test_thread_like_routes_preserve_lower_caller_scope(self):
        route = route_reddit_url(
            "https://www.reddit.com/gallery/abc123?limit=2&depth=1&sort=new"
        )

        assert route is not None
        variables = _comments_variables(route)
        assert variables["count"] == 2
        assert variables["maxDepth"] == 1
        assert variables["sortType"] == "NEW"

    def test_sticky_route_resolves_the_pin_before_reading_the_thread(self):
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/about/sticky/"
            "?limit=2&depth=1&sort=new&num=2"
        )

        assert route is not None
        assert route.kind == "thread"
        assert route.label == "sticky"
        # Only the redirect is read here; the caller's scope is applied to the
        # thread it names (see the fetch test).
        assert route.requests == (
            "https://www.reddit.com/r/Python/about/sticky.json?num=2&raw_json=1",
        )

    def test_thread_after_cursor_reads_only_the_next_comment_page(self):
        cursor = "commenttree:6d35350d,::0:ex:,Wcv:u\\:$%]d3r|$q"
        route = route_reddit_url(
            "https://www.reddit.com/comments/abc123/?"
            + urlencode({"after": cursor, "sort": "top"})
        )
        bad = route_reddit_url(
            "https://www.reddit.com/comments/abc123/?after=%0Abad"
        )

        assert route is not None and bad is not None
        assert len(route.requests) == 1
        variables = _comments_variables(route)
        assert variables["after"] == cursor
        assert variables["sortType"] == "TOP"
        assert "after" not in _comments_variables(bad)
        assert len(bad.requests) == 2

    def test_profile_sorts_and_vote_histories_match_public_routes(self):
        for sort in ("hot", "new", "top", "controversial"):
            route = route_reddit_url(
                f"https://www.reddit.com/user/alice/overview/?sort={sort}"
            )
            assert route is not None
            assert parse_qs(urlparse(route.requests[0]).query)["sort"] == [sort]
        for invalid in ("best", "rising", "randomrising"):
            route = route_reddit_url(
                f"https://www.reddit.com/user/alice/overview/?sort={invalid}"
            )
            assert route is not None
            assert "sort" not in parse_qs(urlparse(route.requests[0]).query)
        for activity in ("upvoted", "downvoted"):
            route = route_reddit_url(
                f"https://www.reddit.com/user/alice/{activity}/"
            )
            assert route is not None
            assert route.kind == "user_listing"
            assert urlparse(route.requests[0]).path.endswith(f"/{activity}.json")

    def test_search_type_directory_sort_and_wiki_count_are_preserved(self):
        search = route_reddit_url(
            "https://www.reddit.com/search/?q=python&type=sr,user,link"
        )
        directory = route_reddit_url(
            "https://www.reddit.com/subreddits/search/?q=python&sort=activity"
        )
        wiki = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/revisions/page/"
            "?after=WikiRevision_8d253a42-57c7-11f1-b49a-ae675b7b52c3&count=40"
        )

        assert search is not None and directory is not None and wiki is not None
        # One read per kind, in the order the URL names them.
        communities, accounts, posts = search.requests
        assert urlparse(communities).path == "/subreddits/search.json"
        assert urlparse(accounts).path == "/users/search.json"
        assert posts.operation == "SearchPosts"
        assert parse_qs(urlparse(directory.requests[0]).query)["sort"] == [
            "activity"
        ]
        # A page's history is WikiPageRevisionsV2 after its HTML page; the
        # cursor stays on the canonical URL for the fetcher to carry.
        assert wiki.requests == ("https://www.reddit.com/r/Python/wiki/revisions/page/",)
        assert parse_qs(urlparse(wiki.canonical_url).query)["count"] == ["40"]

    def test_by_id_accepts_comments_posts_and_mixed_validated_fullnames(self):
        valid = route_reddit_url(
            "https://www.reddit.com/by_id/t3_ab%20t1_cd,t3_ef/"
        )
        invalid = route_reddit_url("https://www.reddit.com/by_id/t1_ab,t2_cd/")

        assert valid is not None
        assert valid.kind == "listing"
        # /api/info is refused to logged-out clients: comments are one
        # GraphQL batch, posts one /by_id read.
        assert valid.requests == (
            RedditGraphQLRequest(
                "LiveCommentsByIds",
                '{"ids":["t1_cd"],"includePremiumAvatarTreatment":false}',
            ),
            # /by_id refuses a list of posts to logged-out clients.
            RedditGraphQLRequest("PostsByIds", '{"ids":["t3_ab","t3_ef"]}'),
        )
        assert valid.label == "items by ID"
        assert invalid is not None and invalid.kind == "html_fallback"

    def test_morechildren_continuation_maps_to_bounded_anonymous_get(self):
        route = route_reddit_url(
            "https://www.reddit.com/api/morechildren?"
            "link_id=t3_abc123&children=def456,ghi789&sort=top&depth=4"
            "&id=more123&limit_children=false",
            max_tokens=1000,
        )

        assert route is not None
        assert route.kind == "morechildren"
        # /api/morechildren is refused to logged-out clients; the named
        # comments are read as one GraphQL batch.
        assert route.requests == (
            RedditGraphQLRequest(
                "LiveCommentsByIds",
                '{"ids":["t1_def456","t1_ghi789"],'
                '"includePremiumAvatarTreatment":false}',
            ),
        )

    def test_explicit_json_and_unmapped_routes_stay_distinct(self):
        explicit = route_reddit_url("https://www.reddit.com/r/Python/hot.json?limit=1")
        fallback = route_reddit_url("https://www.reddit.com/settings/privacy/")

        assert explicit is not None and explicit.is_explicit_json and not explicit.requests
        assert fallback is not None and fallback.kind == "html_fallback" and not fallback.requests

    @pytest.mark.parametrize(
        ("url", "kind", "path"),
        [
            ("https://www.reddit.com/gallery/abc123", "thread", "/by_id/t3_abc123.json"),
            (
                "https://www.reddit.com/subreddits/popular/",
                "subreddit_directory",
                "/subreddits/popular.json",
            ),
            (
                "https://www.reddit.com/users/search/?q=alice",
                "user_directory",
                "/users/search.json",
            ),
            (
                "https://www.reddit.com/subreddits/search/?q=python",
                "subreddit_directory",
                "/subreddits/search.json",
            ),
            ("https://www.reddit.com/reddits/", "subreddit_directory", "/subreddits/popular.json"),
            ("https://www.reddit.com/r/Python/gilded/", "comment_listing", "/r/Python/gilded.json"),
            (
                "https://www.reddit.com/r/Python/about/moderators/",
                "moderators",
                "/r/Python/about/moderators.json",
            ),
            (
                "https://www.reddit.com/user/alice/m/public/top/?t=year",
                "multi_profile",
                "/api/multi/user/alice/m/public.json",
            ),
            ("https://www.reddit.com/duplicates/abc123/", "duplicates", "/by_id/t3_abc123.json"),
            (
                "https://www.reddit.com/r/Python/duplicates/abc123/title/",
                "duplicates",
                "/by_id/t3_abc123.json",
            ),
            ("https://www.reddit.com/related/abc123/", "related", "/by_id/t3_abc123.json"),
            (
                # One post stays on /by_id; a list is PostsByIds (see below).
                "https://www.reddit.com/by_id/t3_ab/",
                "listing",
                "/by_id/t3_ab.json",
            ),
            (
                "https://www.reddit.com/r/Python/wiki/pages/",
                "wiki_pages",
                "/r/Python/wiki/pages/",
            ),
            (
                "https://www.reddit.com/r/Python/wiki/revisions/page/",
                "wiki_revisions",
                "/r/Python/wiki/revisions/page/",
            ),
            (
                "https://www.reddit.com/r/Python/wiki/discussions/page/",
                "wiki_discussions",
                "/r/Python/wiki/discussions/page.json",
            ),
            (
                "https://www.reddit.com/live/abc123/",
                "live",
                "/live/abc123/about.json",
            ),
            (
                "https://www.reddit.com/live/abc123/about/",
                "live_about",
                "/live/abc123/about.json",
            ),
            (
                "https://www.reddit.com/live/abc123/discussions/?limit=2",
                "listing",
                "/live/abc123/discussions.json",
            ),
            (
                "https://www.reddit.com/live/abc123/contributors/",
                "live_contributors",
                "/live/abc123/contributors.json",
            ),
            (
                "https://www.reddit.com/live/abc123/updates/"
                "8d253a42-57c7-11f1-b49a-ae675b7b52c3/",
                "live_update",
                "/live/abc123/updates/8d253a42-57c7-11f1-b49a-ae675b7b52c3.json",
            ),
            (
                "https://www.reddit.com/r/Python/collection/"
                "36910c41-231f-45ea-8057-a4e061048541/",
                "collection",
                "/api/v1/collections/collection",
            ),
        ],
    )
    def test_old_reddit_public_surface_matrix_has_structured_mapping(self, url, kind, path):
        route = route_reddit_url(url)

        assert route is not None
        assert route.kind == kind
        assert route.requests
        assert urlparse(route.requests[0]).path == path
        for request in route.requests:
            if isinstance(request, RedditGraphQLRequest):
                assert kind == "thread" and request.operation == "PostComments"
            elif kind == "wiki_pages":
                assert request == (
                    "https://www.reddit.com/r/Python/wiki/pages/"
                )
            elif kind in {"wiki", "wiki_revisions"} and not request.endswith(".json"):
                # Read from New Reddit's own page: the wiki JSON is refused
                # to logged-out clients.
                assert request == f"https://www.reddit.com{path}"
            else:
                assert _validated_reddit_json_url(request) is not None
                assert parse_qs(urlparse(request).query).get(
                    "raw_json"
                ) == ["1"]
        if kind == "collection":
            params = parse_qs(urlparse(route.requests[0]).query)
            assert params["collection_id"] == [
                "36910c41-231f-45ea-8057-a4e061048541"
            ]
            assert params["include_links"] == ["true"]
        if kind == "multi_profile":
            assert urlparse(route.requests[1]).path == "/user/alice/m/public/top.json"

    def test_route_specific_opaque_cursors_round_trip(self):
        live_cursor = "LiveUpdate_8d253a42-57c7-11f1-b49a-ae675b7b52c3"
        wiki_cursor = "WikiRevision_0136a1c0-57c7-11f1-b49a-ae675b7b52c3"

        live = route_reddit_url(f"https://www.reddit.com/live/abc123/?after={live_cursor}")
        wiki = route_reddit_url(
            f"https://www.reddit.com/r/Python/wiki/revisions/?after={wiki_cursor}"
        )

        assert live is not None
        assert parse_qs(urlparse(live.requests[1]).query)["after"] == [live_cursor]
        assert wiki is not None
        assert parse_qs(urlparse(wiki.requests[0]).query)["after"] == [wiki_cursor]

    def test_conflicting_direction_cursors_never_reach_reddit_together(self):
        cases = [
            (
                "https://www.reddit.com/r/Python/?after=t3_next&before=t3_prev",
                0,
            ),
            (
                "https://www.reddit.com/live/abc123/?"
                "after=LiveUpdate_8d253a42-57c7-11f1-b49a-ae675b7b52c3&"
                "before=LiveUpdate_9d253a42-57c7-11f1-b49a-ae675b7b52c3",
                1,
            ),
            (
                "https://www.reddit.com/r/Python/wiki/revisions/?"
                "after=WikiRevision_0136a1c0-57c7-11f1-b49a-ae675b7b52c3&"
                "before=WikiRevision_1136a1c0-57c7-11f1-b49a-ae675b7b52c3",
                0,
            ),
        ]
        for url, request_index in cases:
            route = route_reddit_url(url)
            assert route is not None
            params = parse_qs(urlparse(route.requests[request_index]).query)
            assert "after" in params
            assert "before" not in params

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.reddit.com/r/Python/wiki/pages/extra/",
            "https://www.reddit.com/r/Python/wiki/discussions/",
            "https://www.reddit.com/live/a/updates/",
            "https://www.reddit.com/by_id/t3_ok,garbage/",
            "https://www.reddit.com/r/Python/comments/abc/title/comment/extra/",
        ],
    )
    def test_malformed_structured_tails_fall_back_instead_of_truncating(self, url):
        route = route_reddit_url(url)

        assert route is not None
        assert route.kind == "html_fallback"
        assert route.requests == ()

    def test_nested_wiki_revision_and_discussion_paths_are_preserved(self):
        revisions = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/revisions/"
            "getting.started/%E2%9C%93/"
        )
        discussions = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/discussions/"
            "getting.started/%E2%9C%93/"
        )

        assert revisions is not None
        assert urlparse(revisions.requests[0]).path == (
            "/r/Python/wiki/revisions/getting.started/%E2%9C%93/"
        )
        assert revisions.label == "getting.started/\u2713"
        assert discussions is not None
        assert urlparse(discussions.requests[0]).path == (
            "/r/Python/wiki/discussions/getting.started/%E2%9C%93.json"
        )
        assert revisions.label == "getting.started/✓"
        assert discussions.label == "getting.started/✓"

    def test_wiki_revision_comparison_fetches_both_public_revisions(self):
        route = route_reddit_url(
            "https://www.reddit.com/r/redditdev/wiki/index/"
            "?v=revision_one&v2=revision_two"
        )

        assert route is not None
        assert route.kind == "wiki_diff"
        assert len(route.requests) == 2
        assert [
            parse_qs(urlparse(request).query)
            for request in route.requests
        ] == [
            {"v": ["revision_one"], "raw_json": ["1"]},
            {"v": ["revision_two"], "raw_json": ["1"]},
        ]

        same = route_reddit_url(
            "https://www.reddit.com/r/redditdev/wiki/index/"
            "?v=revision_one&v2=revision_one"
        )
        assert same is not None
        assert same.kind == "wiki_diff"
        assert len(same.requests) == 1

    def test_unknown_c_path_is_not_reinterpreted_as_a_comment(self):
        # Reddit serves /c/{id} as a normal not-found page, even when {id} is
        # the ID of a real comment. Comment permalinks use the documented
        # /r/{subreddit}/comments/{post}/{slug}/{comment}/ form.
        route = route_reddit_url("https://www.reddit.com/c/ozc4si9")

        assert route is not None
        assert route.kind == "html_fallback"
        assert not route.requests

    def test_non_content_reddit_subdomain_is_not_reinterpreted_as_www(self):
        route = route_reddit_url("https://oauth.reddit.com/api/v1/me")

        assert route is not None
        assert route.kind == "html_fallback"
        assert route.canonical_url == "https://oauth.reddit.com/api/v1/me"
        assert not route.requests

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.reddit.com:8443/r/Python/",
            "https://www.reddit.com/r/Python;alternate/",
        ],
    )
    def test_nonstandard_reddit_authority_or_path_params_are_not_reinterpreted(
        self,
        url,
    ):
        route = route_reddit_url(url)

        assert route is not None
        assert route.kind == "html_fallback"
        assert route.canonical_url == url
        assert not route.requests

    @pytest.mark.parametrize(
        ("url", "kind", "path"),
        [
            (
                "https://www.reddit.com/comments/",
                "comment_listing",
                "/r/all/comments.json",
            ),
            ("https://www.reddit.com/gilded/", "comment_listing", "/gilded.json"),
            (
                "https://www.reddit.com/comments/gilded/",
                "comment_listing",
                "/comments/gilded.json",
            ),
            (
                "https://www.reddit.com/r/Python/comments/gilded/",
                "comment_listing",
                "/r/Python/comments/gilded.json",
            ),
            ("https://www.reddit.com/r/", "subreddit_directory", "/subreddits/popular.json"),
            (
                "https://www.reddit.com/subreddits/",
                "subreddit_directory",
                "/subreddits/popular.json",
            ),
            (
                "https://www.reddit.com/reddits/banned/",
                "subreddit_directory",
                "/subreddits/banned.json",
            ),
            ("https://www.reddit.com/users/", "user_directory", "/users/popular.json"),
            ("https://www.reddit.com/users/new/", "user_directory", "/users/new.json"),
            (
                "https://www.reddit.com/user/spez/trophies/",
                "trophies",
                "/user/spez/trophies.json",
            ),
            (
                "https://www.reddit.com/r/Python/about/sidebar/",
                "subreddit_about",
                "/r/Python/about.json",
            ),
            (
                "https://www.reddit.com/r/Python/about/sticky/?num=2",
                "thread",
                "/r/Python/about/sticky.json",
            ),
            (
                "https://www.reddit.com/user/alice/m/devops/comments/",
                "multi_profile",
                "/api/multi/user/alice/m/devops.json",
            ),
            (
                "https://www.reddit.com/user/alice/m/devops/search/?q=python",
                "multi_profile",
                "/api/multi/user/alice/m/devops.json",
            ),
        ],
    )
    def test_additional_public_surfaces_are_never_csr_fallback(self, url, kind, path):
        route = route_reddit_url(url)

        assert route is not None
        assert route.kind == kind
        assert urlparse(route.requests[0]).path == path

    def test_multireddit_search_is_restricted_to_exact_membership(self):
        route = route_reddit_url(
            "https://www.reddit.com/user/alice/m/devops/search/"
            "?q=python&sort=new&t=all&type=link&limit=3"
        )

        assert route is not None
        assert route.kind == "multi_profile"
        query = parse_qs(urlparse(route.requests[1]).query)
        assert query["restrict_sr"] == ["true"]
        assert query["q"] == ["python"]
        assert query["sort"] == ["new"]
        assert query["t"] == ["all"]
        assert query["type"] == ["link"]
        assert all("raw_json=1" in request for request in route.requests)

    @pytest.mark.parametrize("sort", ["random", "live"])
    def test_thread_preserves_all_public_comment_sorts(self, sort):
        route = route_reddit_url(
            f"https://www.reddit.com/comments/abc123/title/?sort={sort}"
        )

        assert route is not None
        assert _comments_variables(route)["sortType"] == sort.upper()

    @pytest.mark.parametrize(
        "name",
        ["+foo", "foo+", "foo++bar", "foo+-bar", "foo--bar"],
    )
    def test_malformed_aggregate_subreddit_operators_are_rejected(self, name):
        route = route_reddit_url(f"https://www.reddit.com/r/{name}/")

        assert route is not None
        assert route.kind == "html_fallback"

_LISTING_URL = "https://www.reddit.com/r/homelab/top/?t=year&limit=10"
_THREAD_URL = (
    "https://www.reddit.com/r/homelab/comments/1wxmzo5/"
    "quick_reminder_to_pull_out_the_wireless_card_out/?limit=40&depth=4"
)


async def _fetch_recorded(url: str, *names: str, **options) -> tuple[dict, _JsonSession]:
    """``fetch_mapped_reddit`` for ``url`` with Reddit's recorded answers."""

    route = route_reddit_url(url)
    assert route is not None
    session = _JsonSession([Recorded(name) for name in names])
    with (
        patch(
            "fetchaller.tools.reddit_fetch._get_session",
            AsyncMock(return_value=session),
        ),
        patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()),
        patch("fetchaller.tools.reddit_fetch.reddit_limiter.wait", AsyncMock()),
    ):
        result = await fetch_mapped_reddit(
            route,
            max_tokens=options.pop("max_tokens", 50_000),
            timeout=options.pop("timeout", 30),
            **options,
        )
    assert not session.responses, "a recorded answer was never asked for"
    return result, session


def _continuation_url() -> str:
    cursor = Recorded("thread_1wxmzo5_comments_after").request["json"]["variables"]["after"]
    return "https://www.reddit.com/comments/1wxmzo5/?after=" + quote(cursor, safe="")


class TestRedditThreadRendering:
    async def test_listing_cards_keep_their_media_state_and_permalinks(self):
        result, session = await _fetch_recorded(_LISTING_URL, "listing_homelab_top_year")

        content = result["content"]
        assert content.startswith("# r/homelab · top · time year\n\n10 items returned")
        listing = Recorded("listing_homelab_top_year").json()["data"]["children"]
        for child in listing:
            assert f"https://www.reddit.com/r/homelab/comments/{child['data']['id']}/" in content
        # An image post links its image; a gallery links the gallery and each image.
        assert "https://i.redd.it/gvekwokamm8g1.jpeg" in content
        assert "https://www.reddit.com/gallery/1vue0tm" in content
        assert content.count("https://preview.redd.it/") >= 3
        # Reddit's own state flags: a locked gallery, an edited post.
        assert "post flair: Satire · [Locked]" in content
        assert "post flair: LabPorn · [Edited]" in content
        assert content.count("score 14,972") == 1
        assert content.count("u/redfoxkiller") == 1
        assert content.rstrip().endswith(
            "[Next page: https://www.reddit.com/r/homelab/top/?t=year&limit=10"
            "&after=t3_1uso8u1&count=10]"
        )
        assert "old.reddit.com" not in content
        assert session.calls == [
            "https://api.reddit.com/r/homelab/top.json?limit=10&raw_json=1&t=year"
        ]

    async def test_tight_budget_keeps_sanitized_pagination_reachable(self):
        # Tracking parameters never reach Reddit, so this is the recorded request.
        result, _session = await _fetch_recorded(
            _LISTING_URL + "&utm_source=" + "tracking" * 1000,
            "listing_homelab_top_year",
            max_tokens=100,
        )

        rendered = result["content"]
        assert len(rendered) <= 400
        assert "Next page:" in rendered
        assert "after=t3_1uso8u1" in rendered
        assert "utm_source" not in rendered
        assert "items omitted due to output limit" in rendered

    async def test_thread_marks_deleted_removed_and_nested_comments(self):
        result, _session = await _fetch_recorded(
            _continuation_url(), "thread_1wxmzo5_comments_after", max_tokens=200_000
        )

        content = result["content"]
        # A comment its author deleted (the app sends no id; its reply names it).
        # Reddit returns no score for it and never says one is hidden, so its
        # heading states none: "score hidden" is a state Reddit did not report.
        assert (
            "##### ↳ ↳ u/[deleted] · 2026-10-04 19:13 UTC · collapsed\n\n"
            "[deleted]\n\nPermalink: https://www.reddit.com/comments/1wxmzo5/_/pdv7l0b/"
        ) in content
        assert "score hidden" not in content
        # One a moderator removed keeps its place, its id and its replies.
        assert (
            "#### ↳ u/[deleted] · 4 score · 2026-10-04 21:42 UTC · collapsed: mod removed"
            "\n\n[removed]"
        ) in content
        assert content.index("pdw6uli/") < content.index(
            "The network has been forgotten ages back"
        )
        # Depth three is the last heading level; the marker still counts depth.
        assert "###### ↳ ↳ ↳ u/Working-Ad-33 · 2 score" in content
        # A giphy comment keeps its markup and names the media it points at.
        assert "![gif](giphy|MM0Jrc8BHKx3y)" in content
        assert (
            "Media: https://external-preview.redd.it/"
            "yHEZWLSKJOws5udwrK6mOf9a5fgoq-ZA_z4GNEzrZeM.gif"
        ) in content
        assert "Awards: 1 awards (Bravo)" in content

    async def test_token_budget_stops_at_comment_boundary(self):
        result, _session = await _fetch_recorded(
            _THREAD_URL, "thread_1wxmzo5_by_id", "thread_1wxmzo5_comments", max_tokens=400
        )

        rendered = result["content"]
        assert len(rendered) <= 1600
        assert "OP may you flip this board for showing its back?" in rendered
        assert "Good for both owners on how to remove" not in rendered
        assert rendered.endswith("[38 comments/replies omitted due to output limit]")

    async def test_many_continuations_can_never_erase_the_source_post(self):
        # The recorded first page carries 36 "more" stubs.
        result, _session = await _fetch_recorded(
            _THREAD_URL, "thread_1wxmzo5_by_id", "thread_1wxmzo5_comments", max_tokens=180
        )

        rendered = result["content"]
        assert rendered.startswith(
            "# Quick reminder to pull out the wireless card out of your LG smart tv"
        )
        assert "comments/replies omitted due to output limit" in rendered
        assert len(rendered) <= 180 * 4

    def test_authored_old_reddit_links_are_kept_usable(self):
        text = (
            "[preferences](https://old.reddit.com/prefs/apps) "
            "and [community](//old.reddit.com/r/Python/) "
            "See https://old.reddit.com/r/Python/"
        )

        rewritten = canonicalize_reddit_links(text)

        assert "old.reddit.com" not in rewritten
        assert "https://www.reddit.com/prefs/apps" in rewritten
        assert "https://www.reddit.com/r/Python/" in rewritten
        assert "www.reddit.com//" not in rewritten

    def test_blank_only_comment_body_is_left_alone(self):
        """A body that is blank throughout is not replaced with a sentinel."""

        from fetchaller.content.reddit import _comment_body_text

        assert _comment_body_text("   \n\n  ") == "   \n\n  "
        assert _comment_body_text("") == "[deleted]"
        assert _comment_body_text(None) == "[deleted]"

    def test_lookalike_old_reddit_hostname_is_never_rewritten(self):
        payload = _thread(
            _post(
                is_self=False,
                url="https://old.reddit.com.evil.example/path",
                url_overridden_by_dest="https://old.reddit.com.evil.example/path",
            ),
            [],
        )

        rendered = render_reddit_route(
            RedditRoute("https://www.reddit.com/comments/post1/", "thread"),
            [payload],
            max_tokens=1000,
        )

        assert "https://old.reddit.com.evil.example/path" in rendered

    def test_old_reddit_text_inside_another_urls_path_or_query_is_not_rewritten(self):
        text = (
            "https://example.com/archive/old.reddit.com/r/Python/ "
            "https://example.com/?target=old.reddit.com/r/Python/ "
            "reader@old.reddit.com"
        )

        assert canonicalize_reddit_links(text) == text

class TestOtherRedditRenderers:
    def test_wiki_page_names_cannot_break_out_of_markdown_link_labels(self):
        rendered = render_reddit_route(
            RedditRoute(
                "https://www.reddit.com/r/Python/wiki/pages/",
                "wiki_pages",
                subreddit="Python",
            ),
            [
                {
                    "kind": "wikipagelisting",
                    "data": ["faq/[label]", "faq\\backslash"],
                }
            ],
            max_tokens=1000,
        )

        assert r"[faq/\[label\]]" in rendered
        assert r"[faq\\backslash]" in rendered
        assert "/wiki/faq/%5Blabel%5D/" in rendered
        assert "/wiki/faq%5Cbackslash/" in rendered

    @pytest.mark.parametrize(
        "payload",
        [
            {"jquery": []},
            {"jquery": [], "success": None},
            {"jquery": [], "success": "true"},
        ],
    )
    def test_morechildren_jquery_requires_explicit_boolean_success(self, payload):
        route = RedditRoute(
            "https://www.reddit.com/api/morechildren?"
            "link_id=t3_abc123&children=def456",
            "morechildren",
        )

        assert _payload_schema_error(route, 0, payload) is not None

    def test_new_reddit_wiki_tree_cannot_be_spliced_from_decoy_shells(self):
        html = """
        <div id="canonical-url-updater"
             value="https://www.reddit.com/r/Python/wiki/pages/"></div>
        <div id="wikis-right-rail-container">
          <div class="page-tree">
            <a href="/r/Python/wiki/decoy">decoy</a>
          </div>
        </div>
        <shreddit-app pagetype="community_wiki" routename="subreddit_wiki">
          <p>Matching route shell without its own canonical tree.</p>
        </shreddit-app>
        """

        assert parse_reddit_wiki_pages_html(html, "Python") is None

    @pytest.mark.parametrize(
        "html",
        [
            "",
            # Reddit's real r/Python/wiki/pages/ document (2026-12-10) no longer
            # server-renders the page tree; that must not read as zero pages.
            Recorded("wiki_python_pages_page").text,
            (
                '<shreddit-app pagetype="community_wiki" '
                'routename="subreddit_wiki">'
                '<div id="canonical-url-updater" '
                'value="https://www.reddit.com/r/Other/wiki/pages/"></div>'
                '<div id="wikis-right-rail-container">'
                '<div class="page-tree">'
                '<a href="/r/Python/wiki/index">index</a>'
                "</div></div></shreddit-app>"
            ),
            (
                '<shreddit-app pagetype="community_wiki" '
                'routename="subreddit_wiki">'
                '<div id="canonical-url-updater" '
                'value="https://www.reddit.com:bad/r/Python/wiki/pages/"></div>'
                '<div id="wikis-right-rail-container">'
                '<div class="page-tree">'
                '<a href="/r/Python/wiki/index">index</a>'
                "</div></div></shreddit-app>"
            ),
        ],
    )
    def test_new_reddit_wiki_page_tree_rejects_shells_and_wrong_documents(
        self,
        html,
    ):
        assert parse_reddit_wiki_pages_html(html, "Python") is None

    @pytest.mark.parametrize(
        "href",
        [
            "https://old.reddit.com/r/Python/wiki/index",
            "https://www.reddit.com.evil.example/r/Python/wiki/index",
            "https://user@www.reddit.com/r/Python/wiki/index",
            "https://www.reddit.com:bad/r/Python/wiki/index",
            "/r/Other/wiki/index",
            "/r/Python/wiki/index?show_source=1",
            "/r/Python/wiki/index#section",
            "/r/Python/wiki/%2e%2e/private",
            "/r/Python/wiki/faq%2Fprivate",
            "/r/Python/wiki//hidden",
            "/r/Python/wiki/hidden//",
            "/r/Python/wiki/page%00name",
            "javascript:alert(1)",
        ],
    )
    def test_new_reddit_wiki_page_tree_rejects_ambiguous_or_foreign_links(
        self,
        href,
    ):
        html = f"""
        <shreddit-app pagetype="community_wiki" routename="subreddit_wiki">
          <div id="canonical-url-updater"
               value="https://www.reddit.com/r/Python/wiki/pages/"></div>
          <div id="wikis-right-rail-container">
            <div class="page-tree"><a href="{escape(href)}">page</a></div>
          </div>
        </shreddit-app>
        """

        assert parse_reddit_wiki_pages_html(html, "Python") is None


class _JsonResponse:
    """A status-only answer (or an attack input): never a body Reddit sent."""

    def __init__(
        self,
        payload: object,
        status_code: int = 200,
        headers: dict | None = None,
        url: str | None = None,
        history: list | None = None,
    ):
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        if url is not None:
            self.url = url
        if history is not None:
            self.history = history

    def json(self):
        return self.payload


class _GqlResponse(_JsonResponse):
    """A status-only (or attack-input) answer on wafer's Reddit app route."""

    emulation = "reddit_app"

    def __init__(self, payload: object, status_code: int = 200, headers=None):
        super().__init__(
            payload,
            status_code,
            headers or {"content-type": "application/graphql-response+json"},
        )


class _NonJsonResponse(_JsonResponse):
    def json(self):
        raise ValueError("not JSON")


class _HtmlResponse(_JsonResponse):
    def __init__(
        self,
        html: str,
        status_code: int = 200,
        headers: dict | None = None,
        url: str | None = None,
    ):
        super().__init__(
            None,
            status_code,
            {"content-type": "text/html; charset=UTF-8", **(headers or {})},
        )
        self.text = html
        if url is not None:
            self.url = url


_CSRF_TOKEN = RECORDED_CSRF
_GRAPHQL_URL = "https://www.reddit.com/svc/shreddit/graphql"


def _wiki_tree_node(
    path: str,
    *,
    present: bool = True,
    **overrides,
) -> dict:
    parts = path.split("/")
    node = {
        "name": parts[-1],
        "parent": "/".join(parts[:-1]) or None,
        "path": path,
        "pageTitle": None,
        "isPagePresent": present,
        "depth": len(parts) - 1,
    }
    node.update(overrides)
    return node


def _wiki_tree_response(
    nodes: list[dict],
    *,
    subreddit: str = "Python",
    status_code: int = 200,
    headers: dict | None = None,
    **subreddit_overrides,
) -> _JsonResponse:
    """A ``WikiPageRevisionsV2`` envelope around a hostile tree.

    Only for the malformed, substituted and off-route answers the page-tree
    defence must refuse; the valid tree is the 2026-12-10 recording.
    """

    community = {
        "__typename": "Subreddit",
        "id": "t5_2qh0y",
        "name": subreddit,
        "prefixedName": f"r/{subreddit}",
        "wiki": {
            "page": {"pageTitle": None, "name": "index", "isRevisable": False},
            "index": {"pageTree": nodes},
        },
    }
    community.update(subreddit_overrides)
    return _JsonResponse(
        {"data": {"subreddit": community}},
        status_code,
        {"content-type": "application/json; charset=utf-8", **(headers or {})},
        url=_GRAPHQL_URL,
    )


class _JsonSession:
    """Answers in order. An exception is raised; a recorded answer is served
    only for the exact request it was recorded for."""

    def __init__(
        self,
        responses: list,
        *,
        csrf_token: str | None = _CSRF_TOKEN,
    ):
        self.responses = list(responses)
        self.calls: list[str] = []
        self.request_details: list[tuple[str, str, dict]] = []
        self.cookie_lookups: list[tuple[str, str]] = []
        self._csrf_token = csrf_token

    async def _answer(self, method: str, url: str, kwargs: dict):
        self.calls.append(url)
        self.request_details.append((method, url, kwargs))
        answer = self.responses.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        if isinstance(answer, Recorded):
            answer.check(method, url, kwargs)
        return answer

    async def get(self, url: str, **kwargs):
        return await self._answer("GET", url, kwargs)

    async def post(self, url: str, **kwargs):
        return await self._answer("POST", url, kwargs)

    def get_cookie(self, name: str, url: str) -> str | None:
        self.cookie_lookups.append((name, url))
        return self._csrf_token if name == "csrf_token" else None


class TestRedditTransportAndTools:
    async def test_account_private_activity_403_does_not_poison_next_route(
        self,
    ):
        class ImmediateQueue:
            def note_usage(self, headers, **_kwargs):
                del headers

            def __init__(self):
                self.backoffs = []

            async def enqueue(self, callback, *_args, **_kwargs):
                return await callback()

            def set_backoff(self, status_code, retry_after=None, **_kwargs):
                self.backoffs.append((status_code, retry_after))

        session = _JsonSession([
            _JsonResponse(None, status_code=403),
            Recorded("listing_homelab_top_year"),
        ])
        queue = ImmediateQueue()
        private_route = route_reddit_url(
            "https://www.reddit.com/user/spez/upvoted/"
        )
        public_route = route_reddit_url(_LISTING_URL)
        assert private_route is not None
        assert public_route is not None

        with patch(
            "fetchaller.tools.reddit_fetch._get_session",
            AsyncMock(return_value=session),
        ):
            private = await fetch_mapped_reddit(
                private_route,
                max_tokens=5_000,
                timeout=30,
                queue=queue,
            )
            public = await fetch_mapped_reddit(
                public_route,
                max_tokens=5_000,
                timeout=30,
                queue=queue,
            )

        assert private == {
            "error": (
                "Reddit account-private activity is not publicly readable."
            )
        }
        assert "error" not in public
        assert "APC appreciation post" in public["content"]
        assert queue.backoffs == []

    async def test_an_opaque_403_on_a_gilded_listing_is_still_a_block(self):
        """Only Reddit's structured answer is exempt; an opaque 403 keeps the backoff."""

        class ImmediateQueue:
            def note_usage(self, headers, **_kwargs):
                del headers

            def __init__(self):
                self.backoffs = []

            async def enqueue(self, callback, *_args, **_kwargs):
                return await callback()

            def set_backoff(self, status_code, retry_after=None, **_kwargs):
                self.backoffs.append((status_code, retry_after))

        session = _JsonSession([_JsonResponse(None, status_code=403)])
        queue = ImmediateQueue()
        route = route_reddit_url("https://www.reddit.com/comments/gilded/?limit=2")
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30, queue=queue)

        assert result == {"error": "Access forbidden by Reddit (HTTP 403)."}
        assert [status for status, _ in queue.backoffs] == [403]

    @pytest.mark.parametrize(
        ("url", "response", "error"),
        [
            (
                "https://www.reddit.com/r/Python/gilded/?limit=2",
                _JsonResponse(None, status_code=400),
                "Reddit returned HTTP 400.",
            ),
            (
                "https://www.reddit.com/user/spez/gilded/?show=given",
                _JsonResponse(None, status_code=301, headers={"location": "https://www.reddit.com/user/spez/"}),
                "Reddit redirects this request to https://www.reddit.com/user/spez/ "
                "instead of answering it; not followed.",
            ),
        ],
    )
    async def test_retired_gilded_listings_answer_what_reddit_answers(self, url, response, error):
        session = _JsonSession([response])
        route = route_reddit_url(url)
        assert route is not None
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert result == {"error": error}
        assert len(session.calls) == 1  # one read of Reddit, nothing followed or reconstructed

    async def test_retired_gold_directory_reports_reddits_redirect_to_premium(self):
        """Reddit sends /subreddits/gold to the premium directory; that is the answer.

        It used to be rebuilt from a 2018 Wayback snapshot. The redirect comes
        from the API host the read went to and is named as the public page.
        """
        session = _JsonSession([
            _JsonResponse(None, status_code=302, headers={"location": "https://api.reddit.com/subreddits/premium.json"}),
        ])
        route = route_reddit_url("https://www.reddit.com/subreddits/gold/?limit=3")
        assert route is not None
        with patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert result == {
            "error": "Reddit redirects this request to https://www.reddit.com/subreddits/premium/ "
            "instead of answering it; not followed."
        }
        assert len(session.calls) == 1
        assert not any("archive.org" in call for call in session.calls)

    async def test_a_cross_origin_redirect_is_never_named(self):
        session = _JsonSession([
            _JsonResponse(None, status_code=302, headers={"location": "https://evil.example/x.json"}),
        ])
        result = await fetch_reddit_json("https://www.reddit.com/r/Python/hot.json", session)
        assert result == {"error": "Reddit returned an unsafe JSON redirect."}

    def test_user_directory_routes_bound_each_fully_hydrated_page_to_one_user(
        self,
    ):
        for url in (
            "https://www.reddit.com/users/",
            "https://www.reddit.com/users/popular/?limit=100",
            "https://www.reddit.com/users/new/?limit=25",
            "https://www.reddit.com/users/search/?q=python&limit=50",
        ):
            route = route_reddit_url(url, max_tokens=25_000)
            assert route is not None
            assert route.kind == "user_directory"
            assert parse_qs(urlparse(route.requests[0]).query)["limit"] == ["1"]

    @pytest.mark.parametrize(
        ("answers", "expected"),
        [
            (
                [{"data": {"somethingElse": None}}],
                "Reddit user directory profile hydration failed (Reddit's "
                "UserProfile read failed.)",
            ),
            (
                [_gql_profile("substituted")],
                "Reddit user directory profile hydration failed (Reddit's "
                "UserProfile read substituted another account.)",
            ),
            (
                [_gql_profile("alice", karma={"fromComments": 1, "total": 1})],
                "Reddit user directory profile hydration returned a "
                "substituted or incomplete account.",
            ),
            (
                # No profile date, and the account-level cake day is missing.
                [_gql_profile("alice", created=None), {"data": {"redditorsInfoByIds": []}}],
                "Reddit user directory profile hydration returned a "
                "substituted or incomplete account.",
            ),
        ],
    )
    async def test_user_directory_rejects_substituted_or_incomplete_hydration(
        self,
        answers,
        expected,
    ):
        directory = {
            "kind": "Listing",
            "data": {
                "children": [{
                    "kind": "t5",
                    "data": {
                        "display_name_prefixed": "u/alice",
                        "url": "/user/alice/",
                    },
                }],
            },
        }
        session = _JsonSession([_GqlResponse(answer) for answer in answers])

        with patch(
            "fetchaller.tools.browse_reddit.reddit_limiter.wait",
            AsyncMock(),
        ):
            result = await _hydrate_user_directory(
                directory,
                session=session,
                queue=None,
                deadline=time.monotonic() + 10,
            )

        assert result == {"error": expected}

    async def test_user_directory_rejects_missing_identity_and_timeout(self):
        missing_identity = {
            "kind": "Listing",
            "data": {"children": [{"kind": "t5", "data": {"name": "t5_bad"}}]},
        }
        result = await _hydrate_user_directory(
            missing_identity,
            session=_JsonSession([]),
            queue=None,
            deadline=time.monotonic() + 10,
        )
        assert "lacked an exact username" in result["error"]

        directory = {
            "kind": "Listing",
            "data": {
                "children": [{
                    "kind": "t5",
                    "data": {"display_name_prefixed": "u/alice"},
                }],
            },
        }
        result = await _hydrate_user_directory(
            directory,
            session=_JsonSession([]),
            queue=None,
            deadline=time.monotonic() - 1,
        )
        assert result == {
            "error": "Reddit user directory profile hydration timed out."
        }

    async def test_wiki_pages_uses_shared_queue_and_applies_retry_after(self):
        session = _JsonSession(
            [
                _HtmlResponse(
                    "",
                    status_code=429,
                    headers={"retry-after": "13"},
                )
            ]
        )
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback()

        queue.enqueue = AsyncMock(side_effect=enqueue)
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/pages/"
        )
        assert route is not None

        with patch(
            "fetchaller.tools.reddit_fetch._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=1000,
                timeout=10,
                queue=queue,
            )

        assert result == {
            "error": "Rate limited by Reddit. Retry after 13s."
        }
        queue.enqueue.assert_awaited_once()
        queue.set_backoff.assert_called_once_with(429, retry_after=13.0, budget="web")

    @pytest.mark.parametrize(
        "response",
        [
            _JsonResponse(
                {"reason": "unknown_account_boundary"},
                status_code=403,
                url="https://www.reddit.com/r/Python/wiki/pages/",
            ),
            _HtmlResponse(
                "",
                status_code=403,
                url="https://www.reddit.com/r/Python/wiki/index/",
            ),
        ],
        ids=("structured", "different-route"),
    )
    async def test_wiki_pages_403_fails_closed_outside_exact_auth_boundary(
        self,
        response,
    ):
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/pages/"
        )
        assert route is not None
        session = _JsonSession([response])
        manager = Mock()
        manager.fetch_wiki_pages = AsyncMock()
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback()

        queue.enqueue = AsyncMock(side_effect=enqueue)

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=1000,
                timeout=10,
                config=Config(),
                queue=queue,
            )

        assert result == {"error": "Reddit returned HTTP 403."}
        manager.fetch_wiki_pages.assert_not_awaited()
        queue.set_backoff.assert_called_once_with(403, retry_after=None)

    @pytest.mark.parametrize(
        "response_url",
        [
            "https://old.reddit.com/r/Python/wiki/pages/",
            "https://www.reddit.com.evil.example/r/Python/wiki/pages/",
            "https://user@www.reddit.com/r/Python/wiki/pages/",
            "https://www.reddit.com:444/r/Python/wiki/pages/",
        ],
    )
    async def test_wiki_pages_rejects_html_redirected_off_fixed_new_origin(
        self,
        response_url,
    ):
        session = _JsonSession(
            [
                _HtmlResponse(
                    """
                    <shreddit-app pagetype="community_wiki"
                                  routename="subreddit_wiki">
                      <div id="canonical-url-updater"
                           value="https://www.reddit.com/r/Python/wiki/pages/">
                      </div>
                      <div id="wikis-right-rail-container">
                        <div class="page-tree">
                          <a href="/r/Python/wiki/index">index</a>
                        </div>
                      </div>
                    </shreddit-app>
                    """,
                    url=response_url,
                )
            ]
        )
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/pages/"
        )
        assert route is not None

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.reddit_fetch.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=1000,
                timeout=10,
            )

        assert result == {
            "error": "New Reddit HTML fetch left the fixed Reddit origin."
        }

    async def test_off_origin_html_response_cannot_poison_reddit_backoff(
        self,
    ):
        session = _JsonSession(
            [
                _HtmlResponse(
                    "",
                    status_code=429,
                    headers={"retry-after": "300"},
                    url="https://evil.example/r/Python/wiki/pages/",
                )
            ]
        )
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback()

        queue.enqueue = AsyncMock(side_effect=enqueue)
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/pages/"
        )
        assert route is not None

        with patch(
            "fetchaller.tools.reddit_fetch._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=1000,
                timeout=10,
                queue=queue,
            )

        assert result == {
            "error": "New Reddit HTML fetch left the fixed Reddit origin."
        }
        queue.set_backoff.assert_not_called()

    async def _anonymous_wiki_pages(
        self,
        graphql_response,
        *,
        csrf_token: str | None = _CSRF_TOKEN,
        queue=None,
        config=None,
    ):
        """Drive the wiki index past an SSR gap onto the anonymous page tree.

        The page is Reddit's real r/Python/wiki/pages/ document, which no
        longer server-renders the tree (2026-12-10)."""

        responses = [Recorded("wiki_python_pages_page")]
        if graphql_response is not None:
            responses.append(graphql_response)
        session = _JsonSession(responses, csrf_token=csrf_token)
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/pages/"
        )
        assert route is not None

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.reddit_fetch.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=5000,
                timeout=10,
                config=config,
                queue=queue,
            )
        return result, session

    async def test_wiki_pages_uses_anonymous_page_tree_without_oauth(self):
        result, session = await self._anonymous_wiki_pages(
            Recorded("wiki_python_index_revisions"),
            config=Config(),
        )

        assert result["content_type"] == "markdown"
        assert "Source: anonymous Reddit wiki page tree" in result["content"]
        # Reddit lists 11 nodes; ``config`` is a namespace parent
        # (isPagePresent false), not a page Reddit will serve.
        assert "10 pages returned" in result["content"]
        assert "/wiki/config/sidebar/" in result["content"]
        assert "/wiki/automoderator-schedule/" in result["content"]
        assert "/wiki/config/)" not in result["content"]

        # The page GET (the same one wiki pages and CSRF seeding make) is an
        # anonymous HTML read.
        page_method, _page_url, page_kwargs = session.request_details[0]
        assert page_method == "GET"
        assert page_kwargs["headers"] == {"Referer": "https://www.reddit.com/"}
        assert "Authorization" not in page_kwargs["headers"]
        assert "Cookie" not in page_kwargs["headers"]

        method, url, kwargs = session.request_details[1]
        assert (method, url) == ("POST", _GRAPHQL_URL)
        assert kwargs["json"] == {
            "operation": "WikiPageRevisionsV2",
            "variables": {"subredditName": "Python", "wikiPageName": "index"},
            "csrf_token": _CSRF_TOKEN,
        }
        assert kwargs["headers"]["Origin"] == "https://www.reddit.com"
        assert kwargs["headers"]["Referer"] == (
            "https://www.reddit.com/r/Python/wiki/pages/"
        )
        assert "Authorization" not in kwargs["headers"]
        assert session.cookie_lookups == [
            ("csrf_token", "https://www.reddit.com/")
        ]

    @pytest.mark.parametrize(
        "nodes",
        [
            pytest.param(
                [_wiki_tree_node("index", depth=3)],
                id="depth-disagrees",
            ),
            pytest.param(
                [_wiki_tree_node("config/sidebar", parent=None)],
                id="parent-disagrees",
            ),
            pytest.param(
                [_wiki_tree_node("config/sidebar", name="index")],
                id="name-disagrees",
            ),
            pytest.param(
                [_wiki_tree_node("index"), _wiki_tree_node("Index")],
                id="duplicate-path",
            ),
            pytest.param(
                [_wiki_tree_node("../private")],
                id="traversal",
            ),
            pytest.param(
                [_wiki_tree_node("index", isPagePresent="true")],
                id="non-bool-presence",
            ),
            pytest.param(
                [_wiki_tree_node("index\nfaq")],
                id="control-character",
            ),
        ],
    )
    async def test_wiki_pages_rejects_malformed_anonymous_tree(self, nodes):
        result, _session = await self._anonymous_wiki_pages(
            _wiki_tree_response(nodes)
        )

        assert result == {
            "error": (
                "Reddit did not return a public wiki-page tree: Reddit "
                "returned an invalid anonymous wiki page tree for r/Python."
            )
        }

    @pytest.mark.parametrize(
        "overrides",
        [
            pytest.param({"name": "AskReddit"}, id="other-subreddit"),
            pytest.param({"__typename": "Redditor"}, id="wrong-typename"),
            pytest.param({"prefixedName": "r/AskReddit"}, id="prefix-mismatch"),
        ],
    )
    async def test_wiki_pages_rejects_anonymous_tree_for_other_identity(
        self,
        overrides,
    ):
        result, _session = await self._anonymous_wiki_pages(
            _wiki_tree_response([_wiki_tree_node("index")], **overrides)
        )

        assert "content" not in result
        assert "invalid anonymous wiki page tree" in result["error"]

    async def test_wiki_pages_rejects_non_json_anonymous_response(self):
        result, _session = await self._anonymous_wiki_pages(
            _HtmlResponse("<html></html>", url=_GRAPHQL_URL)
        )

        assert result == {
            "error": (
                "Reddit did not return a public wiki-page tree: Reddit wiki "
                "page index returned a non-JSON response."
            )
        }

    async def test_wiki_pages_rejects_anonymous_response_off_fixed_route(self):
        result, _session = await self._anonymous_wiki_pages(
            Recorded("wiki_python_index_revisions"),
        )
        assert "content" in result

        redirected = _wiki_tree_response([_wiki_tree_node("index")])
        redirected.url = "https://www.reddit.com/login/"
        result, _session = await self._anonymous_wiki_pages(
            redirected
        )

        assert result == {
            "error": (
                "Reddit did not return a public wiki-page tree: Reddit wiki "
                "page index left its fixed anonymous route."
            )
        }

    async def test_wiki_pages_reports_missing_csrf_without_sending_post(self):
        result, session = await self._anonymous_wiki_pages(
            None,
            csrf_token=None,
        )

        assert result == {
            "error": (
                "Reddit did not return a public wiki-page tree: Reddit did "
                "not issue the CSRF token its anonymous wiki page index "
                "requires."
            )
        }
        assert session.calls == [
            "https://www.reddit.com/r/Python/wiki/pages/"
        ]

    async def test_wiki_pages_rejects_non_hex_csrf_without_sending_post(self):
        result, session = await self._anonymous_wiki_pages(
            None,
            csrf_token="not-a-real-token",
        )

        assert "CSRF token" in result["error"]
        assert session.calls == [
            "https://www.reddit.com/r/Python/wiki/pages/"
        ]

    async def test_wiki_pages_anonymous_429_applies_shared_backoff(self):
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback()

        queue.enqueue = AsyncMock(side_effect=enqueue)
        result, _session = await self._anonymous_wiki_pages(
            _JsonResponse(
                None,
                429,
                {"content-type": "application/json", "retry-after": "11"},
                url=_GRAPHQL_URL,
            ),
            queue=queue,
        )

        assert "content" not in result
        assert "HTTP 429" in result["error"]
        queue.set_backoff.assert_called_once_with(429, retry_after=11.0, budget="web")

    def test_structured_access_states_do_not_request_backoff(self):
        banned = Recorded("subreddit_banned_about")
        cases = [
            # Reddit's real answer for a banned community's about page.
            (banned.status_code, banned.json(), "has been banned", False),
            (404, None, "not found", False),
            (403, None, "Access forbidden", True),
        ]
        for status, payload, text, backoff in cases:
            message, should_backoff = format_reddit_http_error(status, payload)
            assert text in message
            assert should_backoff is backoff

    async def test_fetch_reddit_json_maps_content_states_without_poisoning_queue(
        self,
    ):
        queue = AsyncMock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback(*_args)

        queue.enqueue.side_effect = enqueue
        for answer, url, message in (
            (
                Recorded("subreddit_banned_about"),
                "https://www.reddit.com/r/fatpeoplehate/about.json?raw_json=1",
                "has been banned",
            ),
            (
                _JsonResponse(None, status_code=404),
                "https://www.reddit.com/r/Python/about.json",
                "not found",
            ),
        ):
            result = await fetch_reddit_json(url, _JsonSession([answer]), queue)

            assert message in result["data"]["_reddit_content_state"]
            assert "error" not in result
        queue.set_backoff.assert_not_called()

    async def test_mapped_content_states_are_successful_readable_content(self):
        result, session = await _fetch_recorded(
            "https://www.reddit.com/r/fatpeoplehate/about/",
            "subreddit_banned_about",
            max_tokens=1000,
        )

        assert "error" not in result
        assert result["content"] == "# Reddit\n\nThis Reddit community has been banned."
        assert len(session.calls) == 1

    async def test_retry_after_is_applied_to_shared_queue(self):
        session = _JsonSession(
            [_JsonResponse(None, status_code=429, headers={"retry-after": "137"})]
        )
        queue = Mock()
        queue.enqueue = AsyncMock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback(*_args)

        queue.enqueue.side_effect = enqueue
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json",
            session,
            queue,
        )

        assert result == {
            "error": (
                "Rate limited. Retry after 137s."
            )
        }
        queue.set_backoff.assert_called_once_with(429, retry_after=137.0, budget="json")

    async def test_retry_after_is_applied_to_unstructured_403(self):
        session = _JsonSession(
            [_JsonResponse(None, status_code=403, headers={"retry-after": "42"})]
        )
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback(*_args)

        queue.enqueue = AsyncMock(side_effect=enqueue)
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json",
            session,
            queue,
        )

        assert "HTTP 403" in result["error"]
        # Retry-After still wins; default_delay is only the fallback, and an
        # unrecognised 403 keeps the conservative one.
        queue.set_backoff.assert_called_once_with(
            403, retry_after=42.0, default_delay=300.0
        )

    async def test_moderator_403_is_an_auth_boundary_not_queue_backoff(self):
        session = _JsonSession([_JsonResponse(None, status_code=403)])
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback(*_args)

        queue.enqueue = AsyncMock(side_effect=enqueue)
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/about/moderators.json",
            session,
            queue,
            auth_required_on_403=True,
        )

        assert result == {"auth_required": True}
        queue.set_backoff.assert_not_called()

    async def test_structured_unknown_403_cannot_trigger_moderator_oauth(self):
        session = _JsonSession(
            [_JsonResponse({"reason": "some_new_reason"}, status_code=403)]
        )
        queue = Mock()

        async def enqueue(callback, *_args, **_kwargs):
            return await callback(*_args)

        queue.enqueue = AsyncMock(side_effect=enqueue)
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/about/moderators.json",
            session,
            queue,
            auth_required_on_403=True,
        )

        assert result == {"error": "Access forbidden by Reddit (HTTP 403)."}
        # Unrecognised 403 -> conservative fallback, and the generic message is
        # kept (the session-gate wording must not be claimed without evidence).
        queue.set_backoff.assert_called_once_with(
            403, retry_after=None, default_delay=300.0
        )

    async def test_nonexistent_subreddit_redirect_is_a_not_found_content_state(self):
        # Reddit's real answer for a community that does not exist: a 302 to
        # the community search for its name.
        source = "https://www.reddit.com/r/fetchallernosub9/hot.json?limit=250&raw_json=1"
        session = _JsonSession([Recorded("subreddit_missing_redirect")])
        queue = AsyncMock()

        async def enqueue(callback, *args, **_kwargs):
            return await callback(*args)

        queue.enqueue.side_effect = enqueue
        result = await fetch_reddit_json(source, session, queue)

        assert result == {
            "data": {"_reddit_content_state": "Reddit content not found."}
        }
        assert session.calls == [_transport_url(source)]
        assert queue.enqueue.await_count == 1

    async def test_nonexistent_subreddit_redirect_renders_readable_mapped_content(self):
        result, session = await _fetch_recorded(
            "https://www.reddit.com/r/fetchallernosub9/",
            "subreddit_missing_redirect",
            max_tokens=1000,
        )

        assert "error" not in result
        assert result["content"] == "# Reddit\n\nReddit content not found."
        assert len(session.calls) == 1

    async def test_search_redirect_with_extra_query_is_not_misclassified(self):
        source = "https://www.reddit.com/r/Python/hot.json"
        target = (
            "https://www.reddit.com/subreddits/search.json"
            "?q=Python&extra=unexpected"
        )
        session = _JsonSession([_JsonResponse(None, 302, {"location": target})])

        result = await fetch_reddit_json(source, session)

        # A same-origin target is Reddit's answer and is named as its public page; still not followed.
        assert result == {
            "error": (
                "Reddit redirects this request to https://www.reddit.com/subreddits/search/?q=Python&extra=unexpected "
                "instead of answering it; not followed."
            )
        }
        assert session.calls == [_transport_url(source)]

    async def test_missing_subreddit_redirect_matches_immediately_preceding_hop(
        self,
    ):
        source = "https://www.reddit.com/r/Python/hot.json"
        intermediate = "https://www.reddit.com/r/Rust/hot.json"
        target = "https://www.reddit.com/subreddits/search.json?q=Python"
        session = _JsonSession(
            [
                _JsonResponse(None, 302, {"location": intermediate}),
                _JsonResponse(None, 302, {"location": target}),
            ]
        )

        result = await fetch_reddit_json(source, session)

        # A same-origin target is Reddit's answer and is named as its public page; still not followed.
        assert result == {
            "error": (
                "Reddit redirects this request to https://www.reddit.com/r/Rust/hot/ "
                "instead of answering it; not followed."
            )
        }
        assert session.calls == [_transport_url(source)]

    async def test_safe_same_origin_json_redirect_is_followed_under_one_deadline(self):
        # The redirect only reorders the query; the read it lands on is the
        # recorded r/homelab listing request.
        source = "https://www.reddit.com/r/homelab/top.json?t=year&limit=10&raw_json=1"
        target = "https://www.reddit.com/r/homelab/top.json?limit=10&raw_json=1&t=year"
        listing = Recorded("listing_homelab_top_year")
        session = _JsonSession(
            [
                _JsonResponse(None, status_code=302, headers={"location": target}),
                listing,
            ]
        )
        queue = AsyncMock()

        async def enqueue(callback, *args, **_kwargs):
            return await callback(*args)

        queue.enqueue.side_effect = enqueue
        result = await fetch_reddit_json(source, session, queue)

        assert result == {"data": listing.json()}
        assert session.calls == [
            _transport_url(source),
            _transport_url(target),
        ]
        assert queue.enqueue.await_count == 2
        timeouts = [
            details[2]["timeout"] for details in session.request_details
        ]
        assert timeouts[1] <= timeouts[0]

    async def test_sticky_redirect_keeps_same_subreddit_and_bounded_thread_scope(self):
        source = (
            "https://www.reddit.com/r/Python/about/sticky.json?"
            "sort=new&limit=2&depth=1&num=1&raw_json=1"
        )
        redirect = (
            "https://www.reddit.com/r/Python/comments/abc123/"
            "sticky_title/.json"
        )
        expected_target = (
            f"{redirect}?sort=new&limit=2&depth=1&raw_json=1"
        )
        # Reddit refuses a thread's JSON to logged-out clients; the scope the
        # followed read asked for is what is under test.
        session = _JsonSession(
            [
                _JsonResponse(
                    None,
                    status_code=302,
                    headers={"location": redirect},
                ),
                wafer.RequestBlocked("reddit", _transport_url(expected_target), 403),
            ]
        )

        result = await fetch_reddit_json(source, session)

        assert result == {"error": REDDIT_REFUSED_MESSAGE, "reddit_refused": True}
        assert session.calls == [
            _transport_url(source),
            _transport_url(expected_target),
        ]

    async def test_sticky_redirect_cannot_cross_to_another_subreddit(self):
        source = (
            "https://www.reddit.com/r/Python/about/sticky.json?"
            "limit=2&raw_json=1"
        )
        redirect = (
            "https://www.reddit.com/r/Rust/comments/abc123/"
            "sticky_title/.json"
        )
        session = _JsonSession(
            [
                _JsonResponse(
                    None,
                    status_code=302,
                    headers={"location": redirect},
                )
            ]
        )

        result = await fetch_reddit_json(source, session)

        # A same-origin target is Reddit's answer and is named as its public page; still not followed.
        assert result == {
            "error": (
                "Reddit redirects this request to https://www.reddit.com/r/Rust/comments/abc123/sticky_title/ "
                "instead of answering it; not followed."
            )
        }
        assert session.calls == [_transport_url(source)]

    async def test_same_origin_redirect_cannot_substitute_another_route(self):
        source = "https://www.reddit.com/r/Python/hot.json?raw_json=1"
        target = "https://www.reddit.com/r/Python/new.json?raw_json=1"
        session = _JsonSession(
            [_JsonResponse(None, status_code=302, headers={"location": target})]
        )

        result = await fetch_reddit_json(source, session)

        # A same-origin target is Reddit's answer and is named as its public page; still not followed.
        assert result == {
            "error": (
                "Reddit redirects this request to https://www.reddit.com/r/Python/new/ "
                "instead of answering it; not followed."
            )
        }
        assert session.calls == [_transport_url(source)]

    async def test_redirected_moderator_403_cannot_trigger_oauth(self):
        source = (
            "https://www.reddit.com/r/Python/about/moderators.json?"
            "raw_json=1&limit=500"
        )
        equivalent_target = (
            "https://www.reddit.com/r/Python/about/moderators.json?"
            "limit=500&raw_json=1"
        )
        session = _JsonSession(
            [
                _JsonResponse(
                    None,
                    status_code=302,
                    headers={"location": equivalent_target},
                ),
                _JsonResponse(None, status_code=403),
            ]
        )

        with patch("fetchaller.tools.browse_reddit.reddit_limiter.defer"):
            result = await fetch_reddit_json(
                source,
                session,
                auth_required_on_403=True,
            )

        assert result == {"error": "Access forbidden by Reddit (HTTP 403)."}
        assert session.calls == [
            _transport_url(source),
            _transport_url(equivalent_target),
        ]

    @pytest.mark.parametrize(
        ("response", "message"),
        [
            (
                _JsonResponse(None, status_code=302),
                "without a Location",
            ),
            (
                _JsonResponse(
                    None,
                    status_code=302,
                    headers={
                        "location": "https://evil.example/steal.json"
                    },
                ),
                "unsafe JSON redirect",
            ),
            (
                _JsonResponse(
                    None,
                    status_code=302,
                    headers={
                        "location": "https://oauth.reddit.com/api/v1/me.json"
                    },
                ),
                "unsafe JSON redirect",
            ),
        ],
    )
    async def test_reddit_json_redirect_rejects_missing_or_cross_origin_target(
        self,
        response,
        message,
    ):
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json",
            _JsonSession([response]),
        )

        assert message in result["error"]

    async def test_reddit_json_redirect_loop_is_detected(self):
        first = "https://www.reddit.com/r/Python/hot.json?limit=250&raw_json=1"
        second = "https://www.reddit.com/r/Python/hot.json?raw_json=1&limit=250"
        session = _JsonSession(
            [
                _JsonResponse(None, 302, {"location": second}),
                _JsonResponse(None, 302, {"location": first}),
            ]
        )

        result = await fetch_reddit_json(first, session)

        assert result == {"error": "Reddit JSON redirect loop detected."}
        assert session.calls == [
            _transport_url(first),
            _transport_url(second),
        ]

    async def test_reddit_json_redirect_count_is_bounded(self):
        query_orders = [
            "a=1&b=2&c=3&d=4&e=5&f=6&g=7",
            "b=2&c=3&d=4&e=5&f=6&g=7&a=1",
            "c=3&d=4&e=5&f=6&g=7&a=1&b=2",
            "d=4&e=5&f=6&g=7&a=1&b=2&c=3",
            "e=5&f=6&g=7&a=1&b=2&c=3&d=4",
            "f=6&g=7&a=1&b=2&c=3&d=4&e=5",
            "g=7&a=1&b=2&c=3&d=4&e=5&f=6",
        ]
        source = f"https://www.reddit.com/r/Python/hot.json?{query_orders[0]}"
        responses = [
            _JsonResponse(
                None,
                302,
                {
                    "location": (
                        "https://www.reddit.com/r/Python/hot.json?"
                        f"{query_orders[index + 1]}"
                    )
                },
            )
            for index in range(6)
        ]
        session = _JsonSession(responses)

        result = await fetch_reddit_json(source, session)

        assert result == {"error": "Too many Reddit JSON redirects."}
        assert len(session.calls) == 6

    async def test_non_json_success_after_redirect_is_not_false_success(self):
        source = "https://www.reddit.com/r/Python/hot.json?limit=250&raw_json=1"
        target = "https://www.reddit.com/r/Python/hot.json?raw_json=1&limit=250"
        session = _JsonSession(
            [
                _JsonResponse(None, 302, {"location": target}),
                _NonJsonResponse("<html>not json</html>"),
            ]
        )

        result = await fetch_reddit_json(source, session)

        assert result == {"error": "Reddit returned a non-JSON response."}

    async def test_moderator_auth_requirement_is_explicit_without_fabrication(self):
        session = _JsonSession([_JsonResponse(None, status_code=403)])

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                _moderator_route(),
                max_tokens=1000,
                timeout=10,
            )

        assert "requires a logged-in account" in result["error"]
        assert "reads Reddit anonymously only" in result["error"]
        assert "No moderator names were guessed or reconstructed" in result["error"]
        assert session.calls == [
            _transport_url(
                "https://www.reddit.com/r/Python/about/moderators.json?"
                "limit=500&raw_json=1"
            )
        ]
        assert "Authorization" not in session.request_details[0][2]["headers"]

    async def test_anonymous_moderator_pagination_rejects_bad_cursor(self):
        payload = _moderators_payload()
        payload["data"]["after"] = "unsafe/cursor"
        session = _JsonSession([_JsonResponse(payload)])

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                _moderator_route(),
                max_tokens=1000,
                timeout=10,
            )

        assert result == {
            "error": (
                "Reddit moderator roster returned an invalid pagination "
                "cursor."
            )
        }
        assert session.calls == [
            _transport_url(request)
            for request in _moderator_route().requests
        ]

    def test_renderer_rejects_hybrid_moderator_child_without_dropping_it(self):
        rendered = render_reddit_route(
            _moderator_route(),
            [
                {
                    "kind": "UserList",
                    "data": {
                        "children": [
                            {
                                "name": "outer_mod",
                                "mod_permissions": ["posts"],
                                "data": {
                                    "name": "nested_mod",
                                    "mod_permissions": ["all"],
                                },
                            }
                        ]
                    },
                }
            ],
            max_tokens=1000,
        )

        assert "invalid response" in rendered
        assert "u/outer_mod" not in rendered
        assert "u/nested_mod" not in rendered

    async def test_shared_session_upgrades_solver_and_seeds_no_cookie(self):
        created = []

        class FakeSession:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.cookies = []
                created.append(self)

            def add_cookie(self, value, url):
                self.cookies.append((value, url))

        solver = object()
        await close_session()
        with patch(
            "fetchaller.tools.browse_reddit.wafer.AsyncSession",
            side_effect=FakeSession,
        ):
            initial = await _get_session()
            upgraded = await _get_session(solver)
            reused = await _get_session()
        await close_session()

        assert initial is not upgraded
        assert upgraded is reused
        assert upgraded.kwargs["browser_solver"] is solver
        assert upgraded.kwargs["max_rotations"] == 2
        # Nothing is pre-seeded: a browser's first Reddit request carries no
        # cookies, so arriving with exactly one is a scripted-client signature
        # on the request the anonymous bootstrap depends on.
        assert all(session.cookies == [] for session in created)

    async def test_reddit_session_audit_reports_wafer_bootstrap_state(self):
        class WaferSession:
            def reddit_bootstrap_state(self):
                return {
                    "attempts": 4,
                    "successes": 0,
                    "last_outcome": "verification_status",
                    "last_status": 302,
                    "last_cookie_names": ["csv", "edgebucket"],
                    "browser_attempts": 1,
                    "last_browser_outcome": "no_time_budget",
                    "last_browser_budget": 0.4,
                    "cookie_names": ["csv", "edgebucket"],
                    "has_cookie_evidence": False,
                }

        _instrument_reddit_session(WaferSession())
        audit = reddit_session_audit()

        # The named branch is the whole point: an attempt count alone cannot
        # distinguish a redirecting root from an unparseable verification page.
        assert audit["last_outcome"] == "verification_status"
        assert audit["last_status"] == 302
        assert audit["last_browser_outcome"] == "no_time_budget"
        assert audit["last_browser_budget"] == 0.4
        # Historical evidence-log keys stay stable across the wafer upgrade.
        assert audit["bootstrap_network_attempts"] == 4
        assert audit["hydrated_cookie_count"] == 2
        assert audit["hydrated_anonymous"] == 0
        await close_session()

    async def test_reddit_session_audit_reports_established_hydration(self):
        class WarmWaferSession:
            def reddit_bootstrap_state(self):
                return {
                    "attempts": 0,
                    "successes": 0,
                    "last_outcome": None,
                    "last_status": None,
                    "last_cookie_names": [],
                    "browser_attempts": 0,
                    "last_browser_outcome": None,
                    "last_browser_budget": None,
                    "cookie_names": ["csv", "loid", "token_v2"],
                    "has_cookie_evidence": True,
                }

        _instrument_reddit_session(WarmWaferSession())
        audit = reddit_session_audit()

        # A warm cache is hydrated before any request, which the old
        # observed-cookies metric reported as zero.
        assert audit["hydrated_anonymous"] == 1
        assert audit["hydrated_cookie_count"] == 3
        assert audit["bootstrap_network_attempts"] == 0
        await close_session()

    async def test_reddit_session_audit_fails_closed_without_wafer_state(self):
        class IncompatibleSession:
            pass

        _instrument_reddit_session(IncompatibleSession())

        assert reddit_session_audit() is None
        await close_session()

    def test_collection_transport_allowlist_is_exact(self):
        endpoint = (
            "https://www.reddit.com/api/v1/collections/collection?"
            "collection_id=36910c41-231f-45ea-8057-a4e061048541"
            "&include_links=true&raw_json=1"
        )

        assert _validated_reddit_json_url(endpoint) is not None
        assert _validated_reddit_json_url(endpoint + "&extra=true") is None
        assert (
            _validated_reddit_json_url(
                endpoint.replace("include_links=true", "include_links=false")
            )
            is None
        )
        assert (
            _validated_reddit_json_url(
                endpoint.replace(
                    "36910c41-231f-45ea-8057-a4e061048541",
                    "not-a-uuid",
                )
            )
            is None
        )

    def test_json_transport_uses_api_origin_without_expanding_public_input(self):
        canonical = (
            "https://www.reddit.com/r/Python/hot.json?"
            "limit=25&raw_json=1"
        )
        transport = (
            "https://api.reddit.com/r/Python/hot.json?"
            "limit=25&raw_json=1"
        )

        assert _validated_reddit_json_url(canonical) is not None
        assert _reddit_json_transport_url(canonical) == transport
        assert _validated_reddit_json_url(transport) is None
        assert _validated_reddit_json_url(transport, transport=True) is not None

    @pytest.mark.parametrize(
        "children",
        [
            [_post(id="post1", title="Current post one")],
            [
                _post(id="post1", title="Current post one"),
                _post(id="other", title="Substituted post"),
            ],
            [
                _post(id="post1", title="Current post one"),
                _post(id="post1", title="Duplicate post"),
            ],
        ],
    )
    async def test_collection_rejects_incomplete_or_substituted_hydration(
        self,
        children,
    ):
        session = _JsonSession(
            [
                _JsonResponse(
                    {
                        "title": "Collection",
                        "description": "",
                        "link_ids": ["t3_post1", "t3_post2"],
                    }
                ),
                _JsonResponse(
                    {
                        "kind": "Listing",
                        "data": {"children": children},
                    }
                ),
            ]
        )
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/collection/"
            "33333333-3333-4333-8333-333333333333/"
        )
        assert route is not None

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=10_000,
                timeout=10,
            )

        assert result["error"].startswith(
            "Reddit collection is unavailable: current post hydration "
        )
        assert "content" not in result

    @pytest.mark.parametrize(
        "response",
        [
            _JsonResponse(None, status_code=500),
            _NonJsonResponse(None),
            _JsonResponse({}),
        ],
    )
    async def test_collection_metadata_failure_is_explicit_not_an_empty_collection(
        self,
        response,
    ):
        session = _JsonSession([response])
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/collection/"
            "22222222-2222-4222-8222-222222222222/"
        )
        assert route is not None

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=1000,
                timeout=10,
            )

        # Reddit retired post collections; its own failure is the answer. One
        # read, no archive lookup, and never an empty collection.
        assert result["error"]
        assert len(result["error"]) < 400
        assert "content" not in result
        assert "0 items returned" not in result["error"]
        assert session.calls == [_transport_url(route.requests[0])]

    async def test_all_independent_profile_legs_failing_is_a_tool_error(self):
        session = _JsonSession(
            [_JsonResponse(None, status_code=500) for _ in range(5)]
        )
        route = route_reddit_url("https://www.reddit.com/user/alice/")
        assert route is not None

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=5000,
                timeout=10,
            )

        assert result["error"].startswith("All Reddit data sources were unavailable")

    async def test_queue_timeout_becomes_a_clean_tool_error(self):
        queue = AsyncMock()
        queue.enqueue.side_effect = TimeoutError

        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json?limit=1",
            _JsonSession([]),
            queue,
            timeout=3,
        )

        assert result == {"error": "Request timed out (3s limit)"}

    async def test_direct_mapped_fetch_uses_process_wide_limiter_for_every_leg(self):
        # u/Unidan has no profile document, so its about page is two reads:
        # the profile, then the account's cake day.
        session = _JsonSession(
            [Recorded("profile_unidan"), Recorded("profile_unidan_cake_day")]
        )
        route = route_reddit_url("https://www.reddit.com/user/Unidan/about/")
        assert route is not None

        with (
            patch("fetchaller.tools.reddit_fetch._get_session", AsyncMock(return_value=session)),
            patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()) as wait,
        ):
            result = await fetch_mapped_reddit(route, max_tokens=1000, timeout=10)

        assert result["content_type"] == "markdown"
        assert "# u/Unidan" in result["content"]
        assert wait.await_count == 2

    async def test_browse_and_search_keep_current_tools_and_new_links(self):
        browse_session = _JsonSession([Recorded("listing_homelab_top_year")])
        search_session = _JsonSession([Recorded("search_python_asyncio_new")])

        with patch("fetchaller.tools.browse_reddit._get_session", AsyncMock(return_value=browse_session)):
            browsed = await browse_reddit("homelab", sort="top", time="year", limit=10)
        with patch("fetchaller.tools.search_reddit._get_session", AsyncMock(return_value=search_session)):
            searched = await search_reddit("asyncio", subreddit="Python", sort="new", limit=10)

        assert browsed["content"].startswith("r/homelab · top · 10 posts")
        assert "APC appreciation post" in browsed["content"]
        assert "[Next page: after=t3_1uso8u1]" in browsed["content"]
        assert "Internals of Asyncio" in searched["content"]
        assert "r/Python" in searched["content"]
        assert "[Next page: after=OQ==]" in searched["content"]
        assert "https://www.reddit.com/" in browsed["content"] + searched["content"]
        assert "old.reddit.com" not in browsed["content"] + searched["content"]
        # Post search is the app's SearchPosts read, never REST search.json.
        method, url, kwargs = search_session.request_details[0]
        assert (method, url) == ("POST", "https://gql-fed.reddit.com/")
        assert kwargs["json"]["operationName"] == "SearchPosts"
        assert kwargs["json"]["variables"]["query"] == "asyncio"
        assert "headers" not in kwargs

    async def test_search_reddit_scopes_and_pages_the_app_search(self):
        session = _JsonSession([Recorded("search_python_asyncio_new")])
        with patch(
            "fetchaller.tools.search_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await search_reddit(
                "asyncio",
                subreddit="Python",
                sort="new",
                limit=10,
            )

        content = result["content"]
        # Reddit's appliedFilters confirm the r/Python restriction.
        assert content.startswith('Search: "asyncio" in r/Python · new · all · 10 results')
        assert "1. Internals of Asyncio" in content
        assert content.rstrip().endswith("[Next page: after=OQ==]")
        variables = session.request_details[0][2]["json"]["variables"]
        assert variables["sort"] == "NEW"
        assert variables["pageSize"] == 10
        assert "afterCursor" not in variables
        assert variables["filters"] == [
            {"key": "time_range", "value": "all"},
            {"key": "subreddit_names", "value": "Python"},
            {"key": "nsfw", "value": "0"},
        ]

    async def test_search_reddit_reads_a_restriction_named_only_in_applied_state(self):
        session = _JsonSession([Recorded("search_macapps_scope_in_state")])
        with patch("fetchaller.tools.search_reddit._get_session", AsyncMock(return_value=session)):
            result = await search_reddit("window manager", subreddit="macapps", limit=3)

        assert result["content"].startswith('Search: "window manager" in r/macapps · relevance · all · 3 results\n')
        # A post with a picture or a link can carry text too.
        assert "> **Problem:** Managing lots of windows on macOS" in result["content"]

    async def test_any_sort_but_relevance_asks_reddit_for_every_word(self):
        """Reddit matches any of a query's words, so its newest posts for two words were mostly unrelated."""

        session = _JsonSession(
            [Recorded("search_python_async_database_new"), Recorded("search_every_word_nothing_new")]
        )
        with patch("fetchaller.tools.search_reddit._get_session", AsyncMock(return_value=session)):
            found = await search_reddit("async database", subreddit="Python", sort="new", limit=3)
            nothing = await search_reddit("zxqvkj eBay wombat", sort="new", limit=3)

        assert found["content"].startswith(
            'Search: "async database" in r/Python · new · all · 3 results · asked for every word\n'
        )
        assert "SQLite in Production" in found["content"]
        assert nothing["content"] == (
            'Search: "zxqvkj eBay wombat" · new · all · No results found when asking for every word; '
            "sort by relevance for posts with some of them"
        )

    @pytest.mark.parametrize(
        ("query", "asked"),
        [
            ('"Browse API"  eBay & key', '"Browse API" AND eBay AND key'),
            ("Star Wars: Outlaws (2024)", "Star AND Wars AND Outlaws AND 2024"),
            ("3:2 monitor", '"3:2" AND monitor'),
            ("asyncio", "asyncio"),
            ("rust OR go", "rust OR go"),
            ("title:rust axum", "title:rust axum"),
            ("rust -axum", "rust -axum"),
            ('rust "axum', 'rust "axum'),
        ],
    )
    async def test_a_query_in_reddits_own_syntax_is_sent_as_typed(self, query, asked):
        session = _JsonSession([_GqlResponse(_search_answer([]))])
        with patch("fetchaller.tools.search_reddit._get_session", AsyncMock(return_value=session)):
            result = await search_reddit(query, sort="top")

        assert session.request_details[0][2]["json"]["variables"]["query"] == asked
        assert ("every word" in result["content"]) is (asked != query)

    async def test_search_reddit_rejects_a_post_from_outside_the_community(self):
        answer = _search_answer(
            [_gql_post("post1", "Elsewhere", subreddit="Python")],
            applied=[("subreddit_names", "macapps")],
        )
        session = _JsonSession([_GqlResponse(answer)])
        with patch("fetchaller.tools.search_reddit._get_session", AsyncMock(return_value=session)):
            result = await search_reddit("window manager", subreddit="macapps")

        assert "did not confirm the r/macapps restriction" in result["error"]

    async def _fetch_search(self, url: str, responses: list) -> tuple[dict, _JsonSession]:
        route = route_reddit_url(url)
        assert route is not None and route.kind == "search"
        session = _JsonSession(responses)
        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)
        return result, session

    async def test_fetch_post_search_pages_by_its_own_cursor(self):
        result, session = await self._fetch_search(
            "https://www.reddit.com/r/Python/search/?q=asyncio&sort=new&limit=10",
            [Recorded("search_python_asyncio_new")],
        )

        content = result["content"]
        assert content.startswith(
            "# r/Python · asyncio · sort new · time all · type link\n\n10 items returned"
        )
        assert "Internals of Asyncio" in content
        assert (
            "[Next page: https://www.reddit.com/r/Python/search/?q=asyncio&sort=new"
            "&limit=10&after=OQ%3D%3D&count=10]"
        ) in content
        assert [method for method, _url, _kwargs in session.request_details] == ["POST"]

        follow = route_reddit_url(
            "https://www.reddit.com/r/Python/search/?q=asyncio&sort=new&limit=10"
            "&after=OQ%3D%3D&count=10"
        )
        assert follow is not None
        assert follow.requests[0].variables["afterCursor"] == "OQ=="

    async def test_fetch_post_search_names_a_refusal(self):
        result, _session = await self._fetch_search(
            "https://www.reddit.com/search/?q=asyncio",
            [_GqlResponse(None, 403)],
        )

        assert "error" in result

    async def test_browse_new_is_the_app_feed_hydrated_by_id(self):
        # Recorded 2026-12-11: the feed's first page held six posts and a
        # community-recommendation carousel, so ten posts took its next page.
        posts = Recorded("feed_python_new_10_posts")
        session = _JsonSession(
            [Recorded("feed_python_new_10"), Recorded("feed_python_new_10_page2"), posts]
        )
        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()),
        ):
            result = await browse_reddit("Python", sort="new", limit=10, timeout=60)

        content = result["content"]
        assert content.startswith("r/Python · new · 10 posts")
        # Feed order; the community-recommendation carousel the feed carries
        # between two posts is not a post.
        titles = [node["postTitle"] for node in posts.json()["data"]["postsInfoByIds"]]
        positions = [content.index(title) for title in titles]
        assert positions == sorted(positions)
        # The second page held more than were asked for: the next page starts
        # after the tenth post shown, not after the page's own cursor.
        assert "[Next page: after=t3_1yfmntb]" in content
        calls = [kwargs["json"] for _method, _url, kwargs in session.request_details]
        assert [call["operationName"] for call in calls] == [
            "SubredditFeedSdui",
            "SubredditFeedSdui",
            "PostsByIds",
        ]
        assert calls[0]["variables"] == {"sort": "NEW", "subredditName": "Python"}
        # The first page's end cursor: its last post, t3_1yhj2op.
        assert calls[1]["variables"]["after"] == base64.b64encode(b"t3_1yhj2op").decode()
        assert calls[2]["variables"] == {
            "ids": [
                "t3_1yi5yv2", "t3_1yi2t1s", "t3_1yhxdhi", "t3_1yhqmes", "t3_1yhpeoy",
                "t3_1yhj2op", "t3_1yh4q76", "t3_1yg93fr", "t3_1yg3dpf", "t3_1yfmntb",
            ]
        }

    async def test_fetch_new_is_the_feed_and_pages_by_fullname(self):
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/new/?limit=2&after=t3_zz9"
        )
        assert route is not None and route.kind == "listing"
        assert route.requests == (
            RedditGraphQLRequest(
                "SubredditFeedSdui",
                '{"after":"'
                + base64.b64encode(b"t3_zz9").decode()
                + '","sort":"NEW","subredditName":"Python"}',
            ),
        )
        result, _session = await _fetch_recorded(
            "https://www.reddit.com/r/Python/new/?limit=5",
            "feed_python_new",
            "feed_python_new_posts",
            max_tokens=5_000,
        )

        content = result["content"]
        assert content.startswith("# r/Python · new\n\n5 items returned")
        # The feed listed a sixth post; five were asked for, so the next page
        # starts after the last one shown.
        assert "comments/1yg3dpf/" not in content
        assert (
            "[Next page: https://www.reddit.com/r/Python/new/?limit=5&after=t3_1yg93fr&count=5]"
        ) in content

    def test_feed_routes_only_single_communities(self):
        for url in (
            "https://www.reddit.com/r/Python/rising/",
            "https://www.reddit.com/r/Python/new/",
        ):
            route = route_reddit_url(url)
            assert route is not None
            assert route.requests[0].operation == "SubredditFeedSdui", url
        # The feed takes one community: combos and r/popular stay REST, and
        # Reddit's own answer for them is what is reported.
        for url in (
            "https://www.reddit.com/r/Python+learnpython/new/",
            "https://www.reddit.com/r/popular/new/",
            "https://www.reddit.com/new/",
            "https://www.reddit.com/r/Python/hot/",
            "https://www.reddit.com/r/Python/top/?t=week",
            "https://www.reddit.com/r/Python/randomrising/",
        ):
            route = route_reddit_url(url)
            assert route is not None
            assert isinstance(route.requests[0], str), url

    @pytest.mark.parametrize("subreddit", ["all", "popular"])
    async def test_browse_sitewide_new_stays_a_rest_listing(self, subreddit):
        # Only the request is under test; Reddit's answer is stood in for by a
        # status-only refusal.
        session = _JsonSession([_JsonResponse(None, status_code=403)])
        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=session),
            ),
            patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()),
        ):
            await browse_reddit(subreddit, sort="new", limit=1)

        assert len(session.calls) == 1
        assert session.request_details[0][0] == "GET"
        assert urlparse(session.request_details[0][1]).path.endswith(f"/r/{subreddit}/new.json")

    async def test_browse_feed_rejects_a_cursor_that_is_not_a_post(self):
        session = _JsonSession([])
        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            result = await browse_reddit("Python", sort="new", after="t1_abc123")

        assert result == {"error": "Invalid Reddit pagination cursor"}
        assert not session.calls

    def test_search_scopes_search_posts_cannot_express_fall_back(self):
        names = [f"ab{index}" for index in range(21)]
        for url in (
            "https://www.reddit.com/r/_abc/search/?q=x",
            "https://www.reddit.com/r/" + "+".join(names) + "/search/?q=x",
        ):
            route = route_reddit_url(url)
            assert route is not None and route.kind == "html_fallback", url
        route = route_reddit_url(
            "https://www.reddit.com/r/" + "+".join(names[:20]) + "/search/?q=x"
        )
        assert route is not None and route.requests[0].operation == "SearchPosts"

    async def test_fetch_feed_refuses_a_backward_cursor(self):
        route = route_reddit_url("https://www.reddit.com/r/Python/new/?before=t3_aa1")
        assert route is not None
        session = _JsonSession([])
        with patch(
            "fetchaller.tools.reddit_fetch._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert "a `before` cursor cannot be followed" in result["error"]
        assert not session.calls

    async def test_subreddit_randomrising_refusal_points_to_rising(self):
        route = route_reddit_url("https://www.reddit.com/r/Python/randomrising/")
        assert route is not None
        session = _JsonSession([_JsonResponse(None, 403)])
        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit._is_refused_response",
                lambda response: True,
            ),
            patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert result["reddit_refused"] is True
        assert "https://www.reddit.com/r/Python/rising/" in result["error"]

    def test_wiki_page_html_is_the_page_body_and_its_last_revision(self):
        page = parse_reddit_wiki_page_html(
            Recorded("wiki_python_index_page").text, "Python", "index"
        )

        assert page is not None and page["kind"] == "wikipage"
        data = page["data"]
        # Reddit's relative link is made absolute.
        assert data["content_md"].startswith(
            "# Welcome to [r/Python](https://www.reddit.com/r/Python)"
        )
        assert "[Python](https://www.python.org/)" in data["content_md"]
        assert data["revision_by"] == {"data": {"name": "IAmKindOfCreative"}}
        assert data["revision_date"] == 1603402766.0
        assert data["_fetchaller_wiki_source"] == "html"
        assert "revision_id" not in data and "reason" not in data

    def test_wiki_page_html_never_renders_script_style_or_template(self):
        # Attack input: a wiki body carrying executable and inert markup.
        hostile = (
            '<html><body><shreddit-app routename="subreddit_wiki" pagetype="community_wiki">'
            '<div id="canonical-url-updater" value="https://www.reddit.com/r/Python/wiki/index/"></div>'
            '<main id="main-content"><div class="md wiki"><h1>Welcome</h1><p>Read the rules.</p>'
            "<script>evil_script()</script><style>.evil_style{}</style>"
            "<template><p>evil_template</p></template></div></main>"
            "</shreddit-app></body></html>"
        )

        page = parse_reddit_wiki_page_html(hostile, "Python", "index")

        assert page is not None
        content = page["data"]["content_md"]
        assert content.startswith("# Welcome")
        assert "Read the rules." in content
        assert "evil" not in content

    def test_wiki_page_html_rejects_what_is_not_the_asked_page(self):
        # A page that does not exist (recorded 2026-12-11) is reported missing.
        missing = Recorded("wiki_python_doesnotexist_page").text
        assert parse_reddit_wiki_page_html(missing, "Python", "doesnotexist") == {"missing": True}
        index = Recorded("wiki_python_index_page").text
        # Another page's document, another community's, or another route.
        assert parse_reddit_wiki_page_html(index, "Python", "faq") is None
        assert parse_reddit_wiki_page_html(index, "Java", "index") is None
        assert parse_reddit_wiki_page_html(
            Recorded("wiki_python_pages_page").text, "Python", "pages"
        ) is None

    def test_wiki_revisions_are_the_page_history(self):
        answer = Recorded("wiki_python_index_revisions").json()

        listing = parse_reddit_wiki_revisions(answer, "Python", "index")
        children = listing["data"]["children"]
        assert [child["data"]["author"]["data"]["name"] for child in children] == [
            "IAmKindOfCreative",
            *["Andrew_Shay"] * 4,
        ]
        assert children[0] == {
            "kind": "WikiRevision",
            "data": {
                "id": "WikiRevision_0eb54803-14af-11eb-8903-0e3e3e317287",
                "page": "index",
                "author": {"data": {"name": "IAmKindOfCreative"}},
                "timestamp": 1603402766.0,
                "reason": "Added link to flair description and flair filtering tutorial",
            },
        }
        # Reddit says there is no later page, so none is offered; its end
        # cursor is still the shape a later page's would be.
        assert listing["data"]["after"] is None
        end = answer["data"]["subreddit"]["wiki"]["recentRevisions"]["pageInfo"]["endCursor"]
        assert valid_wiki_revision_cursor(end)
        assert not valid_wiki_revision_cursor("OQ==")
        assert not valid_wiki_revision_cursor("WikiRevision_0eb54803-14af-11eb-8903-0e3e3e317287")
        # The answer is r/Python's index history: not another page's, not
        # another community's.
        assert parse_reddit_wiki_revisions(answer, "Python", "flair") is None
        assert parse_reddit_wiki_revisions(answer, "Java", "index") is None
        # Malformed: a later page whose cursor is not Reddit's revision cursor
        # rejects the whole answer rather than offering it.
        bad_cursor = {
            "data": {
                "subreddit": {
                    "__typename": "Subreddit",
                    "name": "Python",
                    "wiki": {
                        "recentRevisions": {
                            "edges": [],
                            "pageInfo": {"hasNextPage": True, "endCursor": "OQ=="},
                        }
                    },
                }
            }
        }
        assert parse_reddit_wiki_revisions(bad_cursor, "Python", "index") is None

        rendered = render_reddit_route(
            RedditRoute(
                "https://www.reddit.com/r/Python/wiki/revisions/index/",
                "wiki_revisions",
                subreddit="Python",
                label="index",
            ),
            [listing],
            max_tokens=5_000,
        )
        assert "u/IAmKindOfCreative" in rendered
        assert "Next page" not in rendered

    async def test_fetch_wiki_page_reads_the_rendered_page(self):
        route = route_reddit_url("https://www.reddit.com/r/Python/wiki/index/")
        assert route is not None and route.kind == "wiki"
        result, session = await _fetch_recorded(
            "https://www.reddit.com/r/Python/wiki/index/",
            "wiki_python_index_page",
            max_tokens=5_000,
        )

        content = result["content"]
        assert content.startswith("# r/Python wiki · index")
        assert "revised by u/IAmKindOfCreative · 2020-10-22 21:39 UTC" in content
        assert "converted from the page's HTML" in content
        assert "Welcome to [r/Python](https://www.reddit.com/r/Python)" in content
        assert session.calls == ["https://www.reddit.com/r/Python/wiki/index/"]

    async def test_fetch_wiki_revisions_posts_the_page_with_the_sessions_csrf(self):
        route = route_reddit_url("https://www.reddit.com/r/Python/wiki/revisions/index/")
        assert route is not None and route.kind == "wiki_revisions"
        # The session already holds New Reddit's CSRF cookie, so the history
        # is one POST: the recorded one.
        result, session = await _fetch_recorded(
            "https://www.reddit.com/r/Python/wiki/revisions/index/",
            "wiki_python_index_revisions",
            max_tokens=5_000,
        )

        assert result["content"].startswith("# Wiki revisions for r/Python · index")
        assert "5 revisions returned" in result["content"]
        method, url, kwargs = session.request_details[0]
        assert (method, url) == ("POST", "https://www.reddit.com/svc/shreddit/graphql")
        assert kwargs["json"] == {
            "operation": "WikiPageRevisionsV2",
            "variables": {"subredditName": "Python", "wikiPageName": "index"},
            "csrf_token": RECORDED_CSRF,
        }
        assert kwargs["headers"]["Origin"] == "https://www.reddit.com"
        assert "Authorization" not in kwargs["headers"]

    async def test_fetch_wiki_revisions_seeds_csrf_with_the_page_first(self):
        route = route_reddit_url("https://www.reddit.com/r/Python/wiki/revisions/index/")
        assert route is not None

        class _Unseeded(_JsonSession):
            """No CSRF cookie until New Reddit has served a document."""

            def get_cookie(self, name, url):
                self.cookie_lookups.append((name, url))
                return _CSRF_TOKEN if self.calls and name == "csrf_token" else None

        # The page answer is status-only; the POST is the recorded one.
        session = _Unseeded(
            [_HtmlResponse(""), Recorded("wiki_python_index_revisions")]
        )
        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch("fetchaller.tools.reddit_fetch.reddit_limiter.wait", AsyncMock()),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert "5 revisions returned" in result["content"]
        assert [(method, url) for method, url, _kwargs in session.request_details] == [
            ("GET", "https://www.reddit.com/r/Python/wiki/revisions/index/"),
            ("POST", "https://www.reddit.com/svc/shreddit/graphql"),
        ]
        assert "Authorization" not in session.request_details[0][2]["headers"]
        assert not session.responses

    async def test_fetch_wiki_revisions_forwards_the_callers_after_cursor(self):
        # Reddit's own cursor from the recorded history; the POST's answer is
        # a transport timeout, since only the request it carries is asserted.
        cursor = Recorded("wiki_python_index_revisions").json()["data"]["subreddit"][
            "wiki"
        ]["recentRevisions"]["pageInfo"]["endCursor"]
        route = route_reddit_url(
            "https://www.reddit.com/r/Python/wiki/revisions/index/?after="
            + quote(cursor, safe="")
        )
        assert route is not None and route.kind == "wiki_revisions"
        session = _JsonSession([wafer.WaferTimeout(_GRAPHQL_URL, 0)])
        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch("fetchaller.tools.reddit_fetch.reddit_limiter.wait", AsyncMock()),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert result == {"error": "Request timed out."}
        method, url, kwargs = session.request_details[0]
        assert (method, url) == ("POST", _GRAPHQL_URL)
        assert kwargs["json"]["variables"] == {
            "subredditName": "Python",
            "wikiPageName": "index",
            "after": cursor,
        }

    @pytest.mark.parametrize(
        ("url", "hint"),
        [
            ("https://www.reddit.com/r/Python/wiki/index/?v=abc123", "ignores ?v="),
            ("https://www.reddit.com/r/Python/wiki/index/?v=abc&v2=def", "ignores ?v="),
            ("https://www.reddit.com/r/Python/wiki/revisions/", "one page at a time"),
            (
                "https://www.reddit.com/r/Python/wiki/discussions/index/",
                "no logged-out source for the posts",
            ),
        ],
    )
    async def test_refused_wiki_reads_say_what_is_still_readable(self, url, hint):
        route = route_reddit_url(url)
        assert route is not None
        session = _JsonSession([_JsonResponse(None, 403), _JsonResponse(None, 403)])
        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit._is_refused_response",
                lambda response: True,
            ),
            patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert result["reddit_refused"] is True
        assert hint in result["error"]

    @pytest.mark.parametrize(
        "answer",
        [_search_answer([None])],
    )
    async def test_search_reddit_never_renders_a_degraded_answer(self, answer):
        session = _JsonSession([_GqlResponse(answer)])
        with patch(
            "fetchaller.tools.search_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            searched = await search_reddit("asyncio", limit=1)

        assert "error" in searched
        assert "Fine" not in str(searched)

    async def test_browse_feed_timeout_says_how_long_to_allow(self):
        async def slow(*_args, **_kwargs):
            return {"error": "Request timed out (10s limit)"}

        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=_JsonSession([])),
            ),
            patch("fetchaller.tools.browse_reddit.fetch_reddit_graphql", slow),
        ):
            result = await browse_reddit("Python", sort="new", timeout=10)

        assert "two Reddit reads up to six seconds apart" in result["error"]
        assert "allow a timeout of 20 or more" in result["error"]

    @pytest.mark.parametrize(
        ("url", "message"),
        [
            ("https://www.reddit.com/search/?q=x&after=t3_abc123", "not one"),
            ("https://www.reddit.com/search/?q=x&before=OQ%3D%3D", "pages forward only"),
            (
                "https://www.reddit.com/search/?q=x&type=link,sr&after=OQ%3D%3D",
                "cannot share a page cursor",
            ),
            ("https://www.reddit.com/r/Python/new/?after=t1_abc123", "this `after` is not one"),
            (
                "https://www.reddit.com/r/Python/wiki/revisions/index/"
                "?after=WikiRevision_0eb54803-14af-11eb-8903-0e3e3e317287",
                "this `after` is not one",
            ),
            (
                "https://www.reddit.com/r/Python/wiki/revisions/index/?before=x",
                "pages forward only",
            ),
        ],
    )
    async def test_an_unfollowable_cursor_is_never_read_as_page_one(self, url, message):
        route = route_reddit_url(url)
        assert route is not None
        session = _JsonSession([])
        with patch(
            "fetchaller.tools.reddit_fetch._get_session",
            AsyncMock(return_value=session),
        ):
            result = await fetch_mapped_reddit(route, max_tokens=5_000, timeout=30)

        assert message in result["error"]
        assert not session.calls

    async def test_search_reddit_reports_a_refusal(self):
        refused = _JsonSession([_GqlResponse(None, 403)])
        with patch(
            "fetchaller.tools.search_reddit._get_session",
            AsyncMock(return_value=refused),
        ):
            blocked = await search_reddit("asyncio")
        assert "error" in blocked

    async def test_browse_and_search_reject_unreachable_input_cursors(self):
        browse_session = _JsonSession([])
        search_session = _JsonSession([])

        with patch(
            "fetchaller.tools.browse_reddit._get_session",
            AsyncMock(return_value=browse_session),
        ):
            browsed = await browse_reddit(
                "Python",
                after="unsafe/cursor",
            )
        with patch(
            "fetchaller.tools.search_reddit._get_session",
            AsyncMock(return_value=search_session),
        ):
            searched = await search_reddit(
                "asyncio",
                after="unsafe/cursor",
            )
            overlong = await search_reddit("x" * 513)

        assert browsed == {"error": "Invalid Reddit pagination cursor"}
        assert searched == {"error": "Invalid Reddit search pagination cursor"}
        assert overlong == {"error": "Query must be 512 characters or fewer"}
        assert not browse_session.calls
        assert not search_session.calls

    async def test_browse_and_search_name_invalid_returned_cursors(self):
        payload = {
            "data": {
                "children": [_post()],
                "after": "unsafe/cursor",
            }
        }
        browse_session = _JsonSession([_JsonResponse(payload)])
        search_session = _JsonSession(
            [
                _GqlResponse(
                    _search_answer(
                        [_gql_post("post1", "A compact Reddit post")],
                        has_next=True,
                        end_cursor="unsafe/cursor",
                    )
                )
            ]
        )

        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=browse_session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            browsed = await browse_reddit("Python", limit=1)
            with patch(
                "fetchaller.tools.search_reddit._get_session",
                AsyncMock(return_value=search_session),
            ):
                searched = await search_reddit("asyncio", limit=1)

        marker = (
            "Next page unavailable: Reddit returned an invalid pagination "
            "cursor"
        )
        assert marker in browsed["content"]
        assert "after=unsafe" not in browsed["content"]
        # A search page with a malformed cursor is an error, never a page
        # that silently has no continuation.
        assert searched == {
            "error": "Reddit's post search returned an invalid page cursor."
        }

    async def test_direct_browse_and_search_share_process_limiter(self):
        browse_session = _JsonSession([Recorded("listing_homelab_top_year")])
        search_session = _JsonSession([Recorded("search_python_asyncio_new")])

        with (
            patch("fetchaller.tools.browse_reddit._get_session", AsyncMock(return_value=browse_session)),
            patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()) as wait,
        ):
            browsed = await browse_reddit("homelab", sort="top", time="year", limit=10)
            with patch(
                "fetchaller.tools.search_reddit._get_session",
                AsyncMock(return_value=search_session),
            ):
                searched = await search_reddit("asyncio", subreddit="Python", sort="new", limit=10)

        assert "content" in browsed and "content" in searched
        assert wait.await_count == 2

    @pytest.mark.parametrize(
        "payload",
        [
            {},
            [],
            {"data": []},
            {"data": {"children": [None]}},
            {"data": {"children": [{"kind": "t3", "data": []}]}},
            {"data": {"children": [{"kind": "t3", "data": {}}]}},
            {"data": {"children": [{"kind": "t1", "data": _post()["data"]}]}},
            {
                "data": {
                    "children": [
                        _post(gallery_data={"items": [{"media_id": []}]})
                    ]
                }
            },
        ],
    )
    async def test_direct_tools_never_render_malformed_json_as_empty(
        self,
        payload,
    ):
        browse_session = _JsonSession([_JsonResponse(payload)])

        with (
            patch(
                "fetchaller.tools.browse_reddit._get_session",
                AsyncMock(return_value=browse_session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            browsed = await browse_reddit("Python", limit=1)

        assert browsed == {
            "error": "Reddit returned an invalid listing response"
        }

    @pytest.mark.parametrize(
        ("answer", "error"),
        [
            ({}, "Reddit's SearchPosts read failed: no data."),
            ({"data": None}, "Reddit's SearchPosts read failed: no data."),
            ({"data": {"search": {"general": {"posts": {"edges": {}}}}}}, "Reddit's post search failed."),
            (
                _search_answer([{"__typename": "SubredditPost", "id": "t3_x1"}]),
                "Reddit's post search returned an invalid post.",
            ),
            (
                _search_answer([_gql_post("post1", "Fine", id="t1_notapost")]),
                "Reddit's post search returned an invalid post.",
            ),
            (
                _search_answer([_gql_post("post1", "Fine")], has_next=True, end_cursor=None),
                "Reddit's post search returned an invalid page cursor.",
            ),
        ],
    )
    async def test_search_reddit_never_renders_malformed_graphql_as_empty(
        self,
        answer,
        error,
    ):
        session = _JsonSession([_GqlResponse(answer)])
        with patch(
            "fetchaller.tools.search_reddit._get_session",
            AsyncMock(return_value=session),
        ):
            searched = await search_reddit("asyncio", limit=1)

        assert searched == {"error": error}

    @pytest.mark.parametrize("value", ["poll", 5, []])
    def test_malformed_structured_post_fields_are_still_rejected(self, value):
        route = RedditRoute("https://www.reddit.com/hot/", "listing")
        listing = {
            "kind": "Listing",
            "data": {"children": [_post(poll_data=value)]},
        }

        assert _payload_schema_error(route, 0, listing) is not None

    @pytest.mark.parametrize(
        ("route", "payload"),
        [
            (
                RedditRoute("https://www.reddit.com/hot/", "listing"),
                {"data": {"children": [{"kind": "t3", "data": {}}]}},
            ),
            (
                RedditRoute("https://www.reddit.com/hot/", "listing"),
                {
                    "data": {
                        "children": [
                            _post(
                                gallery_data={
                                    "items": [{"media_id": []}]
                                }
                            )
                        ]
                    }
                },
            ),
            (
                RedditRoute("https://www.reddit.com/comments/post1/", "thread"),
                [
                    {"data": {"children": []}},
                    {"data": {"children": []}},
                ],
            ),
            (
                RedditRoute("https://www.reddit.com/comments/post1/", "thread"),
                _thread(
                    _post(),
                    [
                        _comment(
                            "comment1",
                            "root",
                            replies=[
                                {
                                    "kind": "t1",
                                    "data": {},
                                }
                            ],
                        )
                    ],
                ),
            ),
            (
                RedditRoute("https://www.reddit.com/search/", "search"),
                {"data": {"children": [{"kind": "mystery", "data": {}}]}},
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/user/alice/trophies/",
                    "trophies",
                ),
                {"data": {"trophies": [{"data": {}}]}},
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/user/alice/m/code/about/",
                    "multi_about",
                ),
                {
                    "data": {
                        "display_name": "code",
                        "subreddits": [{}],
                    }
                },
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/r/Python/about/rules/",
                    "rules",
                ),
                {"rules": [{}], "site_rules": []},
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/r/Python/wiki/pages/",
                    "wiki_pages",
                ),
                {
                    "kind": "wikipagelisting",
                    "data": ["../private"],
                },
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/live/abc123/contributors/",
                    "live_contributors",
                ),
                {"data": {"children": [{}]}},
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/api/morechildren",
                    "morechildren",
                ),
                {
                    "json": {
                        "data": {
                            "things": [{"kind": "t1", "data": {}}]
                        }
                    }
                },
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/r/Python/collection/id/",
                    "collection",
                ),
                {"link_ids": ["t1_not_a_post"]},
            ),
            (
                RedditRoute(
                    "https://www.reddit.com/related/post1/",
                    "related",
                ),
                {"data": {"children": []}},
            ),
        ],
    )
    def test_mapped_schemas_reject_semantically_malformed_2xx(
        self,
        route,
        payload,
    ):
        error = _payload_schema_error(route, 0, payload)

        assert error is not None
        assert "invalid" in error

    @pytest.mark.parametrize(
        ("kind", "index"),
        [
            ("listing", 0),
            ("thread", 0),
            ("user_profile", 0),
            ("user_profile", 1),
            ("user_profile", 2),
            ("user_profile", 3),
            # index 4 (moderated communities) is deliberately absent: Reddit
            # answers a bare `{}` for an account that moderates nothing, so an
            # empty object is a real result there rather than an unstructured
            # 2xx. See test_empty_moderated_subreddits_is_not_malformed.
            ("user_about", 0),
            ("subreddit_about", 0),
            ("rules", 0),
            ("wiki", 0),
            ("wiki_diff", 0),
            ("wiki_pages", 0),
            ("wiki_discussions", 0),
            ("trophies", 0),
            ("multi_about", 0),
            ("multi_profile", 0),
            ("multi_profile", 1),
            ("related", 0),
            ("live", 0),
            ("live", 1),
            ("live_about", 0),
            ("live_contributors", 0),
            ("live_update", 0),
            ("morechildren", 0),
            ("collection", 0),
        ],
    )
    def test_every_mapped_schema_rejects_an_unstructured_2xx(
        self,
        kind,
        index,
    ):
        route = RedditRoute("https://www.reddit.com/example/", kind)

        error = _payload_schema_error(route, index, {})

        assert error is not None
        assert "invalid" in error

    async def test_mapped_invalid_listing_is_an_error_not_zero_items(self):
        session = _JsonSession([_JsonResponse({})])
        route = RedditRoute(
            "https://www.reddit.com/hot/",
            "listing",
            ("https://www.reddit.com/hot.json",),
        )

        with (
            patch(
                "fetchaller.tools.reddit_fetch._get_session",
                AsyncMock(return_value=session),
            ),
            patch(
                "fetchaller.tools.browse_reddit.reddit_limiter.wait",
                AsyncMock(),
            ),
        ):
            result = await fetch_mapped_reddit(
                route,
                max_tokens=1000,
                timeout=10,
            )

        assert result == {
            "error": "Reddit returned an invalid listing response."
        }

class TestSuspendedFlagRequiresARealBoolean:
    """``is_suspended`` is never type-validated, so only ``True`` may act on it.

    Nothing between Reddit's JSON and these two call sites constrains the
    field's type. Both used a plain truthiness test, so any truthy non-boolean
    -- Reddit's own string ``"false"`` being the obvious one -- would both
    label a live account suspended and, on the fetch side, skip every remaining
    profile leg and answer with fabricated ``_fetch_error`` payloads.
    """

    @pytest.mark.parametrize("value", ["false", "0", "no", 1, [1], {"a": 1}])
    def test_truthy_non_boolean_never_labels_an_account_suspended(self, value):
        from fetchaller.content.reddit import _render_user_about

        rendered = _render_user_about({"data": {"name": "alice", "is_suspended": value}})
        assert "# u/alice" in rendered
        assert "Suspended account" not in rendered


class TestDuplicatesCountsRenderedPosts:
    """A duplicates listing's count is the posts rendered, not its children.

    The count once came from the unfiltered children, so an entry of the wrong
    kind inflated it past the cards shown. The listing here is malformed input,
    not a Reddit answer: placeholder posts around a ``t1`` child.
    """

    POST = {
        "name": "t3_a", "id": "a", "title": "T", "subreddit": "x",
        "author": "u", "score": 5, "num_comments": 1,
        "permalink": "/r/x/comments/a/t/", "created_utc": 1700000000.0,
    }

    def test_non_t3_children_do_not_inflate_the_count(self):
        from fetchaller.content.reddit import _render_duplicates, route_reddit_url

        route = route_reddit_url("https://www.reddit.com/r/xx/duplicates/a/t/?limit=5")
        payload = [
            {"kind": "Listing", "data": {"children": []}},
            {"kind": "Listing", "data": {"children": [
                {"kind": "t3", "data": self.POST},
                {"kind": "t1", "data": {"name": "t1_b", "body": "c"}},
            ]}},
        ]
        rendered = _render_duplicates(payload, route, 100_000)
        assert "1 items returned" in rendered
        assert "https://www.reddit.com/r/x/comments/a/" in rendered


class TestStateFlagsRequireRealBooleans:
    """Reddit state flags become factual claims, so only ``true`` may set them.

    Nothing between Reddit's JSON and these renderers constrains the type of
    ``over_18``/``locked``/``archived``/``stickied``/``hide_score`` -- and
    Reddit has already been observed sending ``false`` where a mapping was
    declared (``poll_data``). Under a plain truthiness test the string
    ``"false"`` labelled an ordinary post ``[NSFW, Locked, Archived, Stickied]``
    and, via ``hide_score``, replaced a real score with "score hidden".
    """

    BASE = {
        "name": "t3_a", "id": "a", "title": "T", "subreddit": "x",
        "author": "u", "score": 5, "num_comments": 1,
        "permalink": "/r/x/comments/a/t/", "created_utc": 1700000000.0,
    }

    @pytest.mark.parametrize("bogus", ["false", "0", "no", 1, [1], {"k": 1}])
    def test_truthy_non_boolean_never_labels_a_post(self, bogus):

        data = {
            **self.BASE,
            "over_18": bogus, "locked": bogus,
            "archived": bogus, "stickied": bogus, "spoiler": bogus,
        }
        rendered = format_reddit_post(data, 1)
        for label in ("NSFW", "Locked", "Archived", "Stickied", "Spoiler"):
            assert label not in rendered, (label, bogus)

    @pytest.mark.parametrize("bogus", ["false", "0", [1]])
    def test_truthy_non_boolean_never_hides_a_real_score(self, bogus):

        for field in ("hide_score", "score_hidden"):
            rendered = format_reddit_post({**self.BASE, field: bogus}, 1)
            assert "score 5" in rendered, (field, bogus)
            assert "score hidden" not in rendered, (field, bogus)

class TestAboutRenderersSurviveMalformedPayloads:
    """A malformed field must degrade, never crash the whole render."""

    @pytest.mark.parametrize("bogus", ["false", ["x"], 7, "a string"])
    def test_non_mapping_profile_subreddit_does_not_crash(self, bogus):
        """``data.get("subreddit") or {}`` only rescued *falsy* values.

        A truthy non-mapping reached ``.get`` and raised AttributeError out of
        the entire user profile render.
        """

        from fetchaller.content.reddit import _render_user_about

        rendered = _render_user_about({"data": {"name": "alice", "subreddit": bogus}})
        assert "# u/alice" in rendered

    @pytest.mark.parametrize("bogus", ["unknown", None, "", [1], True])
    def test_unusable_subscriber_counts_are_omitted_not_fatal(self, bogus):
        """``int()`` on a non-numeric value raised ValueError out of the render.

        ``True`` is included because ``bool`` subclasses ``int`` and would
        otherwise render as "1 subscribers".
        """

        from fetchaller.content.reddit import _render_subreddit_about

        rendered = _render_subreddit_about(
            {"data": {"display_name": "x", "subscribers": bogus, "accounts_active": bogus}}
        )
        assert "# r/x" in rendered
        assert "Subscribers" not in rendered
        assert "Active now" not in rendered

    @pytest.mark.parametrize("bogus", ["false", "0", [1]])
    def test_truthy_non_boolean_never_marks_a_subreddit_nsfw(self, bogus):
        from fetchaller.content.reddit import _render_subreddit_about

        rendered = _render_subreddit_about(
            {"data": {"display_name": "x", "over18": bogus}}
        )
        assert "NSFW" not in rendered

class TestRenderedCountsMatchRenderedItems:
    """Every "N items returned" must count the collection actually rendered.

    The duplicates listing shipped with ``len(unfiltered)`` beside a filtered
    comprehension, so unrendered children inflated the count. The same shape
    existed in the related, live-update, and multireddit-feed renderers, where
    it also left gaps in the visible numbering (1, 3, 4...) because
    ``enumerate`` ran over the unfiltered list.
    """

    @staticmethod
    def _post(name):
        return {"kind": "t3", "data": {
            "name": f"t3_{name}", "id": name, "title": f"Post {name}",
            "subreddit": "x", "author": "u", "score": 1, "num_comments": 0,
            "permalink": f"/r/x/comments/{name}/t/", "created_utc": 1700000000.0,
        }}

    @staticmethod
    def _noise():
        return {"kind": "t9", "data": {"name": "t9_zz"}}

    def test_related_counts_and_numbers_only_rendered_posts(self):
        from fetchaller.content.reddit import _render_related, route_reddit_url

        route = route_reddit_url("https://www.reddit.com/r/x/comments/abc/t/related/")
        payload = [
            {"kind": "Listing", "data": {"children": [self._post("src")]}},
            {"kind": "Listing", "data": {"children": [
                self._post("aaa"), self._noise(), self._post("bbb"),
            ]}},
        ]
        rendered = _render_related(payload, route, 100_000)
        assert "2 items returned" in rendered
        assert "1. Post aaa" in rendered and "2. Post bbb" in rendered
        assert "3. " not in rendered

    def test_live_update_listing_counts_only_live_updates(self):
        from fetchaller.content.reddit import (
            _render_live_update_listing,
            route_reddit_url,
        )

        route = route_reddit_url("https://www.reddit.com/live/abc123/updates/u1/")
        payload = {"kind": "Listing", "data": {"children": [
            {"kind": "LiveUpdate", "data": {"id": "u1", "body": "first"}},
            self._noise(),
            {"kind": "LiveUpdate", "data": {"id": "u2", "body": "second"}},
        ]}}
        rendered = _render_live_update_listing(payload, route, 100_000)
        assert "2 updates returned" in rendered
        assert "1." in rendered and "2." in rendered
        assert "3." not in rendered

    def test_multireddit_feed_counts_only_rendered_kinds(self):
        """The feed renders ``t3``/``t1`` with no ``else``.

        Any other kind was silently dropped from the output yet still counted
        in the "N items returned" header computed above the loop.
        """

        from fetchaller.content.reddit import (
            _render_multi_profile,
            route_reddit_url,
        )

        route = route_reddit_url("https://www.reddit.com/user/someone/m/mymulti/")
        metadata = {"kind": "LabeledMulti", "data": {
            "name": "mymulti", "display_name": "My Multi",
            "path": "/user/someone/m/mymulti/", "subreddits": [],
        }}
        listing = {"kind": "Listing", "data": {"children": [
            self._post("aaa"), self._noise(), self._post("bbb"),
        ]}}
        rendered = _render_multi_profile([metadata, listing], route, 100_000)
        assert "2 items returned" in rendered
        assert "1. Post aaa" in rendered and "2. Post bbb" in rendered
        assert "3. " not in rendered


class TestRedditSessionGateGetsAShortPause:
    """A recognised anonymous-session gate must not impose the block backoff.

    Reddit answers an opaque 403 ("You've been blocked by network security")
    when the anonymous session needs re-verifying. wafer recognises that page
    and tags the response ``challenge_type="reddit"``, then re-runs its
    verification and re-establishes cookies -- measured at 1.9s from a cold
    cookie cache. Treating it like any other 403 parked *every* queued Reddit
    request behind the configured five-minute block backoff, turning a
    two-second self-healing blip into a five-minute outage. That is what made
    the block look persistent to callers even though a manual retry worked.

    An opaque 403 wafer could NOT identify keeps the conservative delay.
    """

    @staticmethod
    def _queue():
        queue = Mock()

        async def enqueue(callback, *args, **kwargs):
            return await callback(*args)

        queue.enqueue = AsyncMock(side_effect=enqueue)
        return queue

    @staticmethod
    def _gate_response(retry_after: str | None = None):
        response = _JsonResponse(
            None,
            status_code=403,
            headers={"retry-after": retry_after} if retry_after else {},
        )
        response.challenge_type = "reddit"
        return response

    async def test_recognised_gate_uses_the_short_pause_and_retries_once(self):
        from fetchaller.tools.browse_reddit import _REDDIT_SESSION_GATE_BACKOFF

        queue = self._queue()
        listing = Recorded("listing_homelab_top_year")
        session = _JsonSession([self._gate_response(), listing])
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/homelab/top.json?limit=10&raw_json=1&t=year",
            session,
            queue,
        )

        queue.set_backoff.assert_called_once_with(
            403, retry_after=None, default_delay=_REDDIT_SESSION_GATE_BACKOFF
        )
        assert _REDDIT_SESSION_GATE_BACKOFF < 60
        assert result == {"data": listing.json()}
        assert len(session.calls) == 2

    async def test_raised_gate_response_reaches_the_same_bounded_retry(self):
        from fetchaller.tools.browse_reddit import _REDDIT_SESSION_GATE_BACKOFF

        queue = self._queue()
        gate = self._gate_response()
        listing = Recorded("listing_homelab_top_year")
        url = "https://www.reddit.com/r/homelab/top.json?limit=10&raw_json=1&t=year"
        session = _JsonSession(
            [
                wafer.ChallengeDetected("reddit", url, 403, response=gate),
                listing,
            ]
        )

        result = await fetch_reddit_json(url, session, queue)

        queue.set_backoff.assert_called_once_with(
            403,
            retry_after=None,
            default_delay=_REDDIT_SESSION_GATE_BACKOFF,
        )
        assert result == {"data": listing.json()}
        assert len(session.calls) == 2

    async def test_repeated_recognised_gate_returns_an_error_without_looping(self):
        queue = self._queue()
        session = _JsonSession(
            [self._gate_response(), self._gate_response()]
        )

        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json",
            session,
            queue,
        )

        assert "session gate" in result["error"]
        assert "retry" in result["error"].lower()
        assert len(session.calls) == 2
        assert queue.set_backoff.call_count == 2

    async def test_unrecognised_403_keeps_the_conservative_delay(self):
        from fetchaller.tools.browse_reddit import _OPAQUE_403_BACKOFF

        queue = self._queue()
        response = _JsonResponse(None, status_code=403)  # no challenge_type
        result = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json",
            _JsonSession([response]),
            queue,
        )

        queue.set_backoff.assert_called_once_with(
            403, retry_after=None, default_delay=_OPAQUE_403_BACKOFF
        )
        assert _OPAQUE_403_BACKOFF == 300.0
        # The session-gate wording must not be claimed without evidence.
        assert "session gate" not in result["error"]

    async def test_retry_after_still_overrides_the_short_pause(self):
        """A server-supplied Retry-After is authoritative over either default."""

        queue = self._queue()
        await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json",
            _JsonSession([self._gate_response(retry_after="90")]),
            queue,
        )

        assert queue.set_backoff.call_args.kwargs["retry_after"] == 90.0

    def test_short_pause_cannot_shorten_an_existing_backoff(self):
        """The queue takes the max, so a gate pause never undoes a 429 wall."""

        from fetchaller.queue.reddit_queue import QueueConfig, RedditRequestQueue

        queue = RedditRequestQueue(QueueConfig())
        queue.set_backoff(429)  # long rate-limit wall
        long_until = queue._backoff_until
        queue.set_backoff(403, default_delay=5.0)  # short gate pause
        assert queue._backoff_until == long_until


class TestEveryStateFlagIsStrict:
    """No renderer may state a fact off a truthy non-boolean.

    The first sweep caught over_18/locked/archived/stickied/hide_score but
    missed seven more. The worst was ``promoted``: it does not mislabel a post,
    it ``continue``s past it, so a truthy non-boolean silently DROPPED a real
    post from the related listing -- data loss rather than a wrong label.
    """

    BASE = {
        "name": "t3_a", "id": "a", "title": "T", "subreddit": "x",
        "author": "u", "score": 5, "num_comments": 1,
        "permalink": "/r/x/comments/a/t/", "created_utc": 1700000000.0,
    }
    BOGUS = ["false", "0", "no", 1, [1], {"k": 1}]

    @pytest.mark.parametrize("bogus", BOGUS)
    def test_post_labels_require_real_booleans(self, bogus):

        rendered = format_reddit_post(
            {**self.BASE, "is_original_content": bogus, "contest_mode": bogus}, 1
        )
        assert "OC" not in rendered
        assert "Contest mode" not in rendered

    @pytest.mark.parametrize("bogus", BOGUS)
    def test_subreddit_directory_status_requires_real_booleans(self, bogus):
        from fetchaller.content.reddit import _render_subreddit_directory_item

        rendered = _render_subreddit_directory_item(
            {"display_name": "x", "quarantine": bogus, "over18": bogus}, 1, None
        )
        assert "Quarantined" not in rendered
        assert "NSFW" not in rendered

    @staticmethod
    def _related_html(promoted):
        """One New Reddit related-post card carrying an embedded post blob."""

        import json as _json
        from urllib.parse import quote as _quote

        event = {"post": {
            "id": "t3_abc123", "title": "A real post",
            "subreddit_name": "worldnews",
            "url": "https://www.reddit.com/r/worldnews/comments/abc123/a_real_post/",
            "score": 10, "number_comments": 2, "type": "link",
            "created_timestamp": 1700000000000, "promoted": promoted,
        }}
        blob = _quote(_json.dumps(event))
        return (
            "<html><aside aria-label='Related Posts Section'>"
            f"<reddit-pdp-right-rail-post event-data=\"{blob}\">"
            "</reddit-pdp-right-rail-post></aside></html>"
        )

    @pytest.mark.parametrize("bogus", ["false", "0", 1, [1]])
    def test_promoted_non_boolean_never_drops_a_real_post(self, bogus):
        """``promoted`` gates a ``continue``, so a wrong read loses the post."""


        parsed = parse_reddit_related_html(self._related_html(bogus), 5)
        children = parsed["data"]["children"]
        assert len(children) == 1, f"post dropped for promoted={bogus!r}"
        assert children[0]["data"]["name"] == "t3_abc123"

    def test_no_bare_truthiness_remains_on_reddit_state_flags(self):
        """Structural guard so the next flag added does not repeat this.

        ``edited`` (false-or-timestamp) and ``controversiality`` (int 0/1) are
        intentionally excluded -- truthiness is their correct semantics.
        """

        import re as _re
        from pathlib import Path

        allowed = {
            "edited", "controversiality", "errors", "title", "reason",
            "revision_id", "revision_date", "granted_at", "visibility",
            "state", "public_description", "body",
        }
        source = Path("src/fetchaller/content/reddit.py").read_text()
        offenders = []
        for number, line in enumerate(source.splitlines(), 1):
            match = _re.match(r'\s+if [a-z_]*\.?get\("([a-z_0-9]+)"\):\s*$', line)
            if match and match.group(1) not in allowed:
                offenders.append(f"{number}: {line.strip()}")
        assert not offenders, (
            "bare truthiness on a Reddit field; use _flag(data, name) or "
            "`is True` if it becomes a factual claim:\n  " + "\n  ".join(offenders)
        )


class TestRemainingFilteredNumbering:
    """Skipped entries must not burn their index or inflate a count.

    Three sites still enumerated before filtering after the first sweep, so an
    unusable entry left a gap in the visible numbering (1, 3, 4...) and, where
    a count was shown, overstated it.
    """

    def test_multireddit_communities_number_contiguously(self):
        from fetchaller.content.reddit import _multi_community_sections

        sections = _multi_community_sections({"data": {"subreddits": [
            None, {"name": "python"}, {"no": "name"}, {"name": "rust"},
        ]}})
        headings = [text.split("\n")[0] for text, _ in sections]
        assert headings == ["1. **r/python**", "2. **r/rust**"]

    def test_profile_recent_activity_numbers_contiguously(self):
        from fetchaller.content.reddit import render_reddit_route, route_reddit_url

        route = route_reddit_url("https://www.reddit.com/user/someone/")
        post = {"kind": "t3", "data": {
            "name": "t3_p1", "id": "p1", "title": "A post", "subreddit": "x",
            "author": "someone", "score": 1, "num_comments": 0,
            "permalink": "/r/x/comments/p1/a/", "created_utc": 1700000000.0,
        }}
        payloads = [
            {"kind": "t2", "data": {"name": "someone"}},
            {"kind": "Listing", "data": {"children": [
                {"kind": "t9", "data": {"name": "t9_junk"}}, post,
            ]}},
            {}, [], {},
        ]
        rendered = render_reddit_route(route, payloads, max_tokens=5000)
        assert "1. A post" in rendered
        assert "2. " not in rendered

    def test_verified_requires_a_real_boolean(self):
        from fetchaller.content.reddit import _render_user_about

        for bogus in ("false", "0", [1], 1):
            assert "Verified" not in _render_user_about(
                {"data": {"name": "a", "verified": bogus}}
            ), bogus
        # Our own account structure, not a Reddit answer: without the true
        # case the loop above would pass on a renderer that never prints it.
        assert "Verified" in _render_user_about({"data": {"name": "a", "verified": True}})


def test_listing_preview_is_cut_on_a_word_and_counts_what_it_dropped():
    recorded = Recorded("listing_homelab_top_year").json()["data"]["children"]
    post = next(c["data"] for c in recorded if len(c["data"].get("selftext", "")) > 300)
    preview = format_reddit_post(post, 1).split("\n   > ", 1)[1]

    kept, _, cut = preview.partition(" … (cut: ")
    whole = " ".join(post["selftext"].split())
    assert whole.startswith(kept)
    assert whole[len(kept)] == " "  # the cut fell between words
    assert cut == f"{len(whole) - len(kept):,} more characters)"
