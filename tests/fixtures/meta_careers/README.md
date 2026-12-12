Real metacareers.com answers captured on 2026-12-10 with wafer 0.7.22's
ordinary `AsyncSession` (no cookie of ours, no login).

- `job_details_1409421377908491.html`: `GET /profile/job_details/1409421377908491/`
  (a posting listed by the board's own `engineer` search that day). Trimmed to
  two elements of the page, each verbatim: the `application/ld+json`
  `JobPosting` script, and the `data-sjs` script carrying the internal
  `xcp_requisition_job_description` object (one newline between them).
  Scrubbed: the image host's edge label (`scontent-<pop>.xx`, the CDN edge
  chosen from the capturing machine's IP) reads `scontent.xx`.

Also recorded that day, with no body to keep: Meta's answer to a GraphQL POST
whose `doc_id` (`1000000000000001`) no deploy has published was **HTTP 404 with
an empty body**. The tests use that as a status-only answer.

The board's own search, captured in the discovery fixture
`tests/fixtures/discovery/meta_jobs_engineer.json`, ran
`CareersJobSearchResultsDataQuery` (doc_id `40084319704492118`), not the
`CareersJobSearchResultsV2DataQuery` this client names.
