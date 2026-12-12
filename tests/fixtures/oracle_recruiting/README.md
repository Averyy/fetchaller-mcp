Real Oracle Recruiting Cloud answers from Oracle's own tenant
(`eeho.fa.us2.oraclecloud.com`, site `CX_45001`), captured on 2026-12-10 with
wafer 0.7.22's ordinary `AsyncSession` (no cookie, no login). Bodies are whole
and unedited.

- `search_software_engineer_canada.json`:
  `recruitingCEJobRequisitions?onlyData=true&expand=requisitionList&finder=findReqs;siteNumber=CX_45001,limit=25,keyword="software%20engineer",location="Canada"`.
  One requisition, matched to Canada by its *secondary* location (Kitchener),
  while the row names only its primary one (Nashville).
- `search_software_engineer_canada_secondary_locations.json`: the same finder
  with `expand=requisitionList.secondaryLocations`. The row now carries
  `secondaryLocations`.
- `requisition_352443.json`:
  `recruitingCEJobRequisitionDetails?expand=all&onlyData=true&finder=ById;Id="352443",siteNumber=CX_45001`.

- `uber_jobs_page_signin_link.html`: `GET https://jobs.uber.com/en/jobs/`
  (Uber's careers page), trimmed to the one `<a>` start tag that links its
  Fusion host, verbatim.
