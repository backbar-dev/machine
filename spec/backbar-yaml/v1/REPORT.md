# The report tool

`scripts/server/backbar_report.py` prints A11's report for one copy. It reads the copy's two files with the
same reader and checks as `check-backbar.py`, so a refused file gives no report (exit status 1). It does not
change the spec's text: each line is A11's sentence, with a copy's own values filled in.

    backbar_report.py backbar.yaml [backbar-decisions.yaml] [--runtime FILE] [--format text|json] [--copy NAME]
    backbar_report.py --summary backbar.yaml backbar-decisions.yaml [--previous backbar.yaml [backbar-decisions.yaml]]

## Text output

Each line starts with its mark in brackets: `E`, `S`, `A`, `E/A` (E for one reading, A for another, as A11's
Mark column says), `E/S`, with `, partial` after a mark that A11 says is partial. Lines about the whole server
come first, under "Whole server". The rows that A11 says are shown first, or at the top of the app's section,
come first in the copy's section; every other row follows in A11's order.

## JSON output (`--format json`)

    {
      "report": 1,
      "copy": "requests",
      "title": "Equipment requests",
      "server": [ <row>, ... ],
      "rows": [ <row>, ... ]
    }

Each row is `{ "row", "subject", "line", "mark", "partial", "known" }`.

- `row` is a stable machine name from this list, in A11's order: `waiting-change`, `no-administrator-key`,
  `health-information`, `missing-feature`, `nothing-kept`, `not-backed-up`, `trusts-every-container`,
  `data-class`, `who-may-reach`, `identity-source`, `within-the-site`, `public-parts`, `openings`,
  `network-readers`, `emergency-cards`, `framing`, `webhooks`, `outbound`, `refused-outbound`, `browser`,
  `email`, `retention`, `storage-and-backup`, `own-image-files`, `health`, `protections-without`,
  `sign-in-limits`, `login`, `declaration-writer`, `approval`, `cookies`.
  A row name may appear more than once, one line for each route, folder, container or protection.
- `subject` is the A11 table's Subject.
- `known` is `false` when the line only says that the value is not known yet.
- `report` is the format's version. A new key may be added within a version; a key is never renamed or removed
  within it.

## The runtime file (`--runtime`)

A JSON object. Every key is optional.

| Key | Value | Used by |
|---|---|---|
| `verified` | `true` when the image's digest has passed CI's check (A7). Default `false`, so the copy is reported as connected. | `health-information`, `data-class`, `identity-source`, `within-the-site` |
| `proxy_address` | The copy's proxy address, such as `10.232.1.2` | `identity-source` |
| `refused_outbound_week` | Whole number of refused attempts this week | `refused-outbound` |
| `approval` | `{ "date": "2026-12-15", "image_updates_since": true }` | `approval` |
| `elevated_access_limit` | Text such as `8 hours` | `sign-in-limits` (health-class copies) |
| `missing_features` | List of `network_readers`, `cards`, `directory` that the sign-in service lacks | `missing-feature` |
| `declaration_written_by_administrator` | `true` for an image with no label (A1) | `declaration-writer` |
| `waiting_change` | `{ "adds": "requests", "grants": "email" }` | `waiting-change` (server section) |
| `administrator_key` | `false` when `/etc/ssh/allowed_signers` lists no administrator key | `no-administrator-key` (server section) |

A row that needs a value the file lacks (`identity-source`, `refused-outbound`, `sign-in-limits`, `approval`)
is printed as its subject and this one sentence: "Not known yet: the running server has not supplied this."
A row that exists only when the server reports a condition (`missing-feature`, `waiting-change`,
`no-administrator-key`, `declaration-writer`) is left out when the file does not report it.

## The hold alert's summary (`--summary`)

One line, in A11's first row's words, naming what the change adds and grants: "A change is waiting for your
approval: adds the app requests; grants email, outbound to api.bom.gov.au. Nothing in it is live yet." With
`--previous`, the copy is not new, so only the grants added ("grants …") and removed ("removes …") are named.

## Tests

`scripts/tests/test_backbar_report.py` holds a golden text and JSON report for every valid example (in
`scripts/tests/fixtures/backbar-report/`, rendered with the fixture `runtime.json`), a test for each row of A11's
table, and a test that each relaxed protection and unbacked folder in every valid pair produces its line.
`UPDATE_GOLDEN=1` rewrites the goldens.
