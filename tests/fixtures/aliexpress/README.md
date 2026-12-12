Real AliExpress answers, captured live through fetchaller's own readers (wafer
0.7.22, macOS) on 2026-12-10 and 2026-12-11. Search pages and the rendered
product page were read with `SHOPPING_COUNTRY=GB`/`SHOPPING_CURRENCY=GBP`; MTop
product reads ask for USD/US unless named GBP.
Trimming only removes parts of an answer, and nothing kept is edited. A search
page echoes the visitor's IP address in its scripts and `pageInfo.trace`, both
dropped.

MTop (`acs.aliexpress.com/h5/mtop.aliexpress.pdp.pc.query/1.0/`), each a JSON
record of the request URL (its signature included), status, `content-type`,
`set-cookie` and body:

- `mtop_bootstrap_user_validate.json` (2026-12-10): the bootstrap read (data
  `{}`, token `undefined`) blocked: `FAIL_SYS_USER_VALIDATE`, `RGV587_ERROR`,
  an issued TMD URL, no `_m_h5_tk`.
- `mtop_pdp_1005006121923099_user_validate.json` (2026-12-10): the product read
  that followed, sent with no token, blocked the same way.
- `mtop_bootstrap_token_empty.json` (2026-12-10): the bootstrap read after the
  TMD solve: `FAIL_SYS_TOKEN_EMPTY` and a new `_m_h5_tk`.
- `mtop_pdp_1005006121923099.json` (2026-12-10): the product read signed with
  that token: `SUCCESS`.
- `mtop_pdp_1005000000000001_not_exist.json` (2026-12-10): a product that does
  not exist: `SUCCESS` with `errorCode: SITEM_NOT_EXIST` (its `i18n` table cut).
- `mtop_pdp_1005012376145506_unavailable.json` (2026-12-11, wafer 0.8.0
  candidate): the product read (US, `_lang` en_US) for an item not sold to the
  US, signed after a solved TMD challenge: `SUCCESS` holding only `bigBossBan`,
  `errorCode: SITEM_BAN_NO_AVAIL_SKU` and its tip (its `i18n` table cut).
- `mtop_pdp_1005012376145506_ca.json` (2026-12-11, wafer 0.8.0 candidate): the
  same item asked for CA/CAD with `_lang` en_CA: `SUCCESS`, the whole product,
  its shipping in `deliveryLayoutInfo` (`i18n` tables cut).
- `mtop_bootstrap_token_empty_second_session.json` (2026-12-11): another
  session's bootstrap read, another token.
- `mtop_pdp_1005006121923099_gbp.json` (2026-12-11): the product read in
  GBP/GB, prices in the fullwidth `￡`.
- `mtop_pdp_1005006121923099_token_expired.json` (2026-12-11): the product read
  signed with the 2026-12-10 token after it expired:
  `FAIL_SYS_TOKEN_EXOIRED` and, in the same answer, the next `_m_h5_tk`.
- `mtop_pdp_1005006121923099_after_token_refresh.json` (2026-12-11): the
  client's retry of that read, signed with the token the expiry answer set:
  `SUCCESS`.

Reviews (`feedback.aliexpress.com/pc/searchEvaluation.do`, 2026-12-10), bodies
as received: `feedback_1005006121923099.json` (173 reviews, page 1) and
`feedback_1005000000000001.json` (none).

Search (`www.aliexpress.com/w/wholesale-<query>.html`), the page's init-data
script only, its `pageInfo.trace` dropped:

- `search_ld2450_gb.html` (2026-12-10): "ld2450", 471 results; five of its
  items kept (positions 1, 2, 8, 12, 28), the first a new-shopper price.
- `search_as7343_price_asc_3_15_gb.html` (2026-12-10): "AS7343 spectral sensor
  module", `sortType=price_asc&minPrice=3&maxPrice=15`: `zero_result` while
  counting 47.
- `search_carlinkit_ccpa_c2air_gb.html` (2026-12-11): "Carlinkit CCPA-C2Air":
  `zero_result` counting 0, tip `forbidden_keywords`.
- `search_ld2450_gb_markup.html` (2026-12-10): the "ld2450" page's markup, its
  scripts, styles, SVG and comments dropped.

`item_1005006121923099_browser_render_gb.html` (2026-12-11): the product page
as wafer's browser rendered it for the product fallback, GB/GBP cookie set;
scripts other than its JSON-LD, styles, SVG and comments dropped.
