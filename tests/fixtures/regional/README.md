# Public source fixtures

Captured 2026-09-27 from the public pages/endpoints described in the
[research notes](../../../docs/regional-collector.md#research-notes-checked-2026-09-27). These are historical parser fixtures,
not current readings. Methodist is reduced to the department identity/display
flags and timing fields. InQuicker schedules omit unrelated links and included
resources except the facility's identity fields, which the collector checks; slot
responses retain their original timestamps and offset. Forrest
City is reduced from the rendered public DOM (direct HTTP returned 403).
`methodist-widget.html` was captured later, on 2026-12-09, from the public
"ER Average Wait Time" widget: its five department rows are kept as served, the
rest of the page is dropped, and one inline script is added so tests can check
that script text is ignored.
No cookies, CSRF tokens, anonymous bearer tokens or patient information are stored.
