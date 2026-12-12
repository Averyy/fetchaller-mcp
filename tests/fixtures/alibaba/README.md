Real www.alibaba.com answers, captured live through fetchaller's own readers
(wafer 0.7.22, macOS) on 2026-12-10. No shop-locale cookie was set, so prices
are in the currency Alibaba picked for the session. Trimming only removes parts
of a page; nothing kept is edited.

- `products_usb_c_cable_pricef1_pricet2.html`: `/products/usb_c_cable.html?pricef=1&pricet=2`
  (71,050 results). The page's opening `window.__page__data_sse10={}` and its
  `_offer_list` script, the offers cut to six (positions 1, 2, 7, 11, 12, 19)
  and `offerResultData.resinTrace` dropped: Alibaba's trace of the request,
  which names the visitor's country and device cookie. Each offer's
  `trackInfo` is dropped too: a click-tracking string, unused by the reader,
  that names the visitor's country (`country_id`).
- `products_usb_c_cable_pricef1_pricet2_markup.html`: the same page's markup,
  its scripts, styles, SVG and comments dropped.
- `products_50_50_mix.html`: `/products/50_50_mix.html` (165,812 results), the
  last read of a "50/50 mix" search, trimmed the same way to three offers.
- `trade_search_pro_search_shell.html`: what `/trade/search?...keywords=50%2F50%20mix`
  ended on after its redirects: the "pro search" app shell, no results. It
  answered all three tries that day, and both of two more on 2026-12-11. The
  aplus beacon's `pageid` opened with the visitor's IP in hex; that part reads
  `[scrubbed]`.
- `product_1600670100526.html`: `/product-detail/_1600670100526.html`, its
  `window.detailData` script alone: `nodeMap` and the `globalData` keys the
  reader does not use (`abtest`, `buyer`, `certification`, `certificationLogos`,
  `extend`, `i18n`, `risk`, `seo`) dropped, and the visitor's `visitCountry`,
  `ipCountry` and `inventory.shippingToCountry` scrubbed.
