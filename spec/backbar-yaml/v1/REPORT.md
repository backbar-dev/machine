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

Each row is `{ "row", "subject", "line", "mark", "partial", "known", "source" }`, with the optional keys `request`,
`grant` and `observed` described below.

- `row` is a stable machine name from this list, in A11's order: `waiting-change`, `no-administrator-key`,
  `health-information`, `missing-feature`, `nothing-kept`, `not-backed-up`, `trusts-every-container`,
  `data-class`, `who-may-reach`, `identity-source`, `within-the-site`, `public-parts`, `openings`,
  `loopback`, `network-readers`, `emergency-cards`, `framing`, `webhooks`, `outbound`, `refused-outbound`, `browser`,
  `email`, `directory`, `retention`, `storage-and-backup`, `own-image-files`, `health`, `memory`,
  `protections-without`,
  `sign-in-limits`, `login`, `declaration-writer`, `approval`, `cookies`.
  A row name may appear more than once, one line for each route, folder, container or protection.
- `subject` is the A11 table's Subject, except for `declaration-writer`, whose subject "Declaration" is from A1 and not in A11's table.
- `known` is `false` when the line only says that the value is not known yet.
- `source` is a list of the inputs the row was drawn from, always present and never empty: `"backbar.yaml"`,
  `"backbar-decisions.yaml"` (when the row carries a grant and the copy has a decisions file) and `"runtime"`
  (when the row used a runtime value, or needed one that the file lacked). The rows about the whole server and
  the `declaration-writer` and `approval` rows come from `"runtime"` alone.
  The `browser` row for a third-party product cites the `third_party` grant. Only `"backbar-decisions.yaml"`
  supplies the row unless the product also declares a `browser` object. In that case the row cites both
  files and includes the object and its matching grants. The product still sets its own policy.
- `request`, `grant` and `observed` give, as separate values, what the app asked for, what the server granted and
  what the running server reported, so that a caller need not read them out of `line`. Each is present only where
  it applies.
  - `request` is the part of `backbar.yaml` that the row reports, as plain JSON in the file's own keys, such as
    `{ "outbound": [ ... ] }`, `{ "routes": [ ... ] }`, `{ "data": { "class": "personal" } }` or
    `{ "storage": [ ... ] }`. For a container other than the web service, it also names the container as
    `"service"`. Every value in it is a value that `backbar.yaml` holds.
  - `grant` is a list of the grants in `backbar-decisions.yaml` that answer the request, each as
    `{ "kind", "target", "why" }`. `target` is what the grant names (a host, a path, a class, a list of networks or a
    container), or `null` when the grant names nothing. A grant may add `methods`, `size`, `relax`, `capabilities`
    or `container`, where they tell two grants of one kind apart. `grant` is `null` when the row needs a grant and
    none exists, and is left out when the row needs none.
  - `observed` is an object of the runtime values the row used, under the runtime file's own keys, such as
    `{ "refused_outbound_week": 4 }`. It is left out without `--runtime`, and for any value the file lacks.
  The `loopback` row names the copy in `target` and its local TCP port in `port`. Its only source is the decisions file.
  Every grant kind is carried by some row. A `directory` grant is carried by the `directory` row while the
  running server offers the directory, and by the `missing-feature` row when the server reports it missing.
- `report` is the format's version. A new key may be added within a version; a key is never renamed or removed
  within it.

A row with all three keys, as printed for a copy that may send data to one outside host:

    {
      "row": "refused-outbound",
      "subject": "Refused outbound",
      "line": "4 attempts to other names were refused this week at the egress proxy. A name the app could not look up is not counted.",
      "mark": "E",
      "partial": true,
      "known": true,
      "request": { "outbound": [ { "host": "api.bom.gov.au", "purpose": "the forecast on the ward board" } ] },
      "grant": [ { "kind": "outbound", "target": "api.bom.gov.au", "why": "the forecast" } ],
      "observed": { "refused_outbound_week": 4 },
      "source": [ "backbar.yaml", "backbar-decisions.yaml", "runtime" ]
    }

## The runtime file (`--runtime`)

A JSON object. Every key is optional.

| Key | Value | Used by |
|---|---|---|
| `verified` | `true` when the image's digest has passed CI's check (A7). Default `false`, so the copy is reported as connected. | `health-information`, `data-class`, `identity-source`, `within-the-site` |
| `proxy_address` | The copy's proxy address, such as `10.232.1.2` | `identity-source` |
| `refused_outbound_week` | Whole number of refused attempts this week | `refused-outbound` |
| `approval` | `{ "date": "2026-12-15", "image_updates_since": true }` | `approval` |
| `elevated_access_limit` | Text such as `8 hours` | `sign-in-limits` (health-class copies) |
| `missing_features` | List of `network_readers`, `cards`, `directory` that the sign-in service lacks | `missing-feature`, `directory` |
| `declaration_written_by_administrator` | `true` for an image with no label (A1) | `declaration-writer` |
| `waiting_change` | A list of the phrases that `--summary` prints, such as `["adds the app requests", "grants email"]` | `waiting-change` (server section) |
| `rendered_from_backbar_yaml` | `true` when Machine rendered the copy from its `backbar.yaml`, so that it receives `BACKBAR_PROXY_ADDRESS`. Default `false`: a hand-wired copy has no identity line. | `identity-source` |
| `administrator_key` | `false` when `/etc/ssh/allowed_signers` lists no administrator key | `no-administrator-key` (server section) |

A row that needs a value the file lacks (`refused-outbound`, `sign-in-limits`, `approval`, and
`identity-source` for a copy the file says was rendered from its `backbar.yaml` but whose proxy address it
lacks) is printed as its subject and this one sentence: "Not known yet: the running server has not supplied this."
A row that exists only when the server reports a condition (`missing-feature`, `waiting-change`,
`no-administrator-key`, `declaration-writer`) is left out when the file does not report it.

## The hold alert's summary (`--summary`)

One line, in A11's first row's words: "A change is waiting for your approval: …. Nothing in it is live yet." It
names each kind of widening that A7.1 lists, one phrase per kind:

| Kind | Phrase |
|---|---|
| A new copy | `adds the app NAME; grants …` |
| A removed copy | `removes the app NAME` |
| A new tag or repository for an image | `a new tag or repository for an image` |
| `subdomain` | `subdomain` |
| `deploy` | `deploy` |
| A change to the routes in `backbar.yaml` | `a change to the routes in backbar.yaml` |
| Any other change to `backbar.yaml` | `a change to backbar.yaml` |
| A grant added, changed or removed (a changed reason counts) | `grants …`, `changes the grant …`, `removes the grant …` |
| A raised memory ceiling | `a raised memory ceiling` |
| A webhook check moved from a header to `app` | `a webhook check moved from a header to app` |
| Added capabilities | `added capabilities: KILL of web` |
| `backbar-server.yaml`, secrets, any other file | `a change to backbar-server.yaml`, `a change to secrets`, `a change to PATH`, such as `a change to docker-compose.yml`, for at most three paths of at most 120 characters, and `a change to another file`, once, for any other path, a longer one, or one with a space, a control character or a mark other than `. _ @ + -` |

A new digest of an image's own tag names nothing, because that is routine, and `--summary` then prints nothing. With two files, `--previous` names
the last accepted pair. With `--old-root` and `--new-root`, the tool compares two server repositories, which is
how it sees copies added or removed and files outside a copy's folder.

## For callers

The Backbar CLI's `backbar approve` and `backbar declare` call this script, pinned to a Machine release, and show
its text as it is. The CLI keeps no rules of its own.

- **No side effects.** The script reads the files it is given and writes only to standard output and standard
  error. It makes no network call and writes no file.
- **Exit status.** 0: the report or summary was printed (a summary of a routine change prints nothing).
  1: `backbar.yaml` or the decisions file was refused or could not be read; each reason is on standard
  error as `backbar_report: refused: …`. 2: the `--runtime` file or an `--old-root` or `--new-root`
  repository could not be read, or an argument was wrong.
- **Schema version.** The JSON's `report` key, now 1, as described above.
- **Unknown facts stay unknown.** Without `--runtime`, a row that needs the running server says so, and the
  identity row is left out. A caller never fills a value in.
- **Examples.** The golden files in `scripts/tests/fixtures/backbar-report/` are the reference outputs for every
  valid example pair, in both formats. A caller can check itself against them.

## Tests

`scripts/tests/test_backbar_report.py` holds a golden text and JSON report for every valid example (in
`scripts/tests/fixtures/backbar-report/`, rendered with the fixture `runtime.json`), a test for each row of A11's
table, and a test that each relaxed protection and unbacked folder in every valid pair produces its line. Further tests check
that every row has a `source`, that `observed` is absent without `--runtime`, that every grant of every valid pair
appears in some row's `grant` and that every `request` is drawn
from `backbar.yaml`.
`UPDATE_GOLDEN=1` rewrites the goldens.
