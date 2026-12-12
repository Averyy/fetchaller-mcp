Captured from the real Google Docs research-search endpoint on 2026-10-25 with
wafer's ordinary AsyncSession, no login or cookies, redirects disabled. JSON
bodies retain Google's original XSSI guard and response envelope.

- `page1.json`, `page2.json`: `Python asyncio documentation`, English, ten
  requested results, cursors `CAA=` / `CAo=`. Ten organic results each, no overlap.
- `empty.json`: `site:example.invalid wafer-search`, English, cursor `CAA=`.
  The response message omits records and the next cursor.
- `banff.json`: `Banff National Park`, English, cursor `CAA=`. General web
  results headed by Parks Canada; the document does not scope the search.
- `french.json`: `musée du Louvre Paris`, French, cursor `CAo=`. Unicode
  titles/snippets and French destinations on a real second page. The public
  tool currently fixes language to English; this fixture checks the decoder.

The first three captures used the verified SIG Autoscaling document; the last
two used the verified Code Organization document. Both IDs and provenance are
recorded in `docs/google-search-document-pool.json`.

Later captures, same endpoint and request shape (English, ten results):

- `louvre_page1.json`, `louvre_page2.json` (2026-12-10): `Louvre musée & "art"`,
  cursors `CAA=` / `CAo=` (the cursor page 1 returned). Page 2 repeats one
  page-1 result (the YouTube video).
- `server_error.json` (2026-12-08 13:07:05 GMT): HTTP 500 for `best hiking
  boots 2026`, cursor `CAA=`, from the 500-rate investigation. Google answered
  the same request on two other documents with 500 again right after.
