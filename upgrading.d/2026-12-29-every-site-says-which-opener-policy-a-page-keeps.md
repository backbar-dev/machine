## 2026-12-29 — Every site says which opener policy a page keeps

Auto-apply: yes

- The route renderer writes the same lines at the top of every site, except the
  sign-in gateway's own. A browser built on Chromium receives the
  `Cross-Origin-Opener-Policy` that the app sends, and every other browser
  receives the header's default, `unsafe-none`.
- The access log and Caddy's own log shorten the addresses in a `Refresh`
  header, as they do those in a `Location` header.
- The renderer refuses a site in `apps/` whose Caddy file sets
  `Cross-Origin-Opener-Policy` itself, and names the line. An app may still
  send the header, and a `header_down` line in its proxy may still set it.
- This entry changes nothing in `apps/auth`. The entry "The sign-in gateway with
  guard contract 7" says when to change the gateway's image, whichever image
  your server pins now.
- An app that sends its own `Cross-Origin-Opener-Policy` and saves pages in a
  service worker passes `ignoreVary: true` to `match` and `delete`.

**Operator actions.** If the renderer refuses a site, remove the line it names,
run `bash scaffold/docker/render-caddy-routes.sh` and commit `.generated`.

A site that you wrote in the server's `Caddyfile`, and not under `apps/`, does
not pass through the renderer. Remove any `Cross-Origin-Opener-Policy` line from
it, and put these lines at the top of each such site:

```caddy
@scaffold_opener_default not header_regexp Sec-CH-UA "\"Chromium\";v=\""
header {
	match {
		header Cross-Origin-Opener-Policy *-*
	}
	+Vary Sec-CH-UA
}
header @scaffold_opener_default Cross-Origin-Opener-Policy unsafe-none
header @scaffold_opener_default {
	Cross-Origin-Opener-Policy unsafe-none
	defer
}
```
