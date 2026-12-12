# GitHub captures

Real pages read anonymously (no cookie, no login) through fetchaller's `fetch_url` on wafer 0.7.22, every
body recorded as received; the six `psf/requests` pages on 2026-12-10, the three `vercel` pages and the last
three below on 2026-12-11. All HTTP 200.

- `repo_psf_requests.html`: https://github.com/psf/requests
- `issues_psf_requests.html`: https://github.com/psf/requests/issues
- `issue_psf_requests_7662.html`: https://github.com/psf/requests/issues/7662
- `pull_psf_requests_6716.html`: https://github.com/psf/requests/pull/6716 (timeline items 5-24 of 25 removed)
- `release_psf_requests_v2.32.3.html`: https://github.com/psf/requests/releases/tag/v2.32.3
- `tree_psf_requests_src_requests.html`: https://github.com/psf/requests/tree/main/src/requests
- `org_vercel.html`: https://github.com/vercel
- `discussions_vercel_next.js.html`: https://github.com/vercel/next.js/discussions (discussion rows 6-24 of
  25 removed; the first five and the last kept)
- `search_requests_repositories.html`: https://github.com/search?q=requests&type=repositories
- `issue_psf_requests_6537.html`: https://github.com/psf/requests/issues/6537 (CRLF body, a deleted commenter,
  a comment hidden as spam)
- `issue_psf_requests_6902.html`: https://github.com/psf/requests/issues/6902 (a deleted author, closed as not
  planned)
- `tree_langchain-ai_langchain_libs_core.html`: https://github.com/langchain-ai/langchain/tree/master/libs/core
  (a directory README with badges)

Trimming only: inline scripts (the `application/json` data scripts the extractors read are kept), styles, SVGs,
`<link>`s and comments are removed. GitHub's per-visitor meta tags (`visitor-payload`, `visitor-hmac`,
`request-id`, `fetch-nonce`, `html-safe-nonce`, `octolytics-url`, `user-login`) are dropped, and the anonymous
session's form `authenticity_token` values read `SCRUBBED`. No other recorded value is edited.
