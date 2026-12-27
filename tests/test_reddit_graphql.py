"""Reddit reads served to logged-out clients only over the app's GraphQL.

Since about 2026-10-20 Reddit refuses a thread's JSON, the comment streams,
``/api/info``, ``/api/morechildren`` and ``/user/<name>/about`` to every
logged-out client, and wafer raises ``RequestBlocked`` for them. These tests
pin the replacement reads and their translation, and that a refusal is final.

Every Reddit answer here is a recording from 2026-12-10
(``tests/fixtures/reddit``): an r/homelab thread read the way ``fetch`` reads
it (its post, then 40 comments at depth 4, then the top-level continuation of
250), u/spez's profile and u/Unidan's, which has no profile document and is
dated by its cake day. Two ``PostsByIds`` answers were recorded on
2026-12-11: a gallery and two link posts, and a batch naming one id that has
never existed; a post's other discussions, with the search for its link, on
2026-12-24. Status-only answers and wafer exceptions stand in for
refusals; malformed and substituted answers are hand-built attack inputs.
"""

from __future__ import annotations

import asyncio
import re
import time
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, quote, urlparse

import pytest
import wafer

from fetchaller.content.reddit import COMMENT_STREAM_REFUSED, post_link_key, route_reddit_url
from fetchaller.content.reddit_graphql import (
    account_cake_day,
    comment_forest_listing,
    user_profile_about,
    user_profile_request,
)
from fetchaller.queue.reddit_queue import RedditRequestQueue
from fetchaller.tools.browse_reddit import (
    REDDIT_REFUSED_MESSAGE,
    fetch_reddit_graphql,
    fetch_reddit_json,
)
from fetchaller.tools.reddit_fetch import _is_comment_listing_payload, fetch_mapped_reddit
from tests.test_reddit import Recorded

GQL_URL = "https://gql-fed.reddit.com/"

THREAD_URL = (
    "https://www.reddit.com/r/homelab/comments/1wxmzo5/"
    "quick_reminder_to_pull_out_the_wireless_card_out/?limit=40&depth=4"
)


class _Response:
    """A status-only answer: no body Reddit sent is stood in for."""

    def __init__(self, payload=None, status_code=200, headers=None, emulation=None):
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}
        if emulation is not None:
            self.emulation = emulation

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def _gql(payload=None, status_code=200, headers=None):
    return _Response(payload, status_code, headers, emulation="reddit_app")


class _Session:
    """Answers GETs and POSTs in order; an Exception entry is raised, and a
    recorded answer is only served for the exact request it was recorded for."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, dict]] = []

    async def _next(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, Recorded):
            answer.check(method, url, kwargs)
        return answer

    async def get(self, url, **kwargs):
        return await self._next("GET", url, kwargs)

    async def post(self, url, **kwargs):
        return await self._next("POST", url, kwargs)


class _NoToken(_Session):
    """wafer after Reddit refused it the app token: JSON reads go by the web route."""

    def reddit_bootstrap_state(self):
        return {"app_last_outcome": "token", "app_last_status": 403}


def _tree(node=None, *, depth=0, parent=None, more=None):
    """A forest entry, only to build the malformed forests a defence must survive."""

    return {"depth": depth, "parentId": parent, "node": node, "more": more}


def _thread_answers():
    return [Recorded("thread_1wxmzo5_by_id"), Recorded("thread_1wxmzo5_comments")]


def _forest(name: str) -> dict:
    return Recorded(name).json()["data"]["postInfoById"]["commentForest"]


def _comments_by_id(listing: dict) -> dict:
    found: dict = {}

    def walk(children):
        for child in children:
            if child["kind"] == "t1" and "id" in child["data"]:
                found[child["data"]["id"]] = child
            replies = child["data"].get("replies")
            if isinstance(replies, dict):
                walk(replies["data"]["children"])

    walk(listing["data"]["children"])
    return found


async def _run_now(callback, *args, **_kwargs):
    return await callback(*args)


@pytest.fixture
def no_limiter():
    with patch("fetchaller.tools.browse_reddit.reddit_limiter.wait", AsyncMock()):
        yield


def _patched_session(session):
    return patch(
        "fetchaller.tools.reddit_fetch._get_session",
        AsyncMock(return_value=session),
    )


class TestCommentForestTranslation:
    def test_flat_preorder_forest_nests_replies_under_their_parents(self):
        listing = comment_forest_listing(
            _forest("thread_1wxmzo5_comments"), post_id="1wxmzo5"
        )

        assert listing is not None and _is_comment_listing_payload(listing)
        top = listing["data"]["children"]
        assert [child["data"].get("id") for child in top[:3]] == [
            "pdv2jfs",
            "pduzlc0",
            "pdvlndl",
        ]
        assert top[0]["data"]["parent_id"] == "t3_1wxmzo5"
        replies = top[0]["data"]["replies"]["data"]["children"]
        assert [child["kind"] for child in replies] == ["t1", "more"]
        assert replies[0]["data"]["id"] == "pdv3vj7"
        assert replies[0]["data"]["parent_id"] == "t1_pdv2jfs"

    def test_comment_fields_map_only_what_graphql_returned(self):
        comments = _comments_by_id(
            comment_forest_listing(_forest("thread_1wxmzo5_comments"), post_id="1wxmzo5")
        )

        op_reply = comments["pdv3vj7"]["data"]
        assert op_reply["body"] == "https://imgur.com/a/m8tRnoM"
        assert op_reply["author"] == "_benj"
        assert op_reply["score"] == 3
        assert op_reply["is_submitter"] is True
        assert op_reply["created_utc"] == 1791140331.943  # 2026-10-04T18:58:51.943
        assert op_reply["edited"] is False

        flaired = comments["pdv3jnd"]["data"]
        assert flaired["score"] == 418
        assert flaired["author_flair_text"] == "1kW NAS"
        assert flaired["total_awards_received"] == 1
        assert flaired["all_awardings"] == [{"name": "Heartwarming", "count": 1}]

        assert comments["pdy13k6"]["data"]["edited"] == 1791468430.497

        image = comments["pdwhfpe"]["data"]
        assert image["body"] == "![img](yyoqggmy1jth1)"
        assert image["media_metadata"] == {
            "yyoqggmy1jth1": {"s": {"u": "https://i.redd.it/yyoqggmy1jth1.jpeg"}}
        }
        # The body is the markdown as written: quote markers and quotes are
        # not HTML-escaped (a comment on the continuation page).
        after = _comments_by_id(
            comment_forest_listing(_forest("thread_1wxmzo5_comments_after"), post_id="1wxmzo5")
        )
        assert after["pdyrjhl"]["data"]["body"] == (
            '> "Claude, hack my TV and turn off the tracking features, please."    \n'
            '> "Hacking TV...Disabling tracking features.................Done."'
        )

        # REST had controversiality; GraphQL does not, so it is not invented.
        for data in (op_reply, flaired, image):
            assert "controversiality" not in data
            assert "upvote_ratio" not in data

    def test_deleted_and_removed_comments_say_what_reddit_said(self):
        comments = _comments_by_id(
            comment_forest_listing(
                _forest("thread_1wxmzo5_comments_after"), post_id="1wxmzo5"
            )
        )

        # A DeletedComment (the author deleted it) and a moderator's removal,
        # which keeps its id but comes back with no content and no author.
        deleted = comments["pdv7l0b"]["data"]
        removed = comments["pdw6uli"]["data"]
        assert (deleted["author"], deleted["body"]) == ("[deleted]", "[deleted]")
        assert (removed["author"], removed["body"]) == ("[deleted]", "[removed]")

    def test_more_stubs_carry_their_cursor_and_count(self):
        listing = comment_forest_listing(
            _forest("thread_1wxmzo5_comments"), post_id="1wxmzo5"
        )

        nested = _comments_by_id(listing)["pdv3vj7"]["data"]["replies"]["data"]["children"][0]
        assert nested["kind"] == "more"
        assert nested["data"]["cursor"] == "commenttree:18902be9,::2:d1:t1_pdv3vj7"
        assert nested["data"]["parent_id"] == "t1_pdv3vj7"
        assert nested["data"]["count"] == 1
        top_more = listing["data"]["children"][-1]
        assert top_more["kind"] == "more"
        assert top_more["data"]["count"] == 1383
        assert top_more["data"]["parent_id"] == "t3_1wxmzo5"

    def test_malformed_forest_is_rejected_not_rendered_empty(self):
        assert comment_forest_listing({"trees": "x"}, post_id="abc123") is None
        assert comment_forest_listing({"trees": [_tree()]}, post_id="abc123") is None
        assert comment_forest_listing(
            {"trees": [_tree({"__typename": "Comment", "id": "bad"})]},
            post_id="abc123",
        ) is None


class TestUserProfileTranslation:
    def test_profile_maps_karma_split_and_dates(self):
        converted = user_profile_about(Recorded("profile_spez").json(), "SPEZ")

        assert "needs_cake_day" not in converted
        about = converted["data"]["data"]
        assert about["link_karma"] == 184836
        assert about["comment_karma"] == 756633
        assert about["total_karma"] == 941469
        assert about["created_utc"] == 1118030400
        assert about["is_employee"] is True
        assert about["subreddit"]["public_description"] == "Reddit CEO"
        # Not in the app's profile document (its isGilded is not Premium), so
        # never asserted.
        assert "verified" not in about and "is_gold" not in about
        assert "is_suspended" not in about

    def test_substituted_account_is_an_error(self):
        converted = user_profile_about(
            {"data": {"redditorInfoByName": {"__typename": "Redditor", "name": "other"}}},
            "ghost",
        )
        assert converted == {
            "error": "Reddit's UserProfile read substituted another account."
        }

    def test_profileless_account_asks_for_its_cake_day(self):
        converted = user_profile_about(Recorded("profile_unidan").json(), "Unidan")

        assert converted["needs_cake_day"] == "3n71t"
        assert "created_utc" not in converted["data"]["data"]
        assert converted["data"]["data"]["comment_karma"] == 2338471
        cake_day = Recorded("profile_unidan_cake_day").json()
        assert account_cake_day(cake_day, "3n71t") == "2009-09-23"
        # Another account's cake day is never taken for this one.
        assert account_cake_day(
            {"data": {"redditorsInfoByIds": [{"id": "t2_other", "cakeDayOn": "2009-09-23"}]}},
            "3n71t",
        ) is None


class TestRefusedReadsAreFinal:
    async def test_request_blocked_is_not_the_session_gate_and_never_backs_off(
        self, no_limiter
    ):
        blocked = wafer.RequestBlocked(
            "reddit", "https://www.reddit.com/r/Python/comments.json", 403
        )
        session = _Session([blocked])
        with patch("fetchaller.tools.browse_reddit.reddit_limiter.defer") as defer:
            result = await fetch_reddit_json(
                "https://www.reddit.com/r/Python/comments.json?limit=5",
                session,
                timeout=10,
            )

        assert result == {"error": REDDIT_REFUSED_MESSAGE, "reddit_refused": True}
        assert len(session.calls) == 1  # no gate retry
        defer.assert_not_called()

    async def test_a_block_without_an_app_token_is_not_reddits_answer_about_the_read(self, no_limiter):
        url = "https://www.reddit.com/r/Python/hot.json"
        result = await fetch_reddit_json(
            url, _NoToken([wafer.RequestBlocked("reddit", url, 403)]), timeout=10
        )

        assert "reddit_refused" not in result
        assert "app token, which Reddit did not grant" in result["error"]

    async def test_returned_block_under_zero_rotations_is_treated_the_same(
        self, no_limiter
    ):
        gate = _Response(None, 403, emulation="reddit_app")
        gate.challenge_type = "reddit"
        session = _Session([gate])
        queue = MagicMock(spec=RedditRequestQueue)
        queue.enqueue.side_effect = _run_now
        result = await fetch_reddit_json(
            "https://www.reddit.com/user/spez/about.json",
            session,
            queue,
            timeout=10,
        )

        assert result["reddit_refused"] is True
        queue.set_backoff.assert_not_called()

    @pytest.mark.parametrize("answers", [_Session, _NoToken])
    async def test_comment_stream_refusal_is_reported_as_reddits_answer(self, no_limiter, answers):
        route = route_reddit_url("https://www.reddit.com/r/Python/comments/?limit=5")
        session = answers([wafer.RequestBlocked("reddit", "https://www.reddit.com/", 403)])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=2000, timeout=10)

        assert result == {"error": COMMENT_STREAM_REFUSED}
        assert "0 items returned" not in result["error"]


class TestGraphQLTransport:
    async def test_post_is_a_persisted_operation_with_no_headers(self, no_limiter):
        session = _Session([Recorded("profile_spez")])
        result = await fetch_reddit_graphql(user_profile_request("spez"), session, timeout=10)

        assert result["data"]["data"]["redditorInfoByName"]["name"] == "spez"
        method, url, kwargs = session.calls[0]
        assert (method, url) == ("POST", GQL_URL)
        assert "headers" not in kwargs
        assert kwargs["json"] == {
            "operationName": "UserProfile",
            "variables": {"name": "spez", "includePremiumAvatarTreatment": False},
            "extensions": {
                "persistedQuery": {
                    "version": 1,
                    "sha256Hash": (
                        "a05c628c5469c6b107c85988a8b1d0b79a2e7b6150ebd3a449c67e226e975ddc"
                    ),
                }
            },
        }

    async def test_answer_not_carried_by_the_app_route_is_an_error(self, no_limiter):
        session = _Session([_Response(None, 401)])
        result = await fetch_reddit_graphql(user_profile_request("spez"), session, timeout=10)

        assert "needs wafer's Reddit app route" in result["error"]
        assert "HTTP 401" in result["error"]

    async def test_rate_limit_backs_off_the_shared_queue(self, no_limiter):
        session = _Session([_gql(None, 429, {"retry-after": "12"})])
        queue = MagicMock(spec=RedditRequestQueue)
        queue.enqueue.side_effect = _run_now
        result = await fetch_reddit_graphql(
            user_profile_request("spez"), session, queue, timeout=10
        )

        assert result["error"].startswith("Rate limited.")
        queue.set_backoff.assert_called_once_with(429, retry_after=12.0, budget="graphql")

    async def test_raised_rate_limit_backs_off_like_a_429(self, no_limiter):
        queue = MagicMock(spec=RedditRequestQueue)
        queue.seconds_to_reset.return_value = None
        queue.enqueue.side_effect = _run_now
        graphql = await fetch_reddit_graphql(
            user_profile_request("spez"),
            _Session([wafer.RateLimited(GQL_URL, retry_after=30.0)]),
            queue,
            timeout=10,
        )
        rest = await fetch_reddit_json(
            "https://www.reddit.com/r/Python/hot.json?limit=1",
            _Session([wafer.RateLimited("https://www.reddit.com/", retry_after=None)]),
            queue,
            timeout=10,
        )

        assert graphql["error"].startswith("Rate limited.")
        assert "Retry after 30s." in graphql["error"]
        assert "Retry after 60s." in rest["error"]
        assert [call.args for call in queue.set_backoff.call_args_list] == [
            (429,),
            (429,),
        ]

    async def test_a_listing_read_names_a_failed_token_or_connection(self, no_limiter):
        url = "https://www.reddit.com/r/Python/hot.json"
        failures = [
            (wafer.TokenMintFailed("no token", stage="reddit_app", status_code=503), "app token, which Reddit did not grant (HTTP 503)"),
            (wafer.ConnectionFailed(url, "no answer"), "Could not connect to Reddit"),
        ]
        for failure, said in failures:
            result = await fetch_reddit_json(url, _Session([failure]), timeout=10)
            assert said in result["error"]

    async def test_token_the_app_route_was_refused_is_named(self, no_limiter):
        session = _Session(
            [wafer.TokenMintFailed("no token", stage="reddit_app", status_code=403)]
        )
        result = await fetch_reddit_graphql(user_profile_request("spez"), session, timeout=10)

        assert result == {
            "error": (
                "Reddit's UserProfile read needs wafer's anonymous Reddit app "
                "token, which Reddit did not grant (HTTP 403); retry later."
            ),
            "token_withheld": True,
        }

    async def test_blocked_graphql_is_a_refusal(self, no_limiter):
        session = _Session([wafer.RequestBlocked("reddit", GQL_URL, 403)])
        result = await fetch_reddit_graphql(user_profile_request("spez"), session, timeout=10)
        assert result["reddit_refused"] is True


class TestThreadOverGraphQL:
    async def test_thread_renders_post_from_by_id_and_nested_comments(self, no_limiter):
        route = route_reddit_url(THREAD_URL)
        session = _Session(_thread_answers())
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=50_000, timeout=10)

        content = result["content"]
        assert content.startswith(
            "# Quick reminder to pull out the wireless card out of your LG smart tv"
        )
        assert "r/homelab · u/_benj · 14,791 score · 96% upvoted · 2,564 comments" in content
        assert "**Post flair:** Discussion" in content
        assert "I took the wifi card out of mine today" in content
        assert "### u/alphonse2501 · 3 score" in content
        # The OP's reply nests one level under the comment it answers.
        assert "#### ↳ u/_benj · 3 score · 2026-10-04 18:58 UTC · OP" in content
        assert content.index("OP may you flip this board") < content.index(
            "https://imgur.com/a/m8tRnoM"
        )
        load_more = [line for line in content.splitlines() if line.startswith("[Load")]
        assert load_more[0].startswith("[Load 1 more reply: ")
        assert load_more[-1].startswith("[Load 1,383 more comments: ")
        nested_url = load_more[0].split(": ", 1)[1].rstrip("]")
        top_url = load_more[-1].split(": ", 1)[1].rstrip("]")
        forest = _forest("thread_1wxmzo5_comments")
        # One link per "more" stub in the forest, none lost or doubled.
        assert len(load_more) == sum(1 for entry in forest["trees"] if entry["more"]) == 36
        top_cursor = forest["trees"][-1]["more"]["cursor"]
        assert parse_qs(urlparse(top_url).query)["after"] == [top_cursor]
        # Each continuation is a URL this module routes back to PostComments.
        follow = route_reddit_url(nested_url)
        assert follow.requests[-1].variables["after"] == (
            "commenttree:18902be9,::2:d1:t1_pdv3vj7"
        )
        assert [call[1] for call in session.calls] == [
            "https://api.reddit.com/by_id/t3_1wxmzo5.json?raw_json=1",
            GQL_URL,
        ]

    async def test_after_page_heads_itself_without_rereading_the_post(self, no_limiter):
        continuation = Recorded("thread_1wxmzo5_comments_after")
        cursor = continuation.request["json"]["variables"]["after"]
        route = route_reddit_url(
            "https://www.reddit.com/comments/1wxmzo5/?after=" + quote(cursor, safe="")
        )
        session = _Session([continuation])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=200_000, timeout=10)

        content = result["content"]
        assert content.startswith(
            "# Quick reminder to pull out the wireless card out of your LG smart tv 😉\n\n"
            "r/homelab · more comments · Thread: https://www.reddit.com/comments/1wxmzo5/"
        )
        assert "Why would someone feel compelled to reinstall a network card" in content
        assert len(session.calls) == 1

    async def test_refused_comment_read_is_reported_not_retried(self, no_limiter):
        route = route_reddit_url(THREAD_URL)
        session = _Session(
            [Recorded("thread_1wxmzo5_by_id"), wafer.RequestBlocked("reddit", GQL_URL, 403)]
        )
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        assert result["error"] == f"Reddit thread comments: {REDDIT_REFUSED_MESSAGE}"
        assert len(session.calls) == 2


class TestOtherDiscussions:
    """Reddit refuses ``/duplicates/<id>`` logged out (2026-12-24); its search finds the posts of a link."""

    async def test_the_posts_of_the_same_link_are_listed_without_the_post_itself(self, no_limiter):
        route = route_reddit_url("https://www.reddit.com/duplicates/1ys38c1/?limit=5")
        session = _Session([Recorded("post_1ys38c1_by_id"), Recorded("search_url_1ys38c1")])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        post, others = result["content"].split("## Other discussions")
        assert "https://www.reddit.com/r/worldnews/comments/1ys38c1/" in post
        assert "4 items returned" in others
        assert re.findall(r"/comments/(\w+)/", others) == ["1yr9mbn", "1yr78pd", "1yrfei8", "1yre7es"]
        assert "Reddit refuses its own list of these to logged-out clients." in others
        assert "[Next page: https://www.reddit.com/duplicates/1ys38c1/?limit=5&after=NA%3D%3D&count=5]" in others

    async def test_the_url_options_reach_the_search(self, no_limiter):
        route = route_reddit_url(
            "https://www.reddit.com/r/worldnews/duplicates/1ys38c1/title/?sort=new&sr=Python&limit=3"
        )
        session = _Session([Recorded("post_1ys38c1_by_id"), wafer.RequestBlocked("reddit", GQL_URL, 403)])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        variables = session.calls[1][2]["json"]["variables"]
        assert (variables["sort"], variables["pageSize"]) == ("NEW", 3)
        assert {"key": "subreddit_names", "value": "Python"} in variables["filters"]
        assert result["error"] == f"Reddit post search: {REDDIT_REFUSED_MESSAGE}"

    async def test_results_with_another_link_are_counted_not_listed(self, no_limiter):
        """The repository's search also finds its issue pages."""
        route = route_reddit_url("https://www.reddit.com/duplicates/pc8aqs/?limit=8")
        session = _Session([Recorded("post_pc8aqs_by_id"), Recorded("search_url_pc8aqs")])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        others = result["content"].split("## Other discussions")[1]
        assert re.findall(r"/comments/(\w+)/", others) == ["pdxp5t"]
        assert "Left out on this page because their link differs: 6" in others
        assert "https://www.reddit.com/search/?q=url%3A%22github.com%2Fyt-dlp%2Fyt-dlp%22" in others

    async def test_crossposts_only_applies_to_the_page_asked_for(self, no_limiter):
        route = route_reddit_url(
            "https://www.reddit.com/duplicates/1ys38c1/?limit=5&after=NA%3D%3D&crossposts_only=true"
        )
        session = _Session([Recorded("post_1ys38c1_by_id"), Recorded("search_url_1ys38c1_page2")])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        assert session.calls[1][2]["json"]["variables"]["afterCursor"] == "NA=="
        others = result["content"].split("## Other discussions")[1]
        assert re.findall(r"/comments/(\w+)/", others) == ["1yrfels"]
        assert "Left out because they are not crossposts: 4." in others

    async def test_a_text_post_gives_reddits_count_of_its_crossposts(self, no_limiter):
        async def read(post_id):
            route = route_reddit_url(f"https://www.reddit.com/duplicates/{post_id}/")
            with _patched_session(_Session([Recorded(f"post_{post_id}_by_id")])):
                return await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        assert "Reddit counts no crossposts of this text post" in (await read("1yhxdhi"))["content"]
        assert "Reddit counts 2 crossposts of this text post" in (await read("1ym9i8v"))["error"]

    @pytest.mark.parametrize(
        ("post_id", "answer"),
        [("4uxdbn", "Post not found."), ("zzzzzzz", "Reddit content not found.")],
        ids=["of a banned community", "that never existed"],
    )
    async def test_a_post_reddit_does_not_show_is_reported_as_missing(self, no_limiter, post_id, answer):
        route = route_reddit_url(f"https://www.reddit.com/duplicates/{post_id}/")
        with _patched_session(_Session([Recorded(f"post_{post_id}_by_id")])):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        assert result["content"].endswith(answer)

    async def test_an_unstructured_answer_is_an_error_not_a_missing_post(self, no_limiter):
        route = route_reddit_url("https://www.reddit.com/duplicates/1ys38c1/")
        with _patched_session(_Session([_gql({})])):
            result = await fetch_mapped_reddit(route, max_tokens=5000, timeout=10)

        assert "invalid" in result["error"]

    @pytest.mark.parametrize(
        ("url", "link"),
        [
            (
                "https://www.nytimes.com/2026/12/22/us/politics/us-cuba-strike-planning.html?smid=url-share#x",
                "nytimes.com/2026/12/22/us/politics/us-cuba-strike-planning.html",
            ),
            ("https://www.youtube.com/watch?app=desktop&v=qDrpfULNNTM&t=30s", "youtube.com/watch?v=qDrpfULNNTM"),
            ("https://youtu.be/qDrpfULNNTM?si=x_-1", "youtu.be/qDrpfULNNTM"),
            ("https://news.ycombinator.com/item?id=46370000", "news.ycombinator.com/item?id=46370000"),
            ("https://example.com/page-view?id=5&v=2", "example.com/page-view?id=5&v=2"),
            ("https://en.wikipedia.org/wiki/Mount_Everest?wprov=sfti1#Name", "en.wikipedia.org/wiki/Mount_Everest"),
            ("https://www.youtube.com/shorts/qDrpfULNNTM?si=x_-1", "youtube.com/shorts/qDrpfULNNTM"),
            ("https://www.youtube.com/playlist?list=PLx&si=x_-1", "youtube.com/playlist?list=PLx"),
            (
                "https://podcasts.apple.com/us/podcast/the-daily/id1200361736?i=1000123456789&l=fr",
                "podcasts.apple.com/us/podcast/the-daily/id1200361736?i=1000123456789",
            ),
            ("https://mega.nz/#!abc!def", "mega.nz#!abc!def"),
            ("https://[removed]/x", ""),
            ("/r/x/comments/1orig0/title/", ""),
        ],
    )
    def test_a_link_drops_share_codes_and_keeps_what_names_the_page(self, url, link):
        assert post_link_key(url) == link


class TestProfilesOverGraphQL:
    async def test_profileless_account_is_dated_by_its_cake_day(self, no_limiter):
        route = route_reddit_url("https://www.reddit.com/user/Unidan/about/")
        session = _Session(
            [Recorded("profile_unidan"), Recorded("profile_unidan_cake_day")]
        )
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=2000, timeout=10)

        content = result["content"]
        assert "- **Post karma:** 164836" in content
        assert "- **Comment karma:** 2338471" in content
        assert "- **Created:** 2009-09-23" in content
        assert [call[2]["json"]["operationName"] for call in session.calls] == [
            "UserProfile",
            "GetMatrixChatUsersByIds",
        ]


async def test_deadline_is_respected_before_any_graphql_post():
    session = _Session([])
    result = await fetch_reddit_graphql(user_profile_request("spez"), session, timeout=0)
    assert result["error"].startswith("Request timed out")
    assert session.calls == []


class TestMoreCommentsMode:
    """redditComments="more": Reddit caps a read at 200 comments, so a fuller
    thread is the forest's continuations followed in turn -- bounded."""

    async def test_fast_reads_once_and_points_at_more(self, no_limiter):
        route = route_reddit_url(THREAD_URL)
        session = _Session(_thread_answers())
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=50_000, timeout=60)

        assert len(session.calls) == 2
        assert 'fetch with redditComments "more"' in result["content"]
        assert "[Load 1,383 more comments: " in result["content"]

    async def test_more_never_reads_past_a_full_budget(self, no_limiter):
        route = route_reddit_url(THREAD_URL)
        session = _Session(_thread_answers())
        with _patched_session(session):
            result = await fetch_mapped_reddit(
                route, max_tokens=500, timeout=60, reddit_comments="more"
            )

        assert len(session.calls) == 2
        assert "stopped because the output budget is full" in result["content"]

    async def test_more_stops_before_the_callers_timeout(self, no_limiter):
        route = route_reddit_url(THREAD_URL)
        session = _Session(_thread_answers())
        with _patched_session(session):
            result = await fetch_mapped_reddit(
                route, max_tokens=50_000, timeout=5, reddit_comments="more"
            )

        assert len(session.calls) == 2
        assert "stopped because the request's timeout is near" in result["content"]

    async def test_unknown_mode_is_rejected(self):
        route = route_reddit_url("https://www.reddit.com/comments/abc123/")
        result = await fetch_mapped_reddit(
            route, max_tokens=5000, timeout=10, reddit_comments="all"
        )
        assert result == {"error": 'redditComments must be "fast" or "more".'}


class TestLiveShapes:
    """Shapes seen live that the first fixtures did not have."""

    def test_deleted_comments_carry_no_id_and_are_placed_by_depth(self):
        # The app's deletedCommentFragment selects no id: these DeletedComment
        # nodes are placed by depth, and get their real id back from the reply
        # (or the "more" stub) that names them as its parent.
        forest = _forest("thread_1wxmzo5_comments_after")
        deleted = [
            entry for entry in forest["trees"]
            if (entry.get("node") or {}).get("__typename") == "DeletedComment"
        ]
        assert deleted and all("id" not in entry["node"] for entry in deleted)

        listing = comment_forest_listing(forest, post_id="1wxmzo5")
        assert listing is not None and _is_comment_listing_payload(listing)
        comments = _comments_by_id(listing)
        under = comments["pdv6p5d"]["data"]["replies"]["data"]["children"]
        assert under[0]["data"]["id"] == "pdv7l0b"
        assert under[0]["data"]["body"] == "[deleted]"
        replies = under[0]["data"]["replies"]["data"]["children"]
        assert [reply["data"]["id"] for reply in replies[:2]] == ["pdv9g2a", "pdvkr87"]
        assert replies[0]["data"]["parent_id"] == "t1_pdv7l0b"
        # A top-level deleted comment stays at the top, before its replies.
        top_level = comments["pdvu9jw"]
        assert top_level in listing["data"]["children"]
        assert top_level["data"]["replies"]["data"]["children"][0]["data"]["id"] == "pdz2fp7"

    def test_a_comment_node_without_an_id_is_still_malformed(self):
        assert comment_forest_listing(
            {"trees": [_tree({"__typename": "Comment", "content": {"markdown": "x"}})]},
            post_id="abc123",
        ) is None

    def test_feed_page_reads_the_posts_reddit_lists_as_preview_components(self):
        # Recorded 2026-12-21: Reddit had replaced the feed's CellGroup
        # elements, and /new read as an empty listing.
        from fetchaller.content.reddit_graphql import subreddit_feed_page

        page = subreddit_feed_page(Recorded("feed_python_new_components").json())

        assert page["fullnames"][0] == "t3_1yq7z51"
        assert len(page["fullnames"]) == 6
        assert page["fullnames"][-1] == page["after"] == "t3_1yp1ajt"

    def test_posts_by_ids_converts_card_fields_and_skips_missing(self):
        from fetchaller.content.reddit_graphql import posts_by_ids_things
        from fetchaller.tools.reddit_fetch import _is_post_data

        answer = Recorded("feed_python_new_posts").json()
        asked = Recorded("feed_python_new_posts").request["json"]["variables"]["ids"]
        result = posts_by_ids_things(answer, asked)

        assert list(result["things"]) == asked
        data = result["things"]["t3_1yhqmes"]["data"]
        assert _is_post_data(data)
        assert data["title"] == "Critical unpatched vulnerabilities in orjson"
        assert data["author"] == "zurtex"
        assert data["subreddit"] == "Python" and data["is_self"] is True
        assert (data["score"], data["upvote_ratio"], data["num_comments"]) == (4, 0.7, 0)
        assert data["selftext"].startswith(
            "Coming via [DPO](https://discuss.python.org/t/critical-unpatched-vulnerabilities"
        )
        assert data["link_flair_text"] == "News"

        # Link posts, a gallery and an emoji author flair (recorded 2026-12-11).
        answer = Recorded("posts_by_ids_homelab_worldnews").json()
        things = posts_by_ids_things(answer, ["t3_1vue0tm", "t3_1pshzol", "t3_1wg3ez4"])["things"]
        gallery = things["t3_1vue0tm"]["data"]
        assert gallery["url"] == "https://www.reddit.com/gallery/1vue0tm"
        assert gallery["gallery_data"] == {
            "items": [{"media_id": "1023698031"}, {"media_id": "1023698032"}, {"media_id": "1023698033"}]
        }
        assert gallery["media_metadata"]["1023698031"] == {"s": {"u": "https://i.redd.it/hjx3o442upkh1.jpg"}}
        assert gallery["locked"] is True
        link = things["t3_1wg3ez4"]["data"]
        assert _is_post_data(link)
        assert (link["score"], link["upvote_ratio"], link["num_comments"]) == (352, 0.8636363636363636, 93)
        assert link["is_self"] is False and link["domain"] == "pravda.com.ua"
        assert link["link_flair_text"] == "Russia/Ukraine"
        assert link["author_flair_richtext"] == [
            {"e": "emoji", "u": "https://emoji.redditmedia.com/wgq3jgp6as491_t5_2qh13/verified", "a": ":verified:"},
            {"e": "text", "t": " Ukrainska Pravda"},
        ]
        # A gallery or link post can carry text; one without any gets none.
        assert gallery["selftext"].startswith("Life in Ukraine is quite interesting.")
        assert things["t3_1pshzol"]["data"]["selftext"].startswith("So someone forgot that winter roads")
        assert "selftext" not in link

        # Reddit answers a post it has nothing for with null in its place
        # (recorded 2026-12-11; t3_zzzzzzz has never existed). It is left out
        # and the posts either side of it are kept.
        missing = Recorded("posts_by_ids_with_missing")
        asked = missing.request["json"]["variables"]["ids"]
        assert asked == ["t3_1yhqmes", "t3_zzzzzzz", "t3_1wg3ez4"]
        assert missing.json()["data"]["postsInfoByIds"][1] is None
        result = posts_by_ids_things(missing.json(), asked)
        assert list(result["things"]) == ["t3_1yhqmes", "t3_1wg3ez4"]
        assert result["things"]["t3_1wg3ez4"]["data"]["domain"] == "pravda.com.ua"

    async def test_by_id_names_the_post_reddit_returned_nothing_for(self, no_limiter):
        route = route_reddit_url(
            "https://www.reddit.com/by_id/t3_1yhqmes,t3_zzzzzzz,t3_1wg3ez4/"
        )
        session = _Session([Recorded("posts_by_ids_with_missing")])
        with _patched_session(session):
            result = await fetch_mapped_reddit(route, max_tokens=50_000, timeout=10)

        content = result["content"]
        assert "2 items returned" in content
        assert (
            "Reddit returned nothing for 1 requested item (deleted, removed or "
            "never existed): t3_zzzzzzz."
        ) in content
        # The posts either side of the missing one, in the order asked.
        assert "\n1. Critical unpatched vulnerabilities in orjson\n" in content
        assert '\n2. Trump may allow Ukraine to produce "less sophisticated" version' in content

    def test_substituted_post_is_an_error(self):
        from fetchaller.content.reddit_graphql import posts_by_ids_things

        result = posts_by_ids_things(
            {"data": {"postsInfoByIds": [{"id": "t3_other1", "postTitle": "x"}]}},
            ["t3_asked1"],
        )
        assert result == {
            "error": "Reddit's post lookup returned an invalid or substituted post."
        }


class TestRedditSortOption:
    """fetch's optional ``redditSort``: best (default), top, new, old,
    controversial, qa."""

    def test_best_is_reddits_confidence_and_the_default(self):
        from fetchaller.content.reddit import route_reddit_url_with_sort

        default = route_reddit_url_with_sort("https://www.reddit.com/comments/abc123/")
        best = route_reddit_url_with_sort(
            "https://www.reddit.com/comments/abc123/", sort="best"
        )
        url_best = route_reddit_url("https://www.reddit.com/comments/abc123/?sort=best")
        for route in (default, best, url_best):
            assert route.requests[-1].variables["sortType"] == "CONFIDENCE"

    @pytest.mark.parametrize(
        ("sort", "enum"),
        [("top", "TOP"), ("new", "NEW"), ("old", "OLD"),
         ("controversial", "CONTROVERSIAL"), ("qa", "QA")],
    )
    def test_option_wins_over_the_url_and_stays_on_the_canonical_url(self, sort, enum):
        from fetchaller.content.reddit import route_reddit_url_with_sort

        route = route_reddit_url_with_sort(
            "https://www.reddit.com/r/Python/comments/abc123/title/?sort=new&limit=3",
            sort=sort,
        )
        assert route.kind == "thread"
        assert route.requests[-1].variables["sortType"] == enum
        assert route.requests[-1].variables["count"] == 3
        assert parse_qs(urlparse(route.canonical_url).query)["sort"] == [sort]

    def test_option_never_resorts_a_listing(self):
        from fetchaller.content.reddit import route_reddit_url_with_sort

        listing = route_reddit_url_with_sort(
            "https://www.reddit.com/r/Python/top/?t=week", sort="new"
        )
        assert listing.kind == "listing"
        assert urlparse(listing.requests[0]).path == "/r/Python/top.json"

    def test_url_sorts_outside_the_option_still_work(self):
        for sort in ("random", "live", "confidence"):
            route = route_reddit_url(f"https://www.reddit.com/comments/abc123/?sort={sort}")
            assert route.requests[-1].variables["sortType"] == sort.upper()

    async def test_fetch_rejects_a_sort_outside_the_option(self):
        from fetchaller.tools.fetch import fetch_url

        result = await fetch_url(
            "https://www.reddit.com/comments/abc123/", reddit_sort="random"
        )
        assert result == {
            "error": "redditSort must be one of: best, top, new, old, controversial, qa."
        }

    def test_server_publishes_and_validates_the_option(self):
        from fetchaller import server

        assert server._TOOL_ENUMS[("fetch", "redditSort")] == {
            "best", "top", "new", "old", "controversial", "qa",
        }
        assert "redditSort" in server._TOOL_ARGUMENTS["fetch"]


class TestAllowances:
    """Reddit counts listings, GraphQL reads and web pages apart, so one that is used up stops no other."""

    _HOT = "https://www.reddit.com/r/Python/hot.json"
    _LISTING = {"kind": "Listing", "data": {"children": [], "after": None}}

    def _listing(self, used: int = 3):
        return _gql(
            self._LISTING,
            headers={
                "x-ratelimit-used": f"{used}",
                "x-ratelimit-remaining": f"{100 - used}",
                "x-ratelimit-reset": "280",
            },
        )

    @pytest.mark.parametrize("gives_up", [False, True])
    async def test_a_listing_waiting_for_its_allowance_holds_up_no_profile(self, virtual_clock, gives_up):
        queue = RedditRequestQueue()
        session = _Session([self._listing(99), _gql({"data": {}}), self._listing()])
        await fetch_reddit_json(self._HOT, session, queue, 10)
        start = time.monotonic()
        waiting = asyncio.create_task(fetch_reddit_json(self._HOT, session, queue, 300))
        await asyncio.sleep(1)
        if gives_up:
            waiting.cancel()

        profile = await fetch_reddit_graphql(user_profile_request("spez"), session, queue, 10)

        assert profile == {"data": {"data": {}}}
        assert time.monotonic() - start == 1
        if not gives_up:
            assert await waiting == {"data": self._LISTING}
            assert time.monotonic() - start == 281
        await queue.stop()

    async def test_a_rate_limited_profile_holds_only_such_reads_and_for_a_minute(self, virtual_clock):
        queue = RedditRequestQueue()
        profile = user_profile_request("spez")
        await fetch_reddit_json(self._HOT, _Session([self._listing()]), queue, 10)

        limited = await fetch_reddit_graphql(
            profile, _Session([wafer.RateLimited(GQL_URL, retry_after=None)]), queue, 10
        )

        assert limited == {"error": "Rate limited. Retry after 60s."}
        assert "data" in await fetch_reddit_json(self._HOT, _Session([self._listing(6)]), queue, 10)
        held = await fetch_reddit_graphql(profile, _Session([]), queue, 10)
        assert "post searches are on hold after Reddit rate-limited one. The next can go in 60s" in held["error"]
        await queue.stop()

    async def test_a_json_address_spends_the_listing_allowance_and_a_page_does_not(self):
        from fetchaller.security.ssrf import HostVerdict
        from fetchaller.tools.fetch import fetch_url

        spent = self._listing(99)
        spent.url, spent.content, spent.text = self._HOT, b"{}", "{}"
        spent.headers["content-type"] = "application/json"
        page = _Response(headers={"content-type": "text/html"})
        page.url, page.content, page.text = "https://www.reddit.com/r/Python/", b"<p>page</p>", "<p>page</p>"
        queue = RedditRequestQueue()
        with (
            patch("fetchaller.tools.browse_reddit._get_session", AsyncMock(return_value=_Session([spent, page]))),
            patch("fetchaller.tools.fetch.check_host", AsyncMock(return_value=HostVerdict("www.reddit.com", False, []))),
        ):
            assert "error" not in await fetch_url(self._HOT, reddit_queue=queue, timeout=120)
            again = await fetch_url(self._HOT, reddit_queue=queue, timeout=120)
            read = await fetch_url(page.url, raw=True, reddit_queue=queue, timeout=120)

        assert "allowance for listings and other JSON reads is nearly used up (99 of 100 units" in again["error"]
        assert read["content"] == "<p>page</p>"
        await queue.stop()


class TestRaisedRateLimitOnHtmlAndWikiReads:
    """wafer raises RateLimited (0.7.21: at once when Retry-After exceeds the time left)."""

    async def test_html_read_sets_the_queue_backoff(self):
        from fetchaller.tools.reddit_fetch import _fetch_reddit_html

        queue = MagicMock(spec=RedditRequestQueue)
        queue.enqueue.side_effect = _run_now
        session = _Session([wafer.RateLimited("https://www.reddit.com/r/x/", retry_after=45.0)])
        result = await _fetch_reddit_html(
            "https://www.reddit.com/r/x/", session, queue, time.monotonic() + 30
        )
        assert "Rate limited by Reddit. Retry after 45s." in result["error"]
        queue.set_backoff.assert_called_once_with(429, retry_after=45.0, budget="web")

    async def test_html_read_without_a_queue_defers_the_limiter(self):
        from fetchaller.tools.reddit_fetch import _fetch_reddit_html

        session = _Session([wafer.RateLimited("https://www.reddit.com/r/x/", retry_after=None)])
        with (
            patch("fetchaller.tools.reddit_fetch.reddit_limiter.wait", AsyncMock()),
            patch("fetchaller.tools.reddit_fetch.reddit_limiter.defer") as defer,
        ):
            result = await _fetch_reddit_html(
                "https://www.reddit.com/r/x/", session, None, time.monotonic() + 30
            )
        assert "Retry after 60s." in result["error"]
        defer.assert_called_once_with(60.0)
