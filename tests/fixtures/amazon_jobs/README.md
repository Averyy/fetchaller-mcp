Real `GET https://www.amazon.jobs/en/search.json` answers captured on
2026-12-10 with wafer 0.7.22's ordinary `AsyncSession` (no cookie, no login).
Each is trimmed to the postings the tests read: the `jobs` array keeps those
records whole and in Amazon's order, and every other key is unchanged.

- `search_toronto.json`: `country=CAN`, `normalized_location[]=Toronto, Ontario, CAN`,
  `result_limit=100` (136 hits, 100 returned). Kept: 10626065 (four Canadian
  bands, a `|` in its title), 10618566 (one Toronto band), 10612506 (an hourly
  CAD band), 10601090 (no band).
- `search_hourly_usa.json`: `base_query=hourly`, `country=USA`,
  `result_limit=100` (3460 hits). Kept: 10536115, whose pay tail lists several
  cities twice in two spellings (`USA, MD, FREDERICK` and `USA, MD, Frederick`)
  with the same band. 31 of the 100 postings returned did the same.
