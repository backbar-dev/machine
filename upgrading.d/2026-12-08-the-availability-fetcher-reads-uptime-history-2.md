## 2026-12-08: The availability fetcher reads the uptime history's second format

Auto-apply: yes

The `availability-fetch` role now reads `backbar.uptime-history/2`, in which
each check also records whether the page's expected text was found and
whether reading the body failed. The fetcher counts a check as answered only
when the status is 200, the expected text was found and the body was read
without error. It adds three measures to the availability record (checks with
a 200 but without the expected text, checks with a read error, and gaps the
checker recorded) and names the checker's single vantage in the record's
method. It still reads `backbar.uptime-history/1` for this release only, and
that support will be removed in the next release.

**Operator actions.** A server that does not enable the role needs none. A
server that does should change `availability_fetch_url` to the checker's
`data` branch,
`https://raw.githubusercontent.com/backbar-dev/uptime/data/history.json`,
because the checker no longer keeps its history on `main`.
