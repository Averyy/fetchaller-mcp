# fetch_url integration captures

Real answers for `tests/test_fetch_integration.py`, read anonymously through fetchaller's own path (`fetch_url`,
`search_reddit`, `browse_reddit`) on wafer 0.7.22, macOS. Each `<name>.meta.json` records the request it answered
(method, URL, GraphQL body), the status, `content-type` and `location`, the URL the answer came back from, wafer's
emulation and the body file. Metas whose body is `../<dir>/...` point at a capture another suite already holds (its
own README has the provenance).

Trimming only: inline scripts (JSON data scripts kept), styles, SVGs (kept on RedFlagDeals pages) and comments
removed from HTML, `<link>`s always kept; Reddit listings cut to their first post. Scrubbed: the visitor's
IP-derived country (Reddit's `geo_filter` and `country`, blanked), Reddit's anonymous session and render ids, CSP
nonces and GraphQL `traceID` (blanked, as in `fixtures/reddit`), and the anonymous CSRF tokens of XenForo
(`data-csrf`) and BimmerPost (`csrf-token`), which read `SCRUBBED`. Nothing kept is otherwise edited.

2026-12-11:

- `example_com`: https://example.com/, as received
- `vbforums_thread_912407`: https://www.vbforums.com/showthread.php?912407-VB6-WebBrowser-Navigator&goto=newpost
  (vBulletin 4.2.5; wafer's browser cleared Cloudflare and passed the page through, from the post the link jumps to)
- `rfd_search_roborock`: https://forums.redflagdeals.com/search.php?keywords=roborock
- `tenforums_home`: https://www.tenforums.com/ (the page that links `forums/tenforums_index.rss`)
- `reddit_homelab_hot_limit1`: https://www.reddit.com/r/homelab/hot.json?limit=1
- `reddit_premium`: https://www.reddit.com/premium/
- `reddit_spez_gilded`: https://www.reddit.com/user/spez/gilded.json?limit=25, a 301 to the profile
- `reddit_python_hot_query`: https://www.reddit.com/r/python/hot.json?query=caller-a-private-query
- `reddit_search_python_query`: `SearchPosts` for "caller-a-private-query" in r/python, newest, one result
- `reddit_python_hot_limit1`: https://api.reddit.com/r/python/hot.json?limit=1&raw_json=1
- `reddit_shortlink_1wxmzo5`: https://redd.it/1wxmzo5, a 301 to the thread `fixtures/reddit` holds
- `reddit_quarantined_about`: https://www.reddit.com/r/TheRedPill/about.json, a structured 403 (`quarantined`)
- `reddit_oauth_me`: https://oauth.reddit.com/api/v1/me, the anonymous app identity's feature flags
- `reddit_mod_mail`, `reddit_mail_all`, `reddit_login_mail_all`: https://mod.reddit.com/mail/all, its 302 to
  www, that page's 302 to the login page, and the login page
- `reddit_chat_subdomain`, `reddit_chat`: https://chat.reddit.com/, its 301 to www, and https://www.reddit.com/chat/
- `reddit_api_python`: https://api.reddit.com/r/Python
- `amazon_http_redirect`: http://www.amazon.com/dp/B09B8V1LZ3, CloudFront's 301 to https, as received
- `fccid_2AC7Z-ESPWROOM32`: https://fccid.io/2AC7Z-ESPWROOM32, the filing, as received (no gate was served)

2026-12-10 (captured for the content suites, kept here with their `<link>`s):

- `bimmerpost_showforum_944`:
  https://u11.bimmerpost.com/forums/showforum/944/general-bmw-x1-and-x2-discussion-u11-u10-2023
- `rfd_viewtopic_2836304`: the RFD board feed's `viewtopic.php?t=2836304&amp;p=41427834` link as it was requested,
  a 302 to the thread
- `rfd_thread_2836304`: that 302's target
- `vacuumwars_compare_redirect`: https://vacuumwars.com/compare/, a 301 to the article
