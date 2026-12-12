Real costco.ca and Costco service answers, captured live through fetchaller's
readers (wafer 0.7.22, macOS) on 2026-12-10, at the site's own default location
(M4V 2H7, ON; no location of ours was sent). Trimming only removes parts of an
answer; nothing kept is edited.

- `ca_televisions_page_config.html`: `www.costco.ca/televisions.html`, cut to
  the five React Server Component scripts that carry the page's search
  service, its headers and template, the location defaults and the API key
  (the reader finds the same config in both).
- `ca_product_lindt_100462299.html`: a product page on the HTML path
  (`/p/-/lindt-lindor-assortiment-de-chocolats-cornet-900-g/100462299?langId=-24`,
  read 2026-12-10 01:05 UTC), its scripts, styles, SVG and comments dropped.
- `ecom_sales_locations_default.json`: `ecom-api.costco.com/core/warehouse-locator/v1/salesLocations.json?latitude=43.681&longitude=-79.399&limit=50`,
  its location list cut to the first six.
- `ecom_distribution_centers_m4v2h7.json`: `.../location/distributioncenters?destinationPostalCode=M4V%202H7&stateCode=ON`, as received.
- `grs_ca_televisions.json`: the catalogue (`gdx-api.costco.com/catalog/search/api/v1/search`)
  for the televisions category: four products kept with their inventory rows,
  the facets cut to brands and category, `pageScaffold` dropped.
- `grs_ca_keyword_tv.json`: its answer to the keyword "tv", as received (no
  products, a `redirectUri` to the televisions page).
- `grs_ca_televisions_after_tv_redirect.json`: the televisions category read
  after that redirect, trimmed like `grs_ca_televisions.json`.
- `grs_com_laptop.json`: costco.com's catalogue answer to the keyword
  "laptop" (2026-12-10 22:07 UTC, the call signed in wafer's browser against
  Kasada), at the site's default location (warehouse `1-wh`, 98101 WA): two
  products kept with their inventory rows, the Acer at its listed price and
  the HP whose `disp_price_in_cart_only` is set; the facets cut to brands,
  `pageScaffold` dropped.
