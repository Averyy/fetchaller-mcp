Real Eightfold answers captured on 2026-12-10 with wafer 0.7.22's ordinary
`AsyncSession` (no cookie, no login). Bodies are whole and unedited.

Netflix (classic generation, `explore.jobs.netflix.net`, group id `netflix.com`):

- `netflix_search_canada.json`: `GET /api/apply/v2/jobs` with
  `domain=netflix.com, query="", location=Canada, start=0, num=10,
  sort_by=relevance`. Ten positions and `count: 37`. The next page
  (`start=10`, not kept) also said `count: 37` with ten other positions, so
  `count` is the board's total, not `start + len(positions)`.
- `netflix_position_790319635726.json`: `GET /api/apply/v2/jobs/790319635726?domain=netflix.com`.

Microsoft (PCS-X, `apply.careers.microsoft.com`) was not recorded. A cold
`GET /api/pcsx/search` sent without the board page first answered
`429 "Please try again later"`, and per the load rules the host was not asked
again that day. No PCS-X record, and no `efcustomText*` tenant field, is in
these fixtures.
