Real homedepot.com and homedepot.ca answers, captured live through fetchaller's
readers (wafer 0.7.22, macOS) on 2026-12-10, no store of ours selected.
Trimming only removes parts of an answer; nothing kept is edited.

homedepot.com, federation gateway (`/federation-gateway/graphql?opname=...`),
bodies as received unless noted:

- `com_product_204279858.json`: `productClientOnlyProduct` for 204279858.
- `com_reviews_204279858_page2.json`: `reviews`, page 2.
- `com_store_search_121_30339.json`: `storeSearch` for store 121 / 30339, its
  store list cut to the first three.
- `com_search_dewalt_nao24.json` and `com_listing_dewalt_brand_nao24.json`:
  `searchModel` for `/s/dewalt?NCNI-5&Nao=24`, the keyword read and the brand
  listing it was sent to.

homedepot.com pages on the HTML path, their scripts, styles, SVG and comments
dropped (the customer service page keeps its `window.__APOLLO_STATE__`):
`com_article_drill_bit_buying_guide.html`
(`/c/ab/drill-bit-buying-guide/9ba683603be9fa5395fab9026af9044`) and
`com_customer_service.html` (`/c/customer-service`, after the 301 from
`/c/customer_service`).

homedepot.ca: pages as their `<script id="hdca-state">` element alone, its
`transfer-translate*` tables dropped; services as received unless noted.

- `ca_product_1001918582_en.html` / `_fr.html`: the product page in English
  and French; `ca_product_1001918582_redirects.json`: the status and Location
  of the 301s that led there from `/product/m12-drill/1001918582` and
  `/produit/m12-perceuse/1001918582`.
- `ca_product_1001918582_localized_en.json` / `_fr.json`: `products-localized-basic`
  (store 7274); `ca_product_1001918582_promotions_en.json` / `_fr.json`: `promotions`.
- `ca_product_1001398390_not_found.html`: a product that does not exist.
- `ca_category_tools_department.html`: `/en/home/categories/tools.html`.
- `ca_search_drill_page2.html`: `/search?q=drill&page=2`;
  `ca_search_api_drill_page2.json`: its `/api/search/v1/search` answer, the
  products cut to three; `ca_drills_searchterm_drill_page2.json`: the Drills
  page that search redirects to, which answered `{"message":"OK"}`.
