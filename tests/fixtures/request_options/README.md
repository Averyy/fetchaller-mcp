# Answers to a POST

Each file is a site's real answer to `POST` with the body `{}` (sent as `application/json`), read anonymously
through fetchaller's `fetch_url` on wafer 0.7.22 (macOS) on 2026-12-11, one request per site. Recorded as
received, except that the anonymous session's form token reads `SCRUBBED`.

- `avidbots_careers_post.html`: https://avidbots.com/company/careers/ (07:07 EST), HTTP 200,
  `text/html; charset=utf-8`. Carries the BambooHR embed widget (`<div id="BambooHR" data-domain=...>`). The
  SilverStripe form's `SecurityID` reads `SCRUBBED`.
- `skywatch_careers_post.html`: https://skywatch.com/careers/ (07:07 EST), HTTP 200, `text/html; charset=UTF-8`.
  Carries the Ashby embed script (`<script src="https://jobs.ashbyhq.com/skywatch/embed">`).
- `phpbb_community_post.html`: https://www.phpbb.com/community/ (07:09 EST), HTTP 200,
  `text/html; charset=UTF-8`, after wafer cleared a Cloudflare challenge in its browser and resent the POST.
  A phpBB board index with its Atom feed links. The login form's `form_token` reads `SCRUBBED`.

Two other sites asked the same way had no HTML page to record: `careers.oatly.com/jobs` (a Teamtailor career
site) answered HTTP 404, and `meta.discourse.org/latest` HTTP 403 with the plain-text body
`Client challenge clearance required`.
