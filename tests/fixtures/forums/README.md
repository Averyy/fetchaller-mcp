# Forum captures

Real responses read anonymously through fetchaller's `fetch_url` on wafer 0.7.22, HTTP 200.

2026-12-10:

- `vwvortex_5357.rss`: https://www.vwvortex.com/forums/golf-vii-r.5357/index.rss (XenForo), as received
- `vwvortex_thread_9588719.html`: https://www.vwvortex.com/threads/smoke-on-start-up.9588719/ (root posts 4 to
  the next-to-last removed; the first three and the last kept)
- `rdforum_index.html`: https://www.rdforum.org/ (XenForo)
- `discourse_meta_latest.html`: https://meta.discourse.org/latest (the `data-preloaded` JSON removed)

2026-12-11:

- `phpbb_community_index.html`: https://www.phpbb.com/community/ (phpBB's own board)
- `tenforums_index.rss`: https://www.tenforums.com/forums/-/index.rss (XenForo; the feed `fetch` discovered
  from https://www.tenforums.com/), as received

HTML trimming only: inline scripts, styles, SVGs and comments removed, `<link>`s kept. XenForo's anonymous
session attributes (`data-csrf`, `data-session-activity`) and phpBB's anonymous session id (`sid=` in its links)
read `SCRUBBED`.
