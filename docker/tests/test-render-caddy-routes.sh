#!/usr/bin/env bash
# Offline checks for the Caddy renderer (docker/render-caddy-routes.sh) and
# the global block run-caddy.sh assembles, run by CI's lint job and by hand:
#
#   bash docker/tests/test-render-caddy-routes.sh
#
# 1. The access-log token filter. The renderer stamps every site with a filter
#    that replaces a bearer token in the request line, the Referer, htmx's
#    Hx-Current-Url and a redirect's Location; run-caddy.sh puts the same
#    filter on Caddy's default logger. The two are extracted here and must be
#    identical, and the regex is then run through Go's regexp package, which
#    is the RE2 engine Caddy uses, against the token shapes the estate has
#    (a path token, a token with a file extension, a token inside a
#    percent-encoded rd= value) and against ordinary URLs that must stay
#    readable.
#
# 2. The route lint. Fixture snippets exercise the open-path rule: in a site
#    that has a guard, a handle, handle_path or route block that serves
#    without a guard must carry "# scaffold-lint: open-path -- <paths>:
#    <reason>", which route-access.tsv then lists as a public row. Cases:
#    an undeclared open handle fails; the marker inside the handle, above it
#    and above its named matcher passes and lands in the table; a nested
#    route under a marked handle passes; a guard in a nested route covers the
#    enclosing handle; a guard in a sibling handle covers nothing; a
#    reverse_proxy or file_server at the site's top level beside a
#    handle-scoped guard fails unless marked, and a top-level route guard
#    covers it; a site with no guard is not checked; handle_errors is not a
#    door; a malformed marker and a marker outside a site fail. A
#    forward_auth to another sign-in service (Authelia, say) counts as a
#    guard here, as a role guard does.
#    An import counts as serving unless it is a role guard, a strip snippet,
#    error_pages or a static site header snippet, so a snippet that wraps a
#    proxy cannot open a door
#    unseen; and a hand-written import auth_gate_role must follow import
#    strip_client_identity in the same route block.
#
# 3. Members networks: an app with a scaffold-members marker gets its own
#    internal network to the gateway, and member-readers.tsv lists the groups
#    each app may read. The file is written with its header alone when no app
#    has a marker; several markers in one app are unioned, split on commas
#    and spaces, and the why-text after " -- " is ignored; rows are unique and
#    sorted; a base role in any case, a group name outside the gateway's
#    grammar (upper case and dots included) and a marker with no groups are
#    refused.
#
# 4. App roles. A site guarded with import role is rendered into
#    app-roles.tsv (render-app-roles.sh); the example from docs/07 is checked
#    against a golden file, and every refusal has a case. The gate written
#    out in a route (import auth_gate_role) counts as import role does, and
#    a cookie-optional verify on an open path is checked but is not a guard.
#    So do import role_gate and import role_redir. The older guards
#    (protected*, auth_gate and its variants, the other *_gate and *_redir
#    forms) are refused wherever they are imported, with the snippet named.
#
# 5. A second gateway. apps/auth-<name> names its domains with a
#    scaffold-gateway-domains marker; each site asks the gateway of its
#    domain through the vars line the renderer adds, and each gateway gets
#    the manifest, member readers, access table and members networks of its
#    own apps alone. Every refusal has a case, and on a server with one
#    gateway each site asks auth:8080, once.
#
# 6. Signed identity. An app whose snippet carries a scaffold-signed-identity
#    marker is given its gateway's signing-keys.pub, read-only, by a mount
#    in networks.yml that fails a compose up when the file is missing. Every
#    refusal has a case, and a real compose up proves the failure.
#
# 7. A gateway that is off (commented out of the include list) serves no site
#    of its own: its site is left out of apps.caddy and route-access.tsv, and
#    its snippet definitions are kept for the other apps' guards.
#
# 8. Cross-Origin-Opener-Policy. Every site but a gateway's own has the lines
#    that settle it, once. The pinned Caddy then answers for a guarded, a
#    public and a static site, a redirect and an error. A site that sets the
#    header itself, in its own block or through a snippet, is refused.
#
# Go is needed for part 1 and Docker for parts 6 and 8 (both are on every
# GitHub-hosted runner); the test fails plainly if either is missing rather
# than pretending to pass.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
docker_dir="$(dirname "$here")"
renderer="$docker_dir/render-caddy-routes.sh"
run_caddy="$docker_dir/run-caddy.sh"

work="$(mktemp -d)"
box=""
cleanup() { [[ -z "$box" ]] || docker rm -f "$box" >/dev/null 2>&1 || true; rm -rf "$work"; }
trap cleanup EXIT

failures=0
fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }
pass() { echo "ok: $*"; }

# Render one minimal public site so the per-site log block can be read back
# from the bundle exactly as a deployment would receive it.
mkdir -p "$work/fixture/apps/demo"
cat > "$work/fixture/apps/demo/demo.caddy" <<'EOF'
# scaffold-lint: public -- a test fixture
demo.{$DOMAIN} {
	reverse_proxy demo:8080 {
		import strip_public
	}
}
EOF
bash "$renderer" "$work/fixture" "$work/fixture-out" >/dev/null

# --- 0. the access log's roll settings ----------------------------------------
# Rolled files stay uncompressed: Caddy gzips a rolled file in the request
# path, which stalled requests under load (docs/08, "Caddy access log").
if grep -q '^[[:space:]]*roll_compression none$' "$work/fixture-out/apps.caddy" \
  && grep -q '^[[:space:]]*roll_size 50MiB$' "$work/fixture-out/apps.caddy" \
  && grep -q '^[[:space:]]*roll_keep 20$' "$work/fixture-out/apps.caddy"; then
  pass "the access log rolls at 50 MiB, keeps 20 files and does not compress them"
else
  fail "the access log's roll settings are not roll_size 50MiB, roll_keep 20, roll_compression none"
fi

# --- 1. the token filter -----------------------------------------------------
# Field lines look like:  <field> regexp <pattern> <replacement>
# The pattern has no spaces, so the last two words are pattern and replacement.
extract_filter() {
  grep -E '^[[:space:]]*(request>uri|request>headers>Referer|request>headers>Hx-Current-Url|resp_headers>(Location|Refresh)) regexp ' "$1" \
    | sed -E 's/^[[:space:]]+//' | sort
}
extract_filter "$work/fixture-out/apps.caddy" > "$work/filter.renderer"
extract_filter "$run_caddy" > "$work/filter.run-caddy"

if [[ "$(wc -l < "$work/filter.renderer")" -ne 5 ]]; then
  fail "renderer: expected five filtered fields, found $(wc -l < "$work/filter.renderer")"
fi
if cmp -s "$work/filter.renderer" "$work/filter.run-caddy"; then
  pass "renderer and run-caddy.sh carry the same five log filter fields"
else
  fail "renderer and run-caddy.sh log filters differ:"
  diff "$work/filter.renderer" "$work/filter.run-caddy" >&2 || true
fi

# Every field must use one and the same pattern and replacement.
awk '{ print $(NF-1), $NF }' "$work/filter.renderer" | sort -u > "$work/filter.unique"
if [[ "$(wc -l < "$work/filter.unique")" -ne 1 ]]; then
  fail "the five fields do not share one regex and replacement"
fi
pattern="$(awk '{ print $1 }' "$work/filter.unique")"
replacement="$(awk '{ print $2 }' "$work/filter.unique")"

if ! command -v go >/dev/null 2>&1; then
  fail "go is not installed; the regex cases cannot be run (Caddy's regexp filter is Go RE2)"
else
  cat > "$work/redact.go" <<'EOF'
package main

import (
	"bufio"
	"fmt"
	"os"
	"regexp"
	"strings"
)

// Reads "input<TAB>expected" lines on stdin, applies the filter the way
// Caddy's regexp log filter does (ReplaceAllString with ${n} expansion) and
// prints one line per case. Exit status 1 if any case differs.
func main() {
	re, err := regexp.Compile(os.Args[1])
	if err != nil {
		fmt.Fprintln(os.Stderr, "regex does not compile:", err)
		os.Exit(2)
	}
	bad := 0
	sc := bufio.NewScanner(os.Stdin)
	for sc.Scan() {
		line := sc.Text()
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		parts := strings.SplitN(line, "\t", 2)
		got := re.ReplaceAllString(parts[0], os.Args[2])
		if got == parts[1] {
			fmt.Printf("ok: %s -> %s\n", parts[0], got)
		} else {
			fmt.Printf("FAIL: %s -> %s (expected %s)\n", parts[0], got, parts[1])
			bad++
		}
	}
	if bad > 0 {
		os.Exit(1)
	}
}
EOF
  tok='0123456789abcdef0123456789abcdef01234567'   # 40 hex, the sample-app and roster shape
  cases="$work/cases.tsv"
  {
    # A token as a whole path segment (sample-app editing door).
    printf '/edit/%s\t/edit/REDACTED\n' "$tok"
    # The same token inside the login redirect's percent-encoded rd= value,
    # with a query string following it: the delimiters are %2F and %3F.
    printf '/login?rd=https%%3A%%2F%%2Fdb.example%%2Fedit%%2F%s%%3Fx%%3D1\t/login?rd=https%%3A%%2F%%2Fdb.example%%2Fedit%%2FREDACTED%%3Fx%%3D1\n' "$tok"
    # The redirect to the login page as the Location header records it: the
    # token ends the value.
    printf 'https://auth.example/login?rd=https%%3A%%2F%%2Fdb.example%%2Fedit%%2F%s\thttps://auth.example/login?rd=https%%3A%%2F%%2Fdb.example%%2Fedit%%2FREDACTED\n' "$tok"
    # The post-sign-in redirect's Location, decoded.
    printf 'https://db.example/edit/%s\thttps://db.example/edit/REDACTED\n' "$tok"
    # The same address in a Refresh header, and tokens in its query.
    printf '0;url=https://db.example/edit/%s\t0;url=https://db.example/edit/REDACTED\n' "$tok"
    printf '0;url=https://db.example/calendar/%s.ics?v=2\t0;url=https://db.example/calendar/REDACTED.ics?v=2\n' "$tok"
    printf '0;url=https://db.example/list?a=%s&b=%s\t0;url=https://db.example/list?a=REDACTED&b=REDACTED\n' "$tok" "$tok"
    # A token carrying a file extension (the roster's per-consultant calendar
    # feed), plain and percent-encoded.
    printf '/on-call/calendar/12/%s.ics\t/on-call/calendar/12/REDACTED.ics\n' "$tok"
    printf '/login?rd=https%%3A%%2F%%2Froster.example%%2Fon-call%%2Fcalendar%%2F12%%2F%s.ics%%3Fv%%3D2\t/login?rd=https%%3A%%2F%%2Froster.example%%2Fon-call%%2Fcalendar%%2F12%%2FREDACTED.ics%%3Fv%%3D2\n' "$tok"
    # A token as a query value.
    printf '/feed?token=%s&x=1\t/feed?token=REDACTED&x=1\n' "$tok"
    # Ordinary URLs that must stay readable: a page slug under 16 characters,
    # a fingerprinted asset (a dot precedes the hash), a short ?v= build tag,
    # a six-digit code, the rd= of the login page itself.
    printf '/server/the-login-wall/\t/server/the-login-wall/\n'
    printf '/static/app.9f3a1c2b4d5e6f70a1b2c3d4e5f6a7b8.css\t/static/app.9f3a1c2b4d5e6f70a1b2c3d4e5f6a7b8.css\n'
    printf '/coffee.css?v=9f3a1c2b\t/coffee.css?v=9f3a1c2b\n'
    printf '/verify?code=123456\t/verify?code=123456\n'
    printf '/login?rd=https%%3A%%2F%%2Fcaffeine.example%%2Forders%%2F\t/login?rd=https%%3A%%2F%%2Fcaffeine.example%%2Forders%%2F\n'
    # Known over-redaction, kept as is on purpose: a slug of 16 or more
    # URL-safe characters standing as a whole segment is shaped like a token
    # and is blanked too (the design-docs pages, long drug slugs). The filter
    # is shape-based and is not widened or narrowed for it.
    printf '/server/data-backups-and-logs/\t/server/REDACTED/\n'
  } > "$cases"
  if (cd "$work" && GOFLAGS=-mod=mod go run ./redact.go "$pattern" "$replacement" < "$cases"); then
    pass "token filter regex handles every case"
  else
    fail "token filter regex cases"
  fi
fi

# --- 2. the open-path rule ------------------------------------------------------
# render_case <name> <expect: pass|fail> [<grep pattern required on stderr>]
# with the snippet on stdin. On a pass, the rendered route-access.tsv is left
# at $work/<name>-out/route-access.tsv for the row checks below.
render_case() {
  local name="$1" expect="$2" want="${3:-}" rc=0
  local root="$work/$name"
  mkdir -p "$root/apps/app"
  cat > "$root/apps/app/app.caddy"
  # CONTRACT=N gives the case a catalogue declaring guard contract N.
  if [[ -n "${CONTRACT:-}" ]]; then
    mkdir -p "$root/apps/auth"
    printf '# guard-contract: %s\n' "$CONTRACT" > "$root/apps/auth/auth.caddy"
  fi
  bash "$renderer" "$root" "$root-out" >/dev/null 2> "$root.err" || rc=$?
  if [[ "$expect" == pass ]]; then
    if [[ $rc -eq 0 ]]; then pass "lint: $name renders"; else fail "lint: $name should render; stderr:"; cat "$root.err" >&2; fi
  else
    if [[ $rc -ne 0 ]] && grep -q -- "$want" "$root.err"; then
      pass "lint: $name is refused ($want)"
    else
      fail "lint: $name should be refused with '$want'; rc=$rc stderr:"; cat "$root.err" >&2
    fi
  fi
}
# expect_row <name> <tab-separated row>
expect_row() {
  if grep -qxF -- "$2" "$work/$1-out/route-access.tsv"; then
    pass "table: $1 lists $(printf '%s' "$2" | cut -f2-)"
  else
    fail "table: $1 lacks the row '$2'; table is:"; cat "$work/$1-out/route-access.tsv" >&2
  fi
}
open_err='has a gate, but this block serves without one'

# An open handle beside a gate, with nothing to say it is meant.
render_case undeclared fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	@public path /healthz /static/*
	handle @public {
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF

# The marker inside the handle.
render_case marker-inside pass <<'EOF'
app.{$DOMAIN} {
	@public path /healthz /static/*
	handle @public {
		# scaffold-lint: open-path -- /healthz /static/*: the health check and the assets
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
expect_row marker-inside $'app.{$DOMAIN}\tpublic\t/healthz /static/*: the health check and the assets'
expect_row marker-inside $'app.{$DOMAIN}\troles\tapp user'

# The marker above the handle, with the named matcher between.
render_case marker-above-matcher pass <<'EOF'
app.{$DOMAIN} {
	# scaffold-lint: open-path -- /feeds/*: the feed checks its own bearer token
	@feed path /feeds/*
	handle @feed {
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
expect_row marker-above-matcher $'app.{$DOMAIN}\tpublic\t/feeds/*: the feed checks its own bearer token'

# A marked handle whose proxy sits in a nested route (the strip-then-proxy
# shape), and the marker written directly above the handle line.
render_case nested-route-under-marked-handle pass <<'EOF'
app.{$DOMAIN} {
	@public path / /Q/*
	# scaffold-lint: open-path -- / /Q/*: the public view
	handle @public {
		route {
			import strip_client_identity
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
expect_row nested-route-under-marked-handle $'app.{$DOMAIN}\tpublic\t/ /Q/*: the public view'

# A guard inside a nested route covers the file_server that follows it in the
# enclosing handle (a forward_auth to another sign-in service).
render_case guard-in-nested-route pass <<'EOF'
app.{$DOMAIN} {
	root * /srv/www/app
	handle /staff/* {
		route {
			import strip_client_identity
			forward_auth authelia:9091 {
				uri /api/verify
				copy_headers Remote-User Remote-Email
			}
		}
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF

# A guard inside a sibling handle says nothing about the open one.
render_case guard-in-sibling-handle fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	route {
		handle /admin/* {
			import role "app" "admin" app:8080
		}
		handle {
			reverse_proxy app:8080 {
				import strip_public
			}
		}
	}
}
EOF

# A handle nested beside a guard snippet in a handle: Caddy sorts the nested
# handle ahead of the route (or the reverse_proxy of auth_gate_role) that the
# snippet expands to, so the nested handle answers before the gate runs.
render_case nested-handle-under-guard fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	root * /srv/www/app
	handle /staff/* {
		import role_gate "app" "user"
		handle /staff/sub/* {
			file_server
		}
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF
# Inside a route the written order holds, so handles after the gate are
# covered; so are handles beside a forward_auth, which Caddy sorts ahead of
# handle.
render_case nested-handle-in-gated-route pass <<'EOF'
app.{$DOMAIN} {
	@cover path /cover.jpg
	route {
		import strip_client_identity
		forward_auth authelia:9091 {
			uri /api/verify
		}
		handle @cover {
			file_server
		}
		handle {
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
}
EOF
render_case nested-handle-beside-forward-auth pass <<'EOF'
app.{$DOMAIN} {
	handle /staff/* {
		forward_auth authelia:9091 {
			uri /api/verify
		}
		handle /staff/sub/* {
			file_server
		}
		file_server
	}
}
EOF

# The site block is the outermost frame: a reverse_proxy at the site's top
# level beside a guard that sits only inside a handle answers every path the
# handle does not match, and is refused like an open handle would be.
render_case top-level-proxy-beside-handle-guard fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	reverse_proxy app:8080 {
		import strip_auth_cookie
	}
}
EOF

# The same shape with a marker above the top-level proxy passes and the
# table lists the open paths.
render_case top-level-proxy-marked pass <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		forward_auth authelia:9091 {
			uri /api/verify
		}
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
	# scaffold-lint: open-path -- /*: the public pages; only /admin/* is gated
	reverse_proxy app:8080 {
		import strip_public
	}
}
EOF
expect_row top-level-proxy-marked $'app.{$DOMAIN}\tpublic\t/*: the public pages; only /admin/* is gated'

# A top-level file_server is refused the same way.
render_case top-level-file-server-beside-handle-guard fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	root * /srv/www/app
	handle /staff/* {
		import role_gate "app" "user"
	}
	file_server
}
EOF

# A route block at the top level guards the top level, as it guards an
# enclosing handle: the file_server after it is covered.
render_case top-level-route-guard-covers-top-level pass <<'EOF'
app.{$DOMAIN} {
	root * /srv/www/app
	route {
		import strip_client_identity
		forward_auth authelia:9091 {
			uri /api/verify
			copy_headers Remote-User Remote-Email
		}
	}
	file_server
}
EOF

# A site with no guard is governed by the public marker alone.
render_case no-guard-not-checked pass <<'EOF'
# scaffold-lint: public -- the feed checks its own token
app.{$DOMAIN} {
	@feed path /feed.json
	handle @feed {
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		respond 404
	}
}
EOF

# Error pages are not a door.
render_case handle-errors-exempt pass <<'EOF'
app.{$DOMAIN} {
	handle_errors {
		@missing expression {err.status_code} == 404
		handle @missing {
			root * /srv/www/app
			rewrite * /404.html
			file_server
		}
	}
	import role "app" "user" app:8080
}
EOF

# The marker must name the paths and give a reason.
render_case marker-without-reason fail 'the marker must read' <<'EOF'
app.{$DOMAIN} {
	handle /healthz {
		# scaffold-lint: open-path -- /healthz
		respond 200
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF

# The marker belongs inside a site.
render_case marker-outside-site fail 'belongs inside a site block' <<'EOF'
# scaffold-lint: open-path -- /healthz: the health check
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF

# The older guards are refused wherever they are imported, with the snippet
# named: in a site block, and in a snippet definition.
older_err='is an older guard, which the gateway no longer accepts'
for guard in 'protected app:8080' 'protected_open app:8080' 'protected_admin app:8080' \
  'protected_groups "editors" app:8080' 'protected_domains "example.org" app:8080' \
  'protected_access "example.org" "staff" app:8080' 'protected_domains_gate "example.org"' \
  'protected_access_gate "example.org" "staff"' 'protected_domains_redir "example.org" "https://example.org/"' \
  'auth_gate "groups=staff"' 'auth_gate_labeled "domains=example.org" "Staff"' 'auth_gate_alt "any"' \
  'staff_gate "example.org"' 'staff_redir "example.org" "https://example.org/"'; do
  name="${guard%% *}"
  # shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
  printf 'app.{$DOMAIN} {\n\thandle {\n\t\timport %s\n\t}\n}\n' "$guard" \
    | render_case "older-$name" fail "app.caddy:3: import $name $older_err"
done
render_case older-in-definition fail "app.caddy:2: import auth_gate $older_err" <<'EOF'
(protected) {
	import auth_gate "any"
}
EOF

# route-groups.tsv is no longer written, and a copy left by an older scaffold
# is removed, so that the drift check does not report it.
printf 'stale\n' > "$work/fixture-out/route-groups.tsv"
bash "$renderer" "$work/fixture" "$work/fixture-out" >/dev/null
if [[ -e "$work/fixture-out/route-groups.tsv" ]]; then
  fail "a route-groups.tsv left by an older scaffold was kept"
else
  pass "a route-groups.tsv left by an older scaffold is removed"
fi

# An import inside a guarded site counts as serving, because a snippet can
# wrap a reverse_proxy: a catch-all whose only line is such an import is an
# open door, and so is one at the top level of the site. The role guards, the
# strip snippets and error_pages are known to serve nothing.
render_case snippet-proxy-in-handle fail "$open_err" <<'EOF'
(myproxy) {
	reverse_proxy {args[0]} {
		import strip_auth_cookie
	}
}
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "user" app:8080
	}
	handle {
		import myproxy zz:80
	}
}
EOF
render_case snippet-proxy-top-level fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "user" app:8080
	}
	import myproxy zz:80
}
EOF
render_case snippet-proxy-marked pass <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "user" app:8080
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		import myproxy zz:80
	}
}
EOF
render_case known-imports-serve-nothing pass <<'EOF'
app.{$DOMAIN} {
	import static_site_headers
	import static_page_csp
	import error_pages /srv/www/app
	handle /admin/* {
		import role "app" "user" app:8080
	}
	handle {
		route {
			import strip_client_identity
			import auth_gate_role "app" "user"
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
}
EOF

# A gate written out by hand needs import strip_client_identity before it in
# the same route block: missing, after the gate, or only in an enclosing
# route, it is refused, and so is a gate outside any route block.
gate_err='import auth_gate_role must sit in a route block after import strip_client_identity'
render_case gate-without-strip fail "app.caddy:3: $gate_err" <<'EOF'
app.{$DOMAIN} {
	route {
		import auth_gate_role "app" "user"
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
}
EOF
render_case gate-strip-after fail "app.caddy:3: $gate_err" <<'EOF'
app.{$DOMAIN} {
	route {
		import auth_gate_role "app" "user"
		import strip_client_identity
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
}
EOF
render_case gate-strip-outer-route fail "app.caddy:5: $gate_err" <<'EOF'
app.{$DOMAIN} {
	route {
		import strip_client_identity
		route {
			import auth_gate_role "app" "user"
		}
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
}
EOF
render_case gate-outside-route fail "app.caddy:3: $gate_err" <<'EOF'
app.{$DOMAIN} {
	handle {
		import auth_gate_role "app" "user"
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
}
EOF

# --- 3. members networks ------------------------------------------------------
# An app whose snippet carries "# scaffold-members:" gets an internal
# <app>_members network that only the gateway (auth) and that app join; an app
# without the marker gets none; and the marker without apps/auth enabled fails.
members_fixture() {
  local root="$1" with_auth="$2"
  mkdir -p "$root/apps/auth" "$root/apps/cases" "$root/apps/rota"
  {
    printf 'include:\n'
    [[ "$with_auth" == yes ]] && printf '  - apps/auth/docker-compose.yml\n'
    printf '  - apps/cases/docker-compose.yml\n  - apps/rota/docker-compose.yml\n'
  } > "$root/docker-compose.yml"
  for a in auth cases rota; do
    printf 'services:\n  %s:\n    image: example/%s\n' "$a" "$a" > "$root/apps/$a/docker-compose.yml"
    # shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
    printf '# scaffold-lint: public -- a test fixture\n%s.{$DOMAIN} {\n\treverse_proxy %s:8080 {\n\t\timport strip_public\n\t}\n}\n' "$a" "$a" > "$root/apps/$a/$a.caddy"
  done
  sed -i.bak '1i\
# scaffold-members: cases_coordinators -- reads these groups members from the gateway
' "$root/apps/cases/cases.caddy" && rm -f "$root/apps/cases/cases.caddy.bak"
}
members_fixture "$work/members" yes
if bash "$renderer" "$work/members" "$work/members-out" >/dev/null 2>"$work/members.err"; then
  nets="$work/members-out/networks.yml"
  auth_block="$(awk '/^  auth:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  cases_block="$(awk '/^  cases:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  rota_block="$(awk '/^  rota:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  if grep -A2 '^      cases_members:$' <<<"$auth_block" | grep -q -- '- auth-members' \
     && ! grep -q 'auth-members' <<<"$cases_block" \
     && grep -q -- '- cases_members' <<<"$cases_block" \
     && ! grep -q -- '_members' <<<"$rota_block" \
     && grep -A1 -q '^  cases_members:$' "$nets" && grep -A1 '^  cases_members:$' "$nets" | grep -q 'internal: true' \
     && ! grep -q 'rota_members' "$nets"; then
    pass "members network: cases and auth share an internal cases_members, where auth is auth-members; rota has none"
  else
    fail "members network not as expected:"; cat "$nets" >&2
  fi
  if grep -q -- '- auth_proxy' <<<"$cases_block"; then
    fail "an app was put on auth_proxy"
  else
    pass "no app joins auth_proxy"
  fi
else
  fail "renderer refused the members fixture: $(cat "$work/members.err")"
fi
members_fixture "$work/members-noauth" no
if bash "$renderer" "$work/members-noauth" "$work/members-noauth-out" >/dev/null 2>"$work/members-noauth.err"; then
  fail "a scaffold-members marker without apps/auth enabled was accepted"
elif grep -q 'apps/auth is not enabled' "$work/members-noauth.err"; then
  pass "a scaffold-members marker without apps/auth fails"
else
  fail "unexpected error: $(cat "$work/members-noauth.err")"
fi

# The member-readers manifest. The renderer writes member-readers.tsv, one
# "app<TAB>group" row per group an app may read, which the gateway reads as
# MEMBER_READERS_FILE. The file is written even when no app reads members, so
# the auth service's bind mount never names a missing file.
readers="$work/fixture-out/member-readers.tsv"
if [[ -f "$readers" ]] && ! grep -qv '^#' "$readers" \
   && head -1 "$readers" | grep -q '^# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.$'; then
  pass "member readers: written with its header only when no app has a marker"
else
  fail "member readers: expected a header-only file at $readers"; cat "$readers" >&2 2>/dev/null || true
fi
if diff -u <(printf 'cases\tcases_coordinators\n') <(grep -v '^#' "$work/members-out/member-readers.tsv") >&2; then
  pass "member readers: one marker gives one row, and an app without a marker gives none"
else
  fail "member readers: the members fixture rendered other rows (diff above)"
fi

# members_case <name>: the members fixture, with the marker lines read from
# stdin put at the top of apps/cases/cases.caddy in place of its own.
members_case() {
  local root="$work/$1"
  members_fixture "$root" yes
  grep -v 'scaffold-members:' "$root/apps/cases/cases.caddy" > "$root/cases.rest"
  { cat; cat "$root/cases.rest"; } > "$root/apps/cases/cases.caddy"
  rm -f "$root/cases.rest"
}

# Several marker lines in one app, groups split by commas and spaces, a group
# named twice, and why-text that carries its own quotes, slashes, colons and
# dashes. Rows are unique and sorted by app, then group.
members_case members-multi <<'MARKERS'
# scaffold-members: registrars, consultants  fellows -- board "Teaching / Registrars" as editor: see a/b -- c --d
#scaffold-members:cases_coordinators,registrars --
	# scaffold-members: night-shift_2 -- x--y: "z"
MARKERS
printf '# scaffold-members: alpha -- the rota reads it\n' | cat - "$work/members-multi/apps/rota/rota.caddy" > "$work/members-multi/rota.tmp"
mv "$work/members-multi/rota.tmp" "$work/members-multi/apps/rota/rota.caddy"
printf 'cases\tcases_coordinators\ncases\tconsultants\ncases\tfellows\ncases\tnight-shift_2\ncases\tregistrars\nrota\talpha\n' > "$work/members-multi.golden"
if ! bash "$renderer" "$work/members-multi" "$work/members-multi-out" >/dev/null 2>"$work/members-multi.err"; then
  fail "member readers: the multi-marker fixture was refused: $(cat "$work/members-multi.err")"
elif diff -u "$work/members-multi.golden" <(grep -v '^#' "$work/members-multi-out/member-readers.tsv") >&2; then
  pass "member readers: several markers are unioned, split on commas and spaces, unique and sorted, and the why is ignored"
else
  fail "member readers: the multi-marker fixture rendered other rows (diff above)"
fi
if grep -q -- '- rota_members' "$work/members-multi-out/networks.yml" && grep -q -- '- cases_members' "$work/members-multi-out/networks.yml"; then
  pass "member readers: each app with a marker still gets its members network"
else
  fail "member readers: a members network is missing"; cat "$work/members-multi-out/networks.yml" >&2
fi

# members_refused <name> <expected error>: the marker on stdin is refused,
# the error names the app and the file, and no manifest is written.
members_refused() {
  local name="$1" want="$2"
  members_case "$name"
  if bash "$renderer" "$work/$name" "$work/$name-out" >/dev/null 2>"$work/$name.err"; then
    fail "member readers: $name was accepted"
  elif grep -qF -- "apps/cases/cases.caddy:1: app \"cases\": $want" "$work/$name.err" \
       && [[ ! -e "$work/$name-out/member-readers.tsv" ]]; then
    pass "member readers: $name is refused ($want)"
  else
    fail "member readers: $name should be refused with '$want'; stderr: $(cat "$work/$name.err")"
  fi
}
members_refused members-base-role '"admin" is a base role' <<'MARKERS'
# scaffold-members: registrars, admin -- reads the registrars
MARKERS
members_refused members-base-guest '"guest" is a base role' <<'MARKERS'
# scaffold-members: guest -- reads the guests
MARKERS
members_refused members-base-upper '"User" is a base role' <<'MARKERS'
# scaffold-members: User -- reads everyone, which the gateway refuses in any case
MARKERS
members_refused members-bad-name '"bad/group" is not a group name' <<'MARKERS'
# scaffold-members: registrars bad/group -- reads the registrars
MARKERS
members_refused members-leading-dot '".hidden" is not a group name' <<'MARKERS'
# scaffold-members: .hidden -- reads nobody
MARKERS
members_refused members-upper-case '"Registrars" is not a group name' <<'MARKERS'
# scaffold-members: Registrars -- reads the registrars
MARKERS
members_refused members-dotted '"night-shift.v2" is not a group name' <<'MARKERS'
# scaffold-members: night-shift.v2 -- reads the night shift
MARKERS
members_refused members-no-groups 'a scaffold-members marker names no groups' <<'MARKERS'
# scaffold-members: -- the groups were left out
MARKERS

# --- 4. app roles ---------------------------------------------------------------
# A site guarded with import role is rendered into app-roles.tsv, the manifest
# the gateway reads as APP_ROLES_FILE. The golden case is the example in
# docs/07-auth.md "Protecting an app": its caddyfile block is
# rendered as apps/fellows/fellows.caddy and the result must equal the
# manifest block shown below it, so the documentation cannot drift from the
# renderer. Every refusal then has a case of its own.
doc="$(dirname "$docker_dir")/docs/07-auth.md"
# doc_block <fence language> prints the first such fenced block in the section.
doc_block() {
  awk -v lang="$1" '
    /^## Protecting an app$/ { sec = 1; next }
    sec && /^## / { exit }
    sec && !inb && $0 == "```" lang { inb = 1; next }
    inb && /^```/ { exit }
    inb { print }
  ' "$doc"
}
mkdir -p "$work/roles-example/apps/fellows"
doc_block caddyfile | grep -v '^# apps/fellows/fellows.caddy$' > "$work/roles-example/apps/fellows/fellows.caddy"
doc_block tsv > "$work/roles-example.golden"
if [[ ! -s "$work/roles-example/apps/fellows/fellows.caddy" || ! -s "$work/roles-example.golden" ]]; then
  fail "manifest: the example and its manifest were not found in docs/07-auth.md"
elif ! bash "$renderer" "$work/roles-example" "$work/roles-example-out" >/dev/null 2>"$work/roles-example.err"; then
  fail "manifest: the docs/07 example does not render: $(cat "$work/roles-example.err")"
elif diff -u "$work/roles-example.golden" <(grep -v '^#' "$work/roles-example-out/app-roles.tsv" | sed '/^$/d') >&2; then
  pass "manifest: the docs/07 example renders to the manifest shown there"
else
  fail "manifest: the docs/07 example differs from the manifest shown there (diff above)"
fi
if head -1 "$work/roles-example-out/app-roles.tsv" | grep -q '^# Generated by scaffold/docker/render-app-roles.sh; do not edit.$'; then
  pass "manifest: the file starts with the generated-file header"
else
  fail "manifest: the generated-file header is missing"
fi
expect_row roles-example $'enquiries.{$DOMAIN}\troles\tenquiries admin'
expect_row roles-example $'enquiries.{$DOMAIN}\troles\tenquiries user'
expect_row roles-example $'enquiries.{$DOMAIN}\tpublic\t/ /faq /privacy: read before a person signs in'

# A site with no role guard leaves the manifest with its header only.
if grep -qv '^#' "$work/guard-in-nested-route-out/app-roles.tsv"; then
  fail "manifest: a site guarded by forward_auth produced manifest records"; cat "$work/guard-in-nested-route-out/app-roles.tsv" >&2
else
  pass "manifest: a site guarded by forward_auth adds nothing to it"
fi

# Several addresses, a scheme, a top-level guard, a derived label, a named
# path matcher and an open path.
render_case roles-shapes pass <<'EOF'
https://sample-app.{$DOMAIN}, roster.{$DOMAIN} {
	@feed path /feeds/staff/*
	handle @feed {
		# scaffold-lint: open-path -- /feeds/staff/*: the app checks the bearer token
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	@about path /about /help/*
	handle @about {
		import role "sample-app" "user" app:8080
	}
	import role "sample-app" "user" app:8080
}
EOF
cat > "$work/roles-shapes.golden" <<'EOF'
sample-app	user	User	sample-app.{$DOMAIN},roster.{$DOMAIN}
@label	sample-app	Sample app
@source	sample-app	apps/app/app.caddy
@open	sample-app	/feeds/staff/*	the app checks the bearer token
@path	sample-app	/about /help/*	user
@path	sample-app	*	user
EOF
if diff -u "$work/roles-shapes.golden" <(grep -v '^#' "$work/roles-shapes-out/app-roles.tsv" | sed '/^$/d') >&2; then
  pass "manifest: addresses, a top-level guard, a derived label and an open path"
else
  fail "manifest: the shapes case differs (diff above)"
fi

# The refusals.
render_case roles-undeclared-role fail 'role "admin" is not declared for app "app"' <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-no-user fail 'has role guards but none for the user role' <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	import role "app" "admin" app:8080
}
EOF
render_case roles-mixed-guards fail 'mixes import role with forward_auth' <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		forward_auth authelia:9091 {
			uri /api/verify
		}
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# A catch-all handle opens every path no other handle names, so its marker
# must say so outright, "/*" or "*"; a narrower list, or prose in place of
# the paths, is refused.
render_case roles-open-catch-all fail 'an open-path marker on a catch-all handle would open every path of app "app" that no other handle names, but it lists "/ /faq"' <<'EOF'
app.{$DOMAIN} {
	handle /account/* {
		import role "app" "user" app:8080
	}
	handle {
		# scaffold-lint: open-path -- / /faq: the landing page and the faq
		reverse_proxy app:8080 {
			import strip_public
		}
	}
}
EOF
render_case roles-open-catch-all-prose fail 'but it lists "everything else"' <<'EOF'
app.{$DOMAIN} {
	handle /account/* {
		import role "app" "user" app:8080
	}
	handle * {
		# scaffold-lint: open-path -- everything else: the public pages
		reverse_proxy app:8080 {
			import strip_public
		}
	}
}
EOF
# A public site with protected sections, in the shape of a department's home page: the
# catch-all handle is open with the marker "/*", and the manifest says "*"
# is open while the guarded handle decides its own paths.
render_case roles-open-site pass <<'EOF'
# scaffold-app: home
# scaffold-app-label: "RDH Anaesthesia"
{$DOMAIN}, www.{$DOMAIN} {
	@gated path /useful-numbers /useful-numbers/* /guidelines /guidelines/* /cardiac /cardiac/*
	handle @gated {
		import role_gate "home" "user"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the homepage and service directory are public; the paths above are gated
		file_server
	}
}
EOF
cat > "$work/roles-open-site.golden" <<'EOF'
home	user	User	{$DOMAIN},www.{$DOMAIN}
@label	home	RDH Anaesthesia
@source	home	apps/app/app.caddy
@path	home	/useful-numbers /useful-numbers/* /guidelines /guidelines/* /cardiac /cardiac/*	user
@open	home	*	the homepage and service directory are public; the paths above are gated
EOF
if diff -u "$work/roles-open-site.golden" <(grep -v '^#' "$work/roles-open-site-out/app-roles.tsv" | sed '/^$/d') >&2; then
  pass "manifest: a public site with protected sections opens \"*\" and guards its sections"
else
  fail "manifest: the public site with protected sections differs (diff above)"
fi
expect_row roles-open-site $'{$DOMAIN},www.{$DOMAIN}\troles\thome user'
expect_row roles-open-site $'{$DOMAIN},www.{$DOMAIN}\tpublic\t/*: the homepage and service directory are public; the paths above are gated'
# A card page that the open catch-all decides is refused; one under a
# guarded section is accepted.
render_case roles-open-site-card fail 'card page /contacts is not under a path guarded by import role "home" "user" or by a card role; a break-glass card holds only the user role or a card role (an open path decides it)' <<'EOF'
# scaffold-card-pages: /contacts "Contacts" /guidelines/airway "Airway"
{$DOMAIN} {
	@gated path /guidelines /guidelines/*
	handle @gated {
		import role_gate "home" "user"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the homepage is public
		file_server
	}
}
EOF
if grep -q 'card page /guidelines/airway' "$work/roles-open-site-card.err"; then
  fail "manifest: a card page under the guarded section was refused"; cat "$work/roles-open-site-card.err" >&2
else
  pass "manifest: a card page under the guarded section of an open site is accepted"
fi
# An open catch-all beside a guarded handle that also matches every path
# ("/*"): Caddy tries the handle with a path matcher first, so every path is
# guarded, and the gateway agrees, since the prefix "/*" decides before "*".
# The marker may also name the whole site as "*".
render_case roles-open-site-guarded-everything pass <<'EOF'
# scaffold-card-pages: /anything "Anything"
app.{$DOMAIN} {
	handle /* {
		import role "app" "user" app:8080
	}
	handle {
		# scaffold-lint: open-path -- *: never reached
		reverse_proxy app:8080 {
			import strip_public
		}
	}
}
EOF
cat > "$work/roles-open-site-guarded-everything.golden" <<'EOF'
app	user	User	app.{$DOMAIN}
@label	app	App
@source	app	apps/app/app.caddy
@path	app	/*	user
@open	app	*	never reached
@card-page	app	/anything	Anything
EOF
if diff -u "$work/roles-open-site-guarded-everything.golden" <(grep -v '^#' "$work/roles-open-site-guarded-everything-out/app-roles.tsv" | sed '/^$/d') >&2; then
  pass "manifest: a guarded /* beside an open catch-all decides every path with the role"
else
  fail "manifest: the guarded /* beside an open catch-all differs (diff above)"
fi
# An open catch-all cannot sit beside a role guard at the top level, which
# also decides "*".
render_case roles-open-site-top-guard fail 'path \* is already decided' <<'EOF'
app.{$DOMAIN} {
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	import role "app" "user" app:8080
}
EOF
# With the catch-all open, a guarded exact path leaves the paths below it,
# /guidelines/ included, to the catch-all: the file server would list or
# serve them. The paths below must be guarded by the same role.
render_case roles-open-site-exact fail 'guarded path /guidelines is exact, but the open catch-all of site app.{.DOMAIN} would answer /guidelines/ and every path below it; add /guidelines/\* to the same guarded matcher' <<'EOF'
app.{$DOMAIN} {
	handle /guidelines {
		import role_gate "app" "user"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF
render_case roles-open-site-exact-slash fail 'guarded path /guidelines/ is exact, but the open catch-all of site app.{.DOMAIN} would answer every path below it; add /guidelines/\* to the same guarded matcher' <<'EOF'
app.{$DOMAIN} {
	handle /guidelines/ {
		import role_gate "app" "user"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF
# The paths below guarded by another role do not count.
render_case roles-open-site-exact-other-role fail 'guarded path /reports is exact' <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	handle /reports {
		import role_gate "app" "user"
		file_server
	}
	handle /reports/* {
		import role_gate "app" "admin"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF
# P/* or P* beside P, guarded by the same role, renders.
render_case roles-open-site-exact-covered pass <<'EOF'
app.{$DOMAIN} {
	@gated path /guidelines /guidelines/* /cardiac /cardiac*
	handle @gated {
		import role_gate "app" "user"
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF
render_case roles-open-top-level fail 'an open-path marker at the top level' <<'EOF'
app.{$DOMAIN} {
	handle /account/* {
		import role "app" "user" app:8080
	}
	# scaffold-lint: open-path -- /*: everything else is public
	reverse_proxy app:8080 {
		import strip_public
	}
}
EOF
render_case roles-card-on-open-path fail 'card page / is not under a path guarded by import role "app" "user"' <<'EOF'
# scaffold-card-pages: / "Home"
app.{$DOMAIN} {
	@public path /
	handle @public {
		# scaffold-lint: open-path -- /: the landing page
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-card-on-admin-path fail 'the admin role decides it' <<'EOF'
# scaffold-roles: admin "Administrator"
# scaffold-card-pages: /admin/users "Users"
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# Card roles: a role only break-glass cards hold, guarding only card pages.
render_case roles-card-role pass <<'EOF'
# scaffold-roles: emergency "Emergency card"
# scaffold-card-roles: emergency
# scaffold-card-pages: /handover "Handover"
app.{$DOMAIN} {
	handle /handover {
		import role "app" "emergency" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
cat > "$work/roles-card-role.golden" <<'EOF'
app	emergency	Emergency card	app.{$DOMAIN}
app	user	User	app.{$DOMAIN}
@label	app	App
@source	app	apps/app/app.caddy
@path	app	/handover	emergency
@path	app	*	user
@card-page	app	/handover	Handover
@card-role	app	emergency
EOF
if diff -u <(sort "$work/roles-card-role.golden") <(grep -v '^#' "$work/roles-card-role-out/app-roles.tsv" | sed '/^$/d' | sort) >&2; then
  pass "manifest: a card role and its card page are written"
else
  fail "manifest: the card-role manifest differs (diff above)"
fi
# Teams were removed: the retired marker, above the site or inside it, and
# its older name are refused rather than dropped without a word.
CONTRACT=3 render_case roles-team-refused fail 'teams have been removed from Backbar' <<'XEOF'
# scaffold-team -- signs the team in the identity note
app.{$DOMAIN} {
	handle {
		import role "app" "user" app:8080
	}
}
XEOF
CONTRACT=3 render_case roles-team-in-site-refused fail 'teams have been removed from Backbar' <<'XEOF'
app.{$DOMAIN} {
	# scaffold-team -- signs the team in the identity note
	handle {
		import role "app" "user" app:8080
	}
}
XEOF
CONTRACT=3 render_case roles-team-malformed-refused fail 'teams have been removed from Backbar' <<'XEOF'
# scaffold-team: yes
app.{$DOMAIN} {
	handle {
		import role "app" "user" app:8080
	}
}
XEOF
CONTRACT=3 render_case roles-tenant-refused fail 'teams have been removed from Backbar' <<'XEOF'  # retired-term-ok
# scaffold-tenant -- signs the team in the identity note (retired-term-ok)
app.{$DOMAIN} {
	handle {
		import role "app" "user" app:8080
	}
}
XEOF
render_case roles-no-team pass <<'XEOF'
app.{$DOMAIN} {
	handle {
		import role "app" "user" app:8080
	}
}
XEOF
if grep -q '^@team' "$work/roles-no-team-out/app-roles.tsv"; then
  fail "manifest: an app has a @team line"
else
  pass "manifest: no app has a @team line"
fi
render_case roles-card-role-undeclared fail 'card role "emergency" is not declared' <<'EOF'
# scaffold-card-roles: emergency
app.{$DOMAIN} {
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-card-role-user fail 'the user role cannot be a card role' <<'EOF'
# scaffold-card-roles: user
app.{$DOMAIN} {
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# A card role may guard a whole section: the pages a card should read.
render_case roles-card-role-section pass <<'EOF'
# scaffold-roles: emergency "Emergency card"
# scaffold-card-roles: emergency
# scaffold-card-pages: /c/airway "Airway"
app.{$DOMAIN} {
	handle /c/* {
		import role "app" "emergency" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# A card role cannot sit inside an ordinary role's section: the overlap rule
# keeps card areas and ordinary areas apart. (A role that was ordinary turning
# into a card role is refused from history, by check-card-roles.sh.)
render_case roles-card-role-inside-admin fail 'overlaps' <<'EOF'
# scaffold-roles: admin "Administrator" emergency "Emergency card"
# scaffold-card-roles: emergency
# scaffold-card-pages: /admin/help "Help"
app.{$DOMAIN} {
	handle /admin/help {
		import role "app" "emergency" app:8080
	}
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# A path with a ".." segment never matches as written, so it is refused.
render_case roles-non-normal-path fail 'cannot be written in the app-roles manifest' <<'EOF'
app.{$DOMAIN} {
	handle /e/../admin {
		import role "app" "user" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-card-page-under-other-role fail 'the admin role decides it' <<'EOF'
# scaffold-roles: admin "Administrator" emergency "Emergency card"
# scaffold-card-roles: emergency
# scaffold-card-pages: /admin/users "Users"
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-network-matcher fail 'a handle needs a path matcher' <<'EOF'
app.{$DOMAIN} {
	@office remote_ip 10.0.0.0/8
	handle @office {
		# scaffold-lint: open-path -- /*: open on the office network
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# An open path_regexp opens whatever it matches, whatever its marker lists:
# here /reports/2026 as well as /faq.
render_case roles-open-regexp fail 'a handle cannot use a path_regexp matcher' <<'EOF'
app.{$DOMAIN} {
	@pub path_regexp ^/(faq|reports.*)$
	handle @pub {
		# scaffold-lint: open-path -- /faq: the faq
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-suffix-pattern fail 'cannot be written in the app-roles manifest' <<'EOF'
app.{$DOMAIN} {
	@css path *.css
	handle @css {
		# scaffold-lint: open-path -- *.css: the styles
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-path-twice fail 'path /admin/\* is already decided' <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	@more path /admin/*
	handle @more {
		import role "app" "user" app:8080
	}
}
EOF
# Caddy runs every handle before a top-level route, whatever the route's
# path, so a route /admin* beside a catch-all handle would be decided by the
# catch-all's role. A route inside a handle is fine (roles-gate-in-route).
render_case roles-top-level-route fail 'a route block at the top level runs after every handle' <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	route /admin* {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# Caddy sorts handles by path length only when both have a single path, so
# /users/* is tried before @adm and decides /users/admin with the user role,
# while the manifest would say admin. Overlapping handles must agree.
render_case roles-overlap-roles fail 'path /users/admin overlaps /users/\* at line 4, and the two handles decide differently (the admin role here, the user role there)' <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	handle /users/* {
		import role "app" "user" app:8080
	}
	@adm path /a /users/admin
	handle @adm {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# An open prefix over a guarded exact path, in a different case.
render_case roles-overlap-open fail 'path /Docs/Secret overlaps /docs/\* at line 2, and the two handles decide differently (the user role here, open there)' <<'EOF'
app.{$DOMAIN} {
	handle /docs/* {
		# scaffold-lint: open-path -- /docs/*: the manual
		reverse_proxy app:8080 {
			import strip_public
		}
	}
	@sec path /b /Docs/Secret
	handle @sec {
		import role "app" "user" app:8080
	}
	handle {
		import role "app" "admin" app:8080
	}
}
EOF
# Overlapping handles that decide the same way, beside a catch-all with
# another role, render.
render_case roles-overlap-same-role pass <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	handle /admin/* {
		import role "app" "admin" app:8080
	}
	@more path /reports /admin/export
	handle @more {
		import role "app" "admin" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
# A role guard expands to a route, and Caddy sorts a nested handle,
# handle_path or invoke ahead of it, so each would answer before the gate.
# The marker satisfies the route lint; the roles renderer still refuses.
render_case roles-nested-handle fail 'app.caddy:5: this block sits inside a handle guarded by import role (line 4), but Caddy runs a nested handle, handle_path or invoke before the gate' <<'EOF'
app.{$DOMAIN} {
	@gated path /guidelines /guidelines/*
	handle @gated {
		import role_gate "app" "user"
		handle /guidelines/sub/* {
			# scaffold-lint: open-path -- /guidelines/sub/*: meant to be gated
			file_server
		}
		file_server
	}
	handle {
		# scaffold-lint: open-path -- /*: the public pages
		file_server
	}
}
EOF
render_case roles-nested-handle-path fail 'Caddy runs a nested handle, handle_path or invoke before the gate' <<'EOF'
app.{$DOMAIN} {
	handle /docs/* {
		import role "app" "user" app:8080
		handle_path /docs/old/* {
			# scaffold-lint: open-path -- /docs/old/*: meant to be gated
			reverse_proxy app:8080 {
				import strip_public
			}
		}
	}
}
EOF
render_case roles-nested-invoke fail 'Caddy runs a nested handle, handle_path or invoke before the gate' <<'EOF'
app.{$DOMAIN} {
	handle {
		import role_gate "app" "user"
		invoke public_pages
		file_server
	}
}
EOF
render_case roles-two-apps-in-site fail 'guards with two apps' <<'EOF'
app.{$DOMAIN} {
	handle /other/* {
		import role "other" "user" app:8080
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-two-sites-one-snippet fail 'app "app" is already declared by the site at' <<'EOF'
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
www.app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
render_case roles-marker-without-guard fail 'carries an app-roles marker but has no import role guard' <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	forward_auth authelia:9091 {
		uri /api/verify
	}
	reverse_proxy app:8080 {
		import strip_auth_cookie
	}
}
EOF
render_case roles-malformed-guard fail 'the guard must read import role' <<'EOF'
app.{$DOMAIN} {
	import role app user app:8080
}
EOF
render_case roles-malformed-roles-marker fail 'the marker must read: # scaffold-roles:' <<'EOF'
# scaffold-roles: admin
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
render_case roles-user-declared fail 'the user role is always declared' <<'EOF'
# scaffold-roles: user "Member"
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
render_case roles-marker-outside-site fail 'an app-roles marker belongs just above a site address' <<'EOF'
# scaffold-roles: admin "Administrator"
(app_snippet) {
	respond 404
}
EOF
# The lint that already refuses an undeclared site still does with role
# guards about: a site with neither a guard nor a marker fails, and a role
# guard counts as the site's guard for the open-path rule.
render_case roles-site-undeclared fail 'declares no access' <<'EOF'
app.{$DOMAIN} {
	reverse_proxy app:8080 {
		import strip_public
	}
}
EOF
render_case roles-open-handle-unmarked fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	handle /healthz {
		respond 200
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF

# The gate written out in a route, for an app that adds a header toward its
# upstream: import auth_gate_role counts as the role guard. The open handle
# asks the gateway only when a session cookie is present (a cookie-optional
# verify): it is an open path, not a guard.
render_case roles-gate-in-route pass <<'EOF'
# scaffold-roles: admin "Administrator"
app.{$DOMAIN} {
	@pages path /about /contact
	handle @pages {
		# scaffold-lint: open-path -- /about /contact: public pages that greet a signed-in visitor
		route {
			import strip_client_identity
			@hassession header Cookie *vps_auth_session=*
			reverse_proxy @hassession auth:8080 {
				method GET
				rewrite /verify
				header_up X-Auth-App "app"
				header_up X-Auth-Role "user"
				@signedin status 2xx
				handle_response @signedin {
					request_header Remote-Roles {http.reverse_proxy.header.Remote-Roles}
				}
				@anon status 3xx 4xx 5xx
				handle_response @anon {
				}
			}
			reverse_proxy app:8080 {
				import strip_auth_cookie
				header_up X-Proxy-Secret {$APP_PROXY_SECRET}
			}
		}
	}
	handle /admin* {
		route {
			import strip_client_identity
			import auth_gate_role "app" "admin"
			reverse_proxy app:8080 {
				import strip_auth_cookie
				header_up X-Proxy-Secret {$APP_PROXY_SECRET}
			}
		}
	}
	handle {
		route {
			import strip_client_identity
			import auth_gate_role "app" "user"
			reverse_proxy app:8080 {
				import strip_auth_cookie
				header_up X-Proxy-Secret {$APP_PROXY_SECRET}
			}
		}
	}
}
EOF
cat > "$work/roles-gate-in-route.golden" <<'EOF'
app	user	User	app.{$DOMAIN}
app	admin	Administrator	app.{$DOMAIN}
@label	app	App
@source	app	apps/app/app.caddy
@open	app	/about /contact	public pages that greet a signed-in visitor
@path	app	/admin*	admin
@path	app	*	user
EOF
if diff -u "$work/roles-gate-in-route.golden" <(grep -v '^#' "$work/roles-gate-in-route-out/app-roles.tsv" | sed '/^$/d') >&2; then
  pass "manifest: import auth_gate_role in a route, beside a cookie-optional verify"
else
  fail "manifest: the gate-in-route case differs (diff above)"
fi
expect_row roles-gate-in-route $'app.{$DOMAIN}\troles\tapp admin'
expect_row roles-gate-in-route $'app.{$DOMAIN}\troles\tapp user'
expect_row roles-gate-in-route $'app.{$DOMAIN}\tpublic\t/about /contact: public pages that greet a signed-in visitor'
if grep -v '^#' "$work/roles-gate-in-route-out/route-access.tsv" | cut -f2 | grep -qvxE 'roles|public'; then
  fail "table: a row other than roles or public was written"; cat "$work/roles-gate-in-route-out/route-access.tsv" >&2
else
  pass "table: only roles and public rows are written"
fi

# The gate counts as import role does in every refusal.
render_case roles-gate-undeclared-role fail 'role "admin" is not declared for app "app"' <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		route {
			import strip_client_identity
			import auth_gate_role "app" "admin"
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-gate-mixed fail 'mixes import role with forward_auth' <<'EOF'
app.{$DOMAIN} {
	handle /admin/* {
		forward_auth authelia:9091 {
			uri /api/verify
		}
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
	handle {
		route {
			import strip_client_identity
			import auth_gate_role "app" "user"
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
}
EOF
render_case roles-gate-malformed fail 'the gate must read import auth_gate_role' <<'EOF'
app.{$DOMAIN} {
	route {
		import strip_client_identity
		import auth_gate_role "app" "user" app:8080
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
}
EOF
render_case roles-gate-two-apps fail 'guards with two apps' <<'EOF'
app.{$DOMAIN} {
	handle /other/* {
		route {
			import strip_client_identity
			import auth_gate_role "other" "user"
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF
render_case roles-gate-open-unmarked fail "$open_err" <<'EOF'
app.{$DOMAIN} {
	handle /about {
		route {
			reverse_proxy auth:8080 {
				header_up X-Auth-App "app"
			}
			reverse_proxy app:8080 {
				import strip_auth_cookie
			}
		}
	}
	handle {
		import role "app" "user" app:8080
	}
}
EOF

# A cookie-optional verify asks about the site's own app and a declared role,
# and only in a site guarded by roles.
verify_site() {
  # shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
  printf '%s.{$DOMAIN} {\n\thandle /about {\n\t\t# scaffold-lint: open-path -- /about: a public page\n\t\troute {\n\t\t\treverse_proxy auth:8080 {\n\t\t\t\theader_up X-Auth-App "%s"\n\t\t\t\theader_up X-Auth-Role "%s"\n\t\t\t}\n\t\t\treverse_proxy app:8080 {\n\t\t\t\timport strip_auth_cookie\n\t\t\t}\n\t\t}\n\t}\n%s}\n' "$1" "$2" "$3" "$4"
}
guard_user=$'\thandle {\n\t\timport role "app" "user" app:8080\n\t}\n'
guard_fwd=$'\thandle {\n\t\tforward_auth authelia:9091 {\n\t\t\turi /api/verify\n\t\t}\n\t\treverse_proxy app:8080 {\n\t\t\timport strip_auth_cookie\n\t\t}\n\t}\n'
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
verify_site app other user "$guard_user" | render_case roles-verify-other-app fail 'X-Auth-App names app "other", but site app.{$DOMAIN} is app "app"'
verify_site app app editor "$guard_user" | render_case roles-verify-undeclared-role fail 'X-Auth-Role names role "editor", which app "app" does not declare'
verify_site app app user "$guard_fwd" | render_case roles-verify-without-guard fail 'sends X-Auth-App to the gateway but has no import role guard'

# Two snippets that use the same app name.
mkdir -p "$work/roles-two-snippets/apps/one" "$work/roles-two-snippets/apps/two"
for a in one two; do
  # shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
  printf '%s.{$DOMAIN} {\n\timport role "shared" "user" %s:8080\n}\n' "$a" "$a" > "$work/roles-two-snippets/apps/$a/$a.caddy"
done
if bash "$renderer" "$work/roles-two-snippets" "$work/roles-two-snippets-out" >/dev/null 2>"$work/roles-two-snippets.err"; then
  fail "two snippets with one app name were accepted"
elif grep -q 'apps/two/two.caddy:1: app "shared" is already declared by the site at .*apps/one/one.caddy:1' "$work/roles-two-snippets.err"; then
  pass "two snippets with one app name are refused"
else
  fail "unexpected error for two snippets: $(cat "$work/roles-two-snippets.err")"
fi

# --- role_gate and role_redir --------------------------------------------------
# import role_gate gates a site that serves files itself, and import
# role_redir gates and then redirects. Both count as role guards in the
# manifest, in the lint and in route-access.tsv.
# manifest_is <name> <description>: the records in the case's manifest equal
# the golden file on stdin.
manifest_is() {
  cat > "$work/$1.golden"
  if diff -u "$work/$1.golden" <(grep -v '^#' "$work/$1-out/app-roles.tsv" | sed '/^$/d') >&2; then
    pass "manifest: $2"
  else
    fail "manifest: $1 differs (diff above)"
  fi
}
render_case roles-gate-redir pass <<'EOF'
# scaffold-roles: admin "Administrator"
docs.{$DOMAIN} {
	handle /old/* {
		import role_redir "docs" "user" "https://docs.{$DOMAIN}/new/"
	}
	handle /admin/* {
		import role_gate "docs" "admin"
		root * /srv/admin
		file_server
	}
	handle {
		import role_gate "docs" "user"
		root * /srv/docs
		file_server
	}
}
EOF
manifest_is roles-gate-redir "import role_gate and import role_redir in one site" <<'EOF'
docs	user	User	docs.{$DOMAIN}
docs	admin	Administrator	docs.{$DOMAIN}
@label	docs	Docs
@source	docs	apps/app/app.caddy
@path	docs	/old/*	user
@path	docs	/admin/*	admin
@path	docs	*	user
EOF
expect_row roles-gate-redir $'docs.{$DOMAIN}\troles\tdocs user'
expect_row roles-gate-redir $'docs.{$DOMAIN}\troles\tdocs admin'
# A top-level gate before the site's own handler decides "*".
render_case roles-gate-top pass <<'EOF'
docs.{$DOMAIN} {
	import role_gate "docs" "user"
	root * /srv/docs
	file_server
}
EOF
manifest_is roles-gate-top "a top-level import role_gate decides every path" <<'EOF'
docs	user	User	docs.{$DOMAIN}
@label	docs	Docs
@source	docs	apps/app/app.caddy
@path	docs	*	user
EOF
# import role_gate_person is role_gate for pages a signed-in person alone may
# open: it counts as a role guard in the manifest and the lint, and its
# route-access row carries "person", so the table can say that a network or a
# card does not open it.
render_case roles-gate-person pass <<'EOF'
handbook.{$DOMAIN} {
	handle /rosters/* {
		import role_gate_person "handbook" "user"
		root * /srv/handbook
		file_server
	}
	handle {
		import role_gate "handbook" "user"
		root * /srv/handbook
		file_server
	}
}
EOF
manifest_is roles-gate-person "import role_gate_person beside import role_gate" <<'EOF'
handbook	user	User	handbook.{$DOMAIN}
@label	handbook	Handbook
@source	handbook	apps/app/app.caddy
@path	handbook	/rosters/*	user
@path	handbook	*	user
EOF
expect_row roles-gate-person $'handbook.{$DOMAIN}\troles\thandbook user person'
expect_row roles-gate-person $'handbook.{$DOMAIN}\troles\thandbook user'
# Guarded only by role_gate_person, the site is not reported as ungated.
render_case roles-gate-person-top pass <<'EOF'
handbook.{$DOMAIN} {
	import role_gate_person "handbook" "user"
	root * /srv/handbook
	file_server
}
EOF
expect_row roles-gate-person-top $'handbook.{$DOMAIN}\troles\thandbook user person'
# A look-alike name guards nothing, so the site declares no access; a look-alike
# ending in _gate is refused like the older guards.
render_case roles-gate-person-lookalike-gate fail 'import person_gate is an older guard' <<'EOF'
handbook.{$DOMAIN} {
	import person_gate "handbook" "user"
	file_server
}
EOF
render_case roles-gate-person-lookalike fail 'declares no access' <<'EOF'
handbook.{$DOMAIN} {
	import role_gate_people "handbook" "user"
	file_server
}
EOF
render_case roles-gate-person-malformed fail 'the gate must read import role_gate_person' <<'EOF'
handbook.{$DOMAIN} {
	import role_gate_person "handbook"
	file_server
}
EOF
render_case roles-gate-undeclared fail '3: role "admin" is not declared for app "docs"' <<'EOF'
docs.{$DOMAIN} {
	handle /admin/* {
		import role_gate "docs" "admin"
		file_server
	}
	handle {
		import role_gate "docs" "user"
		file_server
	}
}
EOF
render_case roles-redir-undeclared fail '2: role "editor" is not declared for app "docs"' <<'EOF'
docs.{$DOMAIN} {
	import role_redir "docs" "editor" "https://example.org/"
}
EOF
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
render_case roles-role-gate-mixed fail 'site docs.{$DOMAIN} mixes import role with forward_auth' <<'EOF'
docs.{$DOMAIN} {
	handle /admin/* {
		forward_auth authelia:9091 {
			uri /api/verify
		}
		reverse_proxy app:8080 {
			import strip_auth_cookie
		}
	}
	handle {
		import role_gate "docs" "user"
		file_server
	}
}
EOF
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
render_case roles-role-redir-mixed fail 'site docs.{$DOMAIN} mixes import role with forward_auth' <<'EOF'
docs.{$DOMAIN} {
	handle /old/* {
		import role_redir "docs" "user" "https://example.org/"
	}
	handle {
		forward_auth authelia:9091 {
			uri /api/verify
		}
		file_server
	}
}
EOF
render_case roles-role-gate-malformed fail '2: the gate must read import role_gate "<app>" "<role>"' <<'EOF'
docs.{$DOMAIN} {
	import role_gate "docs" "user" app:8080
	file_server
}
EOF
render_case roles-role-redir-malformed fail '2: the guard must read import role_redir "<app>" "<role>" "<target>"' <<'EOF'
docs.{$DOMAIN} {
	import role_redir "docs" "user" https://example.org/
}
EOF
render_case roles-role-gate-two-apps fail 'guards with two apps' <<'EOF'
docs.{$DOMAIN} {
	handle /old/* {
		import role_redir "other" "user" "https://example.org/"
	}
	handle {
		import role_gate "docs" "user"
		file_server
	}
}
EOF
# A handle that serves beside a role gate in a sibling handle is still an
# open handle and needs the marker; the gate in its own handle covers it.
render_case roles-role-gate-open-unmarked fail "$open_err" <<'EOF'
docs.{$DOMAIN} {
	handle /healthz {
		respond 200
	}
	handle {
		import role_gate "docs" "user"
		file_server
	}
}
EOF

# --- the app marker ----------------------------------------------------------------
# On a site guarded by roles the marker names the guards' app; elsewhere it
# is refused.
render_case app-marker-guarded pass <<'EOF'
# scaffold-app: app
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
manifest_is app-marker-guarded "an app marker that names the guards' app" <<'EOF'
app	user	User	app.{$DOMAIN}
@label	app	App
@source	app	apps/app/app.caddy
@path	app	*	user
EOF
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
render_case app-marker-mismatch fail '1: # scaffold-app: names app "other", but site app.{$DOMAIN} guards with app "app"' <<'EOF'
# scaffold-app: other
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
render_case app-marker-malformed fail '1: the marker must read: # scaffold-app: <app>, with the app name in lower-case letters, digits, - or _' <<'EOF'
# scaffold-app: Sample App
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
render_case app-marker-twice fail '2: the app is named twice' <<'EOF'
# scaffold-app: app
# scaffold-app: app
app.{$DOMAIN} {
	import role "app" "user" app:8080
}
EOF
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
render_case app-marker-without-guard fail '1: site app.{$DOMAIN} carries an app-roles marker but has no import role guard' <<'EOF'
# scaffold-app: app
app.{$DOMAIN} {
	forward_auth authelia:9091 {
		uri /api/verify
	}
	reverse_proxy app:8080 {
		import strip_auth_cookie
	}
}
EOF

# --- 5. a second gateway --------------------------------------------------------
# apps/auth-quizbot names quiz-bot.example.com with a scaffold-gateway-domains marker.
# Its sites ask auth-quizbot, every other site asks auth; each gateway gets
# the manifest and member readers of its own apps alone, and joins only its
# own apps' members networks. The refusals: a site with hosts of both
# gateways, a domain claimed twice, the marker outside an auth-<name> folder,
# a snippet that sets scaffold_gateway, a guarded site whose gateway is not
# enabled, and a catalogue that still names auth:8080.
gw_fixture() {
  local root="$1"
  rm -rf "$root"
  mkdir -p "$root/apps/auth" "$root/apps/auth-quizbot" "$root/apps/stall" "$root/apps/quizbot"
  printf 'include:\n  - apps/auth/docker-compose.yml\n  - apps/auth-quizbot/docker-compose.yml\n  - apps/stall/docker-compose.yml\n  - apps/quizbot/docker-compose.yml\n' > "$root/docker-compose.yml"
  for a in auth auth-quizbot stall quizbot; do
    printf 'services:\n  %s:\n    image: example/%s\n' "$a" "$a" > "$root/apps/$a/docker-compose.yml"
  done
  cat > "$root/apps/auth/auth.caddy" <<'EOF'
# scaffold-lint: public -- the sign-in pages
auth.market.example.com {
	reverse_proxy auth:8080 {
		header_up X-Forwarded-Proto https
	}
}

(auth_gate_role) {
	reverse_proxy {vars.scaffold_gateway} {
		method GET
		rewrite /verify
		header_up X-Auth-App "{args[0]}"
		header_up X-Auth-Role "{args[1]}"
	}
}

(auth_gate_person) {
	reverse_proxy {vars.scaffold_gateway} {
		method GET
		rewrite /verify
		header_up X-Auth-Require person
	}
}
EOF
  cat > "$root/apps/auth-quizbot/auth-quizbot.caddy" <<'EOF'
# scaffold-gateway-domains: quiz-bot.example.com
# scaffold-lint: public -- the sign-in pages for quiz-bot.example.com
auth.quiz-bot.example.com {
	reverse_proxy auth-quizbot:8080 {
		header_up X-Forwarded-Proto https
	}
}
EOF
  cat > "$root/apps/stall/stall.caddy" <<'EOF'
# scaffold-members: stall_staff -- lists the staff
stall.market.example.com {
	import role "stall" "user" stall:8000
}
EOF
  cat > "$root/apps/quizbot/quizbot.caddy" <<'EOF'
# scaffold-roles: teacher "Teacher"
# scaffold-members: quizbot_teachers -- lists the teachers
quiz-bot.example.com, www.quiz-bot.example.com {
	handle /auth/gateway/* {
		import role "quizbot" "user" quizbot:8000
	}
	handle /teacher/* {
		import role "quizbot" "teacher" quizbot:8000
	}
	handle {
		# scaffold-lint: open-path -- /*: the student pages
		reverse_proxy quizbot:8000 {
			import strip_public
		}
	}
}
EOF
}
# site_vars <bundle> <site address>: the vars lines in that site's block.
site_vars() {
  awk -v want="$2 {" '$0 == want { f = 1; next } f && /^}/ { f = 0 } f && /vars scaffold_gateway/ { sub(/^[[:space:]]*/, ""); print }' "$1"
}
gw_fixture "$work/gw"
if bash "$renderer" "$work/gw" "$work/gw-out" >/dev/null 2>"$work/gw.err"; then
  bundle="$work/gw-out/apps.caddy"
  if [[ "$(site_vars "$bundle" 'quiz-bot.example.com, www.quiz-bot.example.com')" == "vars scaffold_gateway auth-quizbot:8080" \
     && "$(site_vars "$bundle" 'auth.quiz-bot.example.com')" == "vars scaffold_gateway auth-quizbot:8080" \
     && "$(site_vars "$bundle" 'stall.market.example.com')" == "vars scaffold_gateway auth:8080" \
     && "$(site_vars "$bundle" 'auth.market.example.com')" == "vars scaffold_gateway auth:8080" ]]; then
    pass "second gateway: each site asks the gateway of its domain"
  else
    fail "second gateway: the vars lines are not as expected:"; grep -n 'vars scaffold_gateway\|^[^ (].* {$' "$bundle" >&2
  fi
  main_roles="$(grep -v '^#' "$work/gw-out/app-roles.tsv" | cut -f1,2 | grep -v '^$' | sort -u)"
  mb_roles="$(grep -v '^#' "$work/gw-out/auth-quizbot/app-roles.tsv" | cut -f1,2 | grep -v '^$' | sort -u)"
  if ! grep -q quizbot <<<"$main_roles" && grep -q '^stall' <<<"$main_roles" \
     && ! grep -q stall <<<"$mb_roles" && grep -qx $'quizbot\tteacher' <<<"$mb_roles" \
     && grep -qx $'@source\tquizbot' <<<"$mb_roles"; then
    pass "second gateway: each manifest holds its own apps alone"
  else
    fail "second gateway: manifests mixed:"; printf 'auth:\n%s\nauth-quizbot:\n%s\n' "$main_roles" "$mb_roles" >&2
  fi
  if [[ "$(grep -v '^#' "$work/gw-out/member-readers.tsv")" == $'stall\tstall_staff' \
     && "$(grep -v '^#' "$work/gw-out/auth-quizbot/member-readers.tsv")" == $'quizbot\tquizbot_teachers' ]]; then
    pass "second gateway: each member readers file holds its own apps alone"
  else
    fail "second gateway: member readers mixed"; cat "$work/gw-out/member-readers.tsv" "$work/gw-out/auth-quizbot/member-readers.tsv" >&2
  fi
  if grep -q '^quiz-bot.example.com,www.quiz-bot.example.com' "$work/gw-out/auth-quizbot/route-access.tsv" \
     && grep -q '^auth.quiz-bot.example.com' "$work/gw-out/auth-quizbot/route-access.tsv" \
     && ! grep -q 'market' "$work/gw-out/auth-quizbot/route-access.tsv" \
     && grep -q '^stall.market.example.com' "$work/gw-out/route-access.tsv" && grep -q '^quiz-bot.example.com' "$work/gw-out/route-access.tsv"; then
    pass "second gateway: its access table holds its own sites; the server's table holds every site"
  else
    fail "second gateway: access tables not as expected"; cat "$work/gw-out/route-access.tsv" "$work/gw-out/auth-quizbot/route-access.tsv" >&2
  fi
  nets="$work/gw-out/networks.yml"
  auth_block="$(awk '/^  auth:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  mb_block="$(awk '/^  auth-quizbot:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  if grep -A2 '^      stall_members:$' <<<"$auth_block" | grep -q -- '- auth-members' \
     && ! grep -q quizbot_members <<<"$auth_block" \
     && grep -q '^      auth_proxy: {}$' <<<"$auth_block" \
     && grep -A2 '^      quizbot_members:$' <<<"$mb_block" | grep -q -- '- auth-members' \
     && ! grep -q stall_members <<<"$mb_block" \
     && grep -q '^      auth-quizbot_proxy: {}$' <<<"$mb_block"; then
    pass "second gateway: each gateway is auth-members on its own apps' members networks alone"
  else
    fail "second gateway: members networks not as expected:"; cat "$nets" >&2
  fi
else
  fail "renderer refused the two-gateway fixture: $(cat "$work/gw.err")"
fi

# gw_refused <name> <grep pattern> <command editing the fixture at $root>
gw_refused() {
  local name="$1" want="$2" root="$work/gw-$1" rc=0
  gw_fixture "$root"
  eval "$3"
  bash "$renderer" "$root" "$root-out" >/dev/null 2>"$root.err" || rc=$?
  if [[ $rc -ne 0 ]] && grep -q -- "$want" "$root.err"; then
    pass "second gateway: $name is refused ($want)"
  else
    fail "second gateway: $name should be refused with '$want'; rc=$rc stderr:"; cat "$root.err" >&2
  fi
}
# Each edit is run by eval inside gw_refused, against that case's $root.
# shellcheck disable=SC2016
{
gw_refused two-gateway-site 'names hosts of two gateways' \
  'sed -i.bak "s/^stall\.market\.example\.com {/stall.market.example.com, shop.quiz-bot.example.com {/" "$root/apps/stall/stall.caddy"'
gw_refused domain-claimed-twice 'already claimed by another gateway' \
  'mkdir -p "$root/apps/auth-demo"; printf "# scaffold-gateway-domains: demo.org quiz-bot.example.com\n" > "$root/apps/auth-demo/auth-demo.caddy"'
gw_refused marker-on-apps-auth 'only a second gateway' \
  'sed -i.bak "1i\\
# scaffold-gateway-domains: market.example.com
" "$root/apps/auth/auth.caddy"'
gw_refused marker-on-an-app 'only a second gateway' \
  'sed -i.bak "1i\\
# scaffold-gateway-domains: stall.market.example.com
" "$root/apps/stall/stall.caddy"'
gw_refused domain-with-placeholder 'is not a domain' \
  'sed -i.bak "s/^# scaffold-gateway-domains: .*/# scaffold-gateway-domains: quiz-bot.{\$DOMAIN}/" "$root/apps/auth-quizbot/auth-quizbot.caddy"'
gw_refused hand-set-vars 'may not set scaffold_gateway' \
  'sed -i.bak "s/^\timport role \"stall\"/\tvars scaffold_gateway auth-quizbot:8080\n&/" "$root/apps/stall/stall.caddy"'
gw_refused hand-set-vars-block 'may not set scaffold_gateway' \
  'sed -i.bak "s/^\timport role \"stall\"/\tvars {\n\t\tscaffold_gateway auth-quizbot:8080\n\t}\n&/" "$root/apps/stall/stall.caddy"'
gw_refused gateway-not-enabled 'apps/auth-quizbot, which is not enabled' \
  'sed -i.bak "/auth-quizbot/d" "$root/docker-compose.yml"; sed -i.bak "/scaffold-members/d" "$root/apps/quizbot/quizbot.caddy"'
gw_refused members-gateway-not-enabled 'but apps/auth-quizbot is not enabled' \
  'sed -i.bak "/auth-quizbot/d" "$root/docker-compose.yml"; printf "# scaffold-members: quizbot_teachers -- lists the teachers\n# scaffold-lint: public -- the student pages\nquiz-bot.example.com {\n\treverse_proxy quizbot:8000 {\n\t\timport strip_public\n\t}\n}\n" > "$root/apps/quizbot/quizbot.caddy"'
gw_refused catalogue-names-auth 'must send its check to {vars.scaffold_gateway}' \
  'sed -i.bak "s/reverse_proxy {vars.scaffold_gateway} {/reverse_proxy auth:8080 {/" "$root/apps/auth/auth.caddy"'
gw_refused person-gate-names-auth 'the (auth_gate_person) snippet must send its check to {vars.scaffold_gateway}' \
  'printf "\n(auth_gate_person) {\n\treverse_proxy auth:8080 {\n\t\trewrite /verify\n\t}\n}\n" >> "$root/apps/auth/auth.caddy"'
}

# A subdomain belongs to the gateway of its domain, and a look-alike host to
# apps/auth; a hand-written verify may ask {vars.scaffold_gateway} and keep
# the session cookie, as one to auth:8080 may.
gw_fixture "$work/gw-hosts"
mkdir -p "$work/gw-hosts/apps/other"
cat > "$work/gw-hosts/apps/other/other.caddy" <<'EOF'
# scaffold-lint: public -- a look-alike host
notquiz-bot.example.com {
	reverse_proxy other:8000 {
		import strip_public
	}
}

# scaffold-lint: public -- a subdomain
https://docs.quiz-bot.example.com:443 {
	handle /hello {
		reverse_proxy {vars.scaffold_gateway} {
			header_up X-Forwarded-Proto https
		}
	}
	reverse_proxy other:8000 {
		import strip_public
	}
}
EOF
if bash "$renderer" "$work/gw-hosts" "$work/gw-hosts-out" >/dev/null 2>"$work/gw-hosts.err" \
   && [[ "$(site_vars "$work/gw-hosts-out/apps.caddy" 'notquiz-bot.example.com')" == "vars scaffold_gateway auth:8080" \
      && "$(site_vars "$work/gw-hosts-out/apps.caddy" 'https://docs.quiz-bot.example.com:443')" == "vars scaffold_gateway auth-quizbot:8080" ]]; then
  pass "second gateway: a subdomain follows its domain, a look-alike host does not, and a verify may ask {vars.scaffold_gateway}"
else
  fail "second gateway: host placement or the verify exemption is wrong:"; cat "$work/gw-hosts.err" >&2
  grep -n 'vars scaffold_gateway\|^[^ (].* {$' "$work/gw-hosts-out/apps.caddy" >&2 || true
fi

# On a server with one gateway, every site asks auth, once.
single="$work/fixture-out/apps.caddy"
sites_n="$(grep -c -E '^[^[:space:]#(].*\{[[:space:]]*$' "$single")"
vars_n="$(grep -c -x '    vars scaffold_gateway auth:8080' "$single")"
if [[ "$sites_n" -gt 0 && "$sites_n" == "$vars_n" ]] && ! grep -v -x '    vars scaffold_gateway auth:8080' "$single" | grep -q scaffold_gateway; then
  pass "one gateway: each of the $sites_n site blocks asks auth:8080, once"
else
  fail "one gateway: $sites_n sites but $vars_n vars lines"; cat "$single" >&2
fi

# --- 6. the gateway's key set for apps that verify signed identity ------------
# An app whose snippet carries "# scaffold-signed-identity -- <why>" is given
# the signing-keys.pub of the gateway of its own sites, read-only at
# /etc/vps-auth/signing-keys.pub, in the long syntax with create_host_path
# false; an app without the marker is given nothing. With a second gateway,
# each app is given its own gateway's key set. A missing, empty or
# directory key set, a marker with a value, a marker on a gateway and a
# gateway that is not enabled are refused, and an app that also mounts the
# file itself is warned about. The compose case then proves that the rendered
# mount fails a compose up when the file is missing, instead of Docker
# creating a directory in its place, and gives the container the file when it
# is present.
signed_key_line='kid1 AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
# key_mount <networks.yml> <service>: the volumes of that service, one line.
key_mount() {
  awk -v want="  $2:" '$0 == want { f = 1; next } /^  [^ ]/ || /^[^ ]/ { f = 0 }
    f { sub(/^[[:space:]]+/, ""); printf " %s", $0 } END { printf " " }' "$1"
}
signed_mount_auth=' volumes: - type: bind source: ../../apps/auth/signing-keys.pub target: /etc/vps-auth/signing-keys.pub read_only: true bind: create_host_path: false '
members_fixture "$work/signed" yes
sed -i.bak '1i\
# scaffold-signed-identity -- checks Remote-Assertion on every gated request
' "$work/signed/apps/rota/rota.caddy" && rm -f "$work/signed/apps/rota/rota.caddy.bak"
printf '# The gateway public key set.\n%s\n' "$signed_key_line" > "$work/signed/apps/auth/signing-keys.pub"
if bash "$renderer" "$work/signed" "$work/signed-out" >/dev/null 2>"$work/signed.err"; then
  nets="$work/signed-out/networks.yml"
  if [[ "$(key_mount "$nets" rota)" == " networks: - rota_proxy$signed_mount_auth" ]] \
     && ! grep -q signing-keys <<<"$(key_mount "$nets" cases)" \
     && ! grep -q signing-keys <<<"$(key_mount "$nets" auth)" \
     && [[ "$(grep -c 'source: ' "$nets")" == 1 ]]; then
    pass "signed identity: the marked app is given apps/auth's key set read-only, in the long syntax; the others are given nothing"
  else
    fail "signed identity: the mount is not as expected:"; cat "$nets" >&2
  fi
  if [[ -s "$work/signed.err" ]]; then
    fail "signed identity: the renderer warned on a clean fixture: $(cat "$work/signed.err")"
  else
    pass "signed identity: a clean fixture renders without a warning"
  fi
else
  fail "renderer refused the signed-identity fixture: $(cat "$work/signed.err")"
fi

# A second gateway: each marked app is given its own gateway's key set.
gw_fixture "$work/gw-signed"
for a in stall quizbot; do
  sed -i.bak '1i\
# scaffold-signed-identity -- checks Remote-Assertion
' "$work/gw-signed/apps/$a/$a.caddy" && rm -f "$work/gw-signed/apps/$a/$a.caddy.bak"
done
printf '%s\n' "$signed_key_line" > "$work/gw-signed/apps/auth/signing-keys.pub"
printf '%s\n' "$signed_key_line" > "$work/gw-signed/apps/auth-quizbot/signing-keys.pub"
if bash "$renderer" "$work/gw-signed" "$work/gw-signed-out" >/dev/null 2>"$work/gw-signed.err"; then
  nets="$work/gw-signed-out/networks.yml"
  if grep -q 'source: ../../apps/auth/signing-keys.pub' <<<"$(key_mount "$nets" stall)" \
     && grep -q 'source: ../../apps/auth-quizbot/signing-keys.pub' <<<"$(key_mount "$nets" quizbot)" \
     && ! grep -q 'signing-keys' <<<"$(key_mount "$nets" auth-quizbot)"; then
    pass "signed identity: with a second gateway, each app is given the key set of its own gateway"
  else
    fail "signed identity: the second gateway's mounts are not as expected:"; cat "$nets" >&2
  fi
else
  fail "renderer refused the two-gateway signed fixture: $(cat "$work/gw-signed.err")"
fi

# signed_refused <name> <grep pattern> <command editing the fixture at $root>
signed_refused() {
  local name="$1" want="$2" root="$work/signed-$1" rc=0
  rm -rf "$root"
  cp -R "$work/gw-signed" "$root"
  eval "$3"
  bash "$renderer" "$root" "$root-out" >/dev/null 2>"$root.err" || rc=$?
  if [[ $rc -ne 0 ]] && grep -qF -- "$want" "$root.err"; then
    pass "signed identity: $name is refused"
  else
    fail "signed identity: $name should be refused with '$want'; rc=$rc stderr:"; cat "$root.err" >&2
  fi
}
# Each edit is run by eval inside signed_refused, against that case's $root.
# shellcheck disable=SC2016
{
signed_refused missing-key-file 'apps/quizbot verifies the signed identity of the gateway apps/auth-quizbot (scaffold-signed-identity), but this repo has no apps/auth-quizbot/signing-keys.pub' \
  'rm "$root/apps/auth-quizbot/signing-keys.pub"'
signed_refused empty-key-file 'apps/auth/signing-keys.pub lists no key' \
  'printf "# no key yet\n\n" > "$root/apps/auth/signing-keys.pub"'
signed_refused key-file-is-a-directory 'apps/auth/signing-keys.pub is a directory' \
  'rm "$root/apps/auth/signing-keys.pub"; mkdir "$root/apps/auth/signing-keys.pub"'
signed_refused marker-with-a-value 'the scaffold-signed-identity marker takes no value' \
  'sed -i.bak "s/^# scaffold-signed-identity --.*/# scaffold-signed-identity: auth/" "$root/apps/stall/stall.caddy"'
signed_refused marker-on-a-gateway 'apps/auth-quizbot is a gateway' \
  'sed -i.bak "1i\\
# scaffold-signed-identity -- the gateway itself
" "$root/apps/auth-quizbot/auth-quizbot.caddy"'
signed_refused gateway-not-enabled 'but apps/auth-quizbot is not enabled' \
  'sed -i.bak "/auth-quizbot/d" "$root/docker-compose.yml"; sed -i.bak "/scaffold-members/d" "$root/apps/quizbot/quizbot.caddy"; printf "# scaffold-signed-identity -- checks Remote-Assertion\n# scaffold-lint: public -- the student pages\nquiz-bot.example.com {\n\treverse_proxy quizbot:8000 {\n\t\timport strip_public\n\t}\n}\n" > "$root/apps/quizbot/quizbot.caddy"'
}

# An app that mounts the key set itself is warned about, and still renders.
rm -rf "$work/signed-own"; cp -R "$work/gw-signed" "$work/signed-own"
printf '    volumes:\n      - ../auth/signing-keys.pub:/etc/vps-auth/signing-keys.pub:ro\n' >> "$work/signed-own/apps/stall/docker-compose.yml"
printf 'services:\n  other:\n    image: example/other\n    volumes:\n      - ../auth/signing-keys.pub:/etc/vps-auth/signing-keys.pub:ro\n' > "$work/signed-own/apps/other.yml"
if bash "$renderer" "$work/signed-own" "$work/signed-own-out" >/dev/null 2>"$work/signed-own.err" \
   && grep -qF 'WARNING: apps/stall/docker-compose.yml mounts /etc/vps-auth/signing-keys.pub itself, and the renderer already mounts' "$work/signed-own.err"; then
  pass "signed identity: an app that also mounts the key set itself is warned about and still renders"
else
  fail "signed identity: no warning for an app's own mount: $(cat "$work/signed-own.err")"
fi

# The compose case. The rendered networks.yml is included as a server repo
# includes it, and the app runs the pinned Caddy image from caddy.base.yml.
# Docker is needed (it is on every GitHub-hosted runner); the test fails
# plainly if it is missing rather than pretending to pass.
if ! docker info >/dev/null 2>&1; then
  fail "signed identity: the compose case needs a running Docker"
else
  caddy_image="$(sed -n 's/^[[:space:]]*image:[[:space:]]*\(caddy:[^[:space:]]*@sha256:[0-9a-f]*\).*/\1/p' "$docker_dir/caddy.base.yml" | sed -n 1p)"
  croot="$work/signed-compose"
  mkdir -p "$croot/apps/auth" "$croot/apps/rota"
  printf 'include:\n  - base.yml\n  - .generated/caddy/networks.yml\n  - apps/auth/docker-compose.yml\n  - apps/rota/docker-compose.yml\n' > "$croot/docker-compose.yml"
  printf 'services:\n  caddy:\n    image: %s\n    command: ["true"]\n' "$caddy_image" > "$croot/base.yml"
  printf 'services:\n  auth:\n    image: %s\n    command: ["true"]\n' "$caddy_image" > "$croot/apps/auth/docker-compose.yml"
  printf 'services:\n  rota:\n    image: %s\n    command: ["cat", "/etc/vps-auth/signing-keys.pub"]\n' "$caddy_image" > "$croot/apps/rota/docker-compose.yml"
  for a in auth rota; do
    # shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
    printf '# scaffold-lint: public -- a test fixture\n%s.{$DOMAIN} {\n\treverse_proxy %s:8080 {\n\t\timport strip_public\n\t}\n}\n' "$a" "$a" > "$croot/apps/$a/$a.caddy"
  done
  sed -i.bak '1i\
# scaffold-signed-identity -- checks Remote-Assertion
' "$croot/apps/rota/rota.caddy" && rm -f "$croot/apps/rota/rota.caddy.bak"
  printf '%s\n' "$signed_key_line" > "$croot/apps/auth/signing-keys.pub"
  project="keymount-test-$$"
  if ! bash "$renderer" "$croot" >/dev/null 2>"$croot.err"; then
    fail "signed identity: the compose fixture did not render: $(cat "$croot.err")"
  else
    if got="$(cd "$croot" && docker compose -p "$project" run --rm --no-deps rota 2>"$croot.run.err")" \
       && [[ "$(printf '%s' "$got" | tr -d '\r')" == "$signed_key_line" ]]; then
      pass "signed identity: compose gives the app the gateway's key set"
    else
      fail "signed identity: the app did not read the key set (got '$got'): $(cat "$croot.run.err")"
    fi
    # The key set goes missing after the render, as a deleted file would.
    rm "$croot/apps/auth/signing-keys.pub"
    if (cd "$croot" && docker compose -p "$project" up --no-deps --no-start rota >/dev/null 2>"$croot.up.err" \
        && docker compose -p "$project" start rota >/dev/null 2>>"$croot.up.err"); then
      fail "signed identity: compose started the app without the key set"
    elif [[ -e "$croot/apps/auth/signing-keys.pub" ]]; then
      fail "signed identity: Docker created apps/auth/signing-keys.pub ($(file -b "$croot/apps/auth/signing-keys.pub" 2>/dev/null || echo present)) instead of failing"
    elif grep -q 'does not exist' "$croot.up.err"; then
      pass "signed identity: without the key set, compose fails and creates no directory in its place"
    else
      fail "signed identity: compose failed for another reason: $(cat "$croot.up.err")"
    fi
    (cd "$croot" && docker compose -p "$project" down --remove-orphans >/dev/null 2>&1) || true
  fi
fi

# Every site serves fingerprinted and ?v= static assets as immutable, so a
# gated app's warm assets never touch the network or the gateway check.
hashed_n="$(grep -c -F '    header @scaffold_static_hashed ?Cache-Control "private, max-age=31536000, immutable"' "$single")"
versioned_n="$(grep -c -F '    header @scaffold_static_versioned ?Cache-Control "private, max-age=31536000, immutable"' "$single")"
if [[ "$sites_n" -gt 0 && "$hashed_n" == "$sites_n" && "$versioned_n" == "$sites_n" ]]; then
  pass "static assets: each of the $sites_n site blocks marks fingerprinted and ?v= assets immutable"
else
  fail "static assets: $sites_n sites, $hashed_n hashed and $versioned_n versioned cache headers"
fi
# The fingerprint pattern itself: a hash or a Hugo processed-image name
# matches; a plain asset or a document does not.
hashed_re="$(sed -n 's/^    @scaffold_static_hashed path_regexp //p' "$single" | sed -n 1p)"
if python3 - "$hashed_re" <<'PY'
import re, sys
r = re.compile(sys.argv[1])
yes = ["/static/app.9f3a1c2b.css", "/js/main.0123456789abcdef.js", "/img/photo_hu_9f3a1c2b4d5e6f70.webp", "/f/font.abcdef12.woff2"]
no = ["/static/app.css", "/static/app.9f3a1c2.css", "/index.9f3a1c2b.html", "/report.9f3a1c2b", "/img/photo_hu_123.webp"]
bad = [p for p in yes if not r.search(p)] + [p for p in no if r.search(p)]
if bad:
    print("\n".join(bad))
sys.exit(1 if bad else 0)
PY
then
  pass "static assets: the fingerprint pattern matches hashed names and leaves plain ones alone"
else
  fail "static assets: the fingerprint pattern '$hashed_re' misjudges the paths above"
fi

# --- an app with no site -------------------------------------------------------
# An app with no snippet serves nothing, so Caddy does not join its proxy
# network. The app keeps a proxy network of its own, which no other service
# joins, and an app with a snippet is unchanged.
mkdir -p "$work/nosite/apps/web" "$work/nosite/apps/batch"
printf 'include:\n  - apps/web/docker-compose.yml\n  - apps/batch/docker-compose.yml\n' > "$work/nosite/docker-compose.yml"
for a in web batch; do
  printf 'services:\n  %s:\n    image: example/%s\n' "$a" "$a" > "$work/nosite/apps/$a/docker-compose.yml"
done
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
printf '# scaffold-lint: public -- a test fixture\nweb.{$DOMAIN} {\n\treverse_proxy web:8080 {\n\t\timport strip_public\n\t}\n}\n' > "$work/nosite/apps/web/web.caddy"
if bash "$renderer" "$work/nosite" "$work/nosite-out" >/dev/null 2>"$work/nosite.err"; then
  nets="$work/nosite-out/networks.yml"
  caddy_block="$(awk '/^  caddy:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  batch_block="$(awk '/^  batch:/{f=1;next} /^  [a-z]/{f=0} f' "$nets")"
  if grep -q -- '- web_proxy' <<<"$caddy_block" && ! grep -q 'batch_proxy' <<<"$caddy_block" \
     && grep -q -- '- batch_proxy' <<<"$batch_block" && grep -q '^  batch_proxy: {}$' "$nets"; then
    pass "no site: Caddy joins web_proxy and not batch_proxy, and batch keeps a network of its own"
  else
    fail "no site: networks.yml is not as expected:"; cat "$nets" >&2
  fi
else
  fail "no site: the renderer refused an app with no snippet:"; cat "$work/nosite.err" >&2
fi

# --- a gateway that is off -------------------------------------------------------
# A server with no email service runs with apps/auth commented out of the
# include list. The gateway's own site is then left
# out of apps.caddy and route-access.tsv, so neither Caddy nor the deploy
# probes ask for it, and its snippet definitions stay for the other apps'
# guards. Enabled, the gateway's site is rendered as before.
mkdir -p "$work/gwoff/apps/auth" "$work/gwoff/apps/web"
printf 'services:\n  auth:\n    image: example/auth\n' > "$work/gwoff/apps/auth/docker-compose.yml"
printf 'services:\n  web:\n    image: example/web\n' > "$work/gwoff/apps/web/docker-compose.yml"
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
printf '(strip_public) {\n\theader_up -Cookie\n}\n\n# scaffold-lint: public -- the sign-in service itself\nauth.{$DOMAIN} {\n\treverse_proxy auth:8080\n}\n' > "$work/gwoff/apps/auth/auth.caddy"
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
printf '# scaffold-lint: public -- a test fixture\nweb.{$DOMAIN} {\n\treverse_proxy web:8080 {\n\t\timport strip_public\n\t}\n}\n' > "$work/gwoff/apps/web/web.caddy"
printf 'include:\n  - apps/web/docker-compose.yml\n  # - apps/auth/docker-compose.yml\n' > "$work/gwoff/docker-compose.yml"
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
if bash "$renderer" "$work/gwoff" "$work/gwoff-out" >/dev/null 2>"$work/gwoff.err"; then
  if ! grep -q 'auth\.{\$DOMAIN}' "$work/gwoff-out/apps.caddy" && grep -q '^(strip_public)' "$work/gwoff-out/apps.caddy" \
     && grep -q '^web\.{\$DOMAIN}' "$work/gwoff-out/apps.caddy" \
     && ! grep -q '^auth\.' "$work/gwoff-out/route-access.tsv" && grep -q '^web\.{\$DOMAIN}	public' "$work/gwoff-out/route-access.tsv"; then
    pass "gateway off: its site is left out of apps.caddy and route-access.tsv, and its snippets are kept"
  else
    fail "gateway off: the bundle is not as expected:"; cat "$work/gwoff-out/apps.caddy" "$work/gwoff-out/route-access.tsv" >&2
  fi
else
  fail "gateway off: the renderer refused the fixture:"; cat "$work/gwoff.err" >&2
fi
printf 'include:\n  - apps/web/docker-compose.yml\n  - apps/auth/docker-compose.yml\n' > "$work/gwoff/docker-compose.yml"
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
if bash "$renderer" "$work/gwoff" "$work/gwon-out" >/dev/null 2>"$work/gwon.err"; then
  if grep -q '^auth\.{\$DOMAIN}' "$work/gwon-out/apps.caddy" && grep -q '^auth\.{\$DOMAIN}	public' "$work/gwon-out/route-access.tsv"; then
    pass "gateway on: its site is rendered and listed"
  else
    fail "gateway on: the gateway's site is missing:"; cat "$work/gwon-out/apps.caddy" "$work/gwon-out/route-access.tsv" >&2
  fi
else
  fail "gateway on: the renderer refused the fixture:"; cat "$work/gwon.err" >&2
fi

# 8. A fixed proxy address. An app whose compose file carries
#    "# scaffold-proxy-subnet: 10.232.N.0/24" (a backbar.yaml copy) has an
#    IPv4-only proxy network with that subnet and a dynamic range of .128 to
#    .255, and Caddy joins it at .2. A malformed marker and two apps on one
#    subnet are refused. With Docker, a real network shows that another
#    container is given an address in the range, and that a request for .2
#    is refused while Caddy holds it.
mkdir -p "$work/fixed/apps/web" "$work/fixed/apps/old"
printf '# scaffold-proxy-subnet: 10.232.7.0/24\nservices:\n  web:\n    image: example/web\n' > "$work/fixed/apps/web/docker-compose.yml"
printf 'services:\n  old:\n    image: example/old\n' > "$work/fixed/apps/old/docker-compose.yml"
for a in web old; do
  # shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
  printf '# scaffold-lint: public -- a test fixture\n%s.{$DOMAIN} {\n\treverse_proxy %s:8080 {\n\t\timport strip_public\n\t}\n}\n' "$a" "$a" > "$work/fixed/apps/$a/$a.caddy"
done
# shellcheck disable=SC2016 # {$DOMAIN} is Caddy's placeholder, written literally
printf '(strip_public) {\n\theader_up -Cookie\n}\n' > "$work/fixed/apps/old/snippets.caddy"
printf 'include:\n  - apps/web/docker-compose.yml\n  - apps/old/docker-compose.yml\n' > "$work/fixed/docker-compose.yml"
if bash "$renderer" "$work/fixed" "$work/fixed-out" >/dev/null 2>"$work/fixed.err"; then
  got="$(python3 -c '
import sys, yaml
n = yaml.safe_load(open(sys.argv[1]))
c = n["services"]["caddy"]["networks"]
w = n["networks"]["web_proxy"]
print(c["web_proxy"]["ipv4_address"], w["enable_ipv6"], w["ipam"]["config"][0]["subnet"],
      w["ipam"]["config"][0]["ip_range"], c["old_proxy"], n["networks"]["old_proxy"])' "$work/fixed-out/networks.yml")"
  if [[ "$got" == "10.232.7.2 False 10.232.7.0/24 10.232.7.128/25 {} {}" ]]; then
    pass "fixed proxy address: Caddy at .2 on an IPv4-only subnet with a range above it, and an unmarked app as before"
  else
    fail "fixed proxy address: networks.yml is not as expected ($got):"; cat "$work/fixed-out/networks.yml" >&2
  fi
else
  fail "fixed proxy address: the renderer refused the fixture:"; cat "$work/fixed.err" >&2
fi
for bad in "10.232.0.0/24" "10.232.255.0/24" "10.231.7.0/24" "10.232.7.0/16" "10.232.07.0/24"; do
  printf '# scaffold-proxy-subnet: %s\nservices:\n  old:\n    image: example/old\n' "$bad" > "$work/fixed/apps/old/docker-compose.yml"
  if bash "$renderer" "$work/fixed" "$work/fixed-bad" >/dev/null 2>"$work/fixed-bad.err" \
     || ! grep -q 'scaffold-proxy-subnet marker must be' "$work/fixed-bad.err"; then
    fail "fixed proxy address: the marker $bad was not refused"
  else
    pass "fixed proxy address: the marker $bad is refused"
  fi
done
printf '# scaffold-proxy-subnet: 10.232.7.0/24\nservices:\n  old:\n    image: example/old\n' > "$work/fixed/apps/old/docker-compose.yml"
if bash "$renderer" "$work/fixed" "$work/fixed-dup" >/dev/null 2>"$work/fixed-dup.err" \
   || ! grep -q 'both use the proxy subnet 10.232.7.0/24.*to "# scaffold-proxy-subnet: 10.232.1.0/24"' "$work/fixed-dup.err"; then
  fail "fixed proxy address: two apps on one subnet were not refused"; cat "$work/fixed-dup.err" >&2
else
  pass "fixed proxy address: two apps on one subnet are refused"
fi
if command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then
  net="bbtest-fixed-$$"
  if docker network create --subnet 10.232.250.0/24 --ip-range 10.232.250.128/25 "$net" >/dev/null 2>"$work/fixed-net.err"; then
    docker run -d --rm --name "$net-caddy" --network "$net" --ip 10.232.250.2 busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662 sleep 60 >/dev/null
    other="$(docker run --rm --network "$net" busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662 sh -c "ip -4 -o addr show eth0 | awk '{print \$4}'")"
    if docker run --rm --network "$net" --ip 10.232.250.2 busybox:1.36@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662 true >/dev/null 2>&1; then
      fail "fixed proxy address: a second container was given Caddy's address"
    elif [[ "$other" == 10.232.250.1[2-9][0-9]/24 || "$other" == 10.232.250.2[0-5][0-9]/24 ]]; then
      pass "fixed proxy address: another container is given $other, and a request for .2 is refused"
    else
      fail "fixed proxy address: another container was given $other, outside the range"
    fi
    docker rm -f "$net-caddy" >/dev/null 2>&1 || true
    docker network rm "$net" >/dev/null 2>&1 || true
  else
    fail "fixed proxy address: Docker could not create the test network:"; cat "$work/fixed-net.err" >&2
  fi
else
  fail "fixed proxy address: Docker is needed for the address test"
fi

# --- 8. Cross-Origin-Opener-Policy ----------------------------------------------
policy="$work/policy"
mkdir -p "$policy"/apps/{auth,auth-two,notes,open,files}
cat > "$policy/apps/auth/auth.caddy" <<'EOF'
# scaffold-lint: public -- the sign-in pages
auth.{$DOMAIN} {
	reverse_proxy auth:8080
}
# scaffold-lint: public -- a page in the gateway's folder that is not its sign-in host
help.{$DOMAIN} {
	respond "help"
}
# scaffold-lint: public -- the sign-in pages under another name
door.{$DOMAIN} {
	handle {
		reverse_proxy auth:8080
	}
}
(strip_public) {
	header_up -X-Test
}
(auth_gate_role) {
	reverse_proxy {vars.scaffold_gateway}
}
(role) {
	route {
		header +X-Guard yes
		reverse_proxy {args[2]}
	}
}
EOF
cat > "$policy/apps/auth-two/auth-two.caddy" <<'EOF'
# scaffold-gateway-domains: two.example.test
# scaffold-lint: public -- the second gateway's sign-in pages
auth.two.example.test {
	reverse_proxy auth-two:8080
}
EOF
printf 'include:\n' > "$policy/docker-compose.yml"
for a in auth auth-two; do
  printf 'services:\n  %s:\n    image: x\n' "$a" > "$policy/apps/$a/docker-compose.yml"
  printf '  - apps/%s/docker-compose.yml\n' "$a" >> "$policy/docker-compose.yml"
done
cat > "$policy/apps/notes/notes.caddy" <<'EOF'
notes.{$DOMAIN} {
	import role "notes" "user" notes:8080
}
EOF
cat > "$policy/apps/open/open.caddy" <<'EOF'
# scaffold-lint: public -- a public app
open.{$DOMAIN} {
	reverse_proxy open:8080 {
		import strip_public
	}
}
EOF
cat > "$policy/apps/files/files.caddy" <<'EOF'
# scaffold-lint: public -- pages from a folder, with a header of their own
files.{$DOMAIN} {
	redir /old /
	respond /missing 404
	handle_errors {
		header Cross-Origin-Opener-Policy unsafe-none
		respond "error" {err.status_code}
	}
	error /broken 503
	handle /own {
		reverse_proxy open:8080 {
			import strip_public
			header_down Cross-Origin-Opener-Policy same-origin-allow-popups
		}
	}
	handle /missing-file {
		file_server {
			root /nowhere
		}
	}
	handle /next {
		header Refresh "0;url=https://notes.example.test/edit/0123456789abcdef0123456789abcdef01234567"
		respond "next"
	}
	respond "page"
}
EOF
if bash "$renderer" "$policy" "$policy-out" >/dev/null 2> "$policy.err"; then
  bundle="$policy-out/apps.caddy"
  # policy_lines <site address>: how often a site holds the deferred header block.
  policy_lines() { awk -v want="$1 {" '$0 == want { f = 1; next } f && /^}/ { f = 0 } f && $0 == "    header @scaffold_opener_default {" { n++ } END { print n + 0 }' "$bundle"; }
  got=""
  # shellcheck disable=SC2016  # the addresses hold literal placeholders
  for s in 'auth.{$DOMAIN}' auth.two.example.test 'door.{$DOMAIN}' 'help.{$DOMAIN}' 'notes.{$DOMAIN}' 'open.{$DOMAIN}' 'files.{$DOMAIN}'; do got+="$(policy_lines "$s")"; done
  if [[ "$got" == 0001111 ]]; then
    pass "opener policy: every site has the lines once, and no site of a gateway has them"
  else
    fail "opener policy: the sites hold the lines $got times, not 0001111"
  fi
  image="$(sed -n 's/^ *image: *\(caddy:[^ ]*\).*/\1/p' "$docker_dir/caddy.base.yml" | head -n1)"
  { printf '{\n\tadmin off\n\tlocal_certs\n\tskip_install_trust\n}\n'; cat "$bundle"
    printf ':8080 {\n\theader Cross-Origin-Opener-Policy same-origin\n\trespond "app"\n}\n'; } > "$policy/Caddyfile"
  chmod 0755 "$work"
  box="$(docker run -d --rm -e DOMAIN=example.test --add-host notes:127.0.0.1 --add-host open:127.0.0.1 \
    -v "$policy/Caddyfile:/etc/caddy/Caddyfile:ro" "$image")"
  # answer <host> <path> [Sec-CH-UA]: the header's values, or - for none.
  # With field set, the values of that header.
  answer() {
    local out field="${field:-cross-origin-opener-policy}"
    out="$(docker exec "$box" curl -sk -m 5 -o /dev/null -D - ${3:+-H "Sec-CH-UA: $3"} --resolve "$1.example.test:443:127.0.0.1" "https://$1.example.test$2" | tr -d '\r' || true)"
    [[ -n "$out" ]] || { echo "no answer"; return; }
    awk -v field="$field:" 'tolower($1) == field { v = v (v == "" ? "" : ",") $2 } END { print (v == "" ? "-" : v) }' <<<"$out"
  }
  for _ in $(seq 1 30); do [[ "$(answer notes /)" == "no answer" ]] || break; sleep 0.5; done
  chromium='"Chromium";v="147", "Google Chrome";v="147", "Not A(Brand";v="8"'
  while read -r host path others in_chromium; do
    a="$(answer "$host" "$path")"; b="$(answer "$host" "$path" "$chromium")"
    if [[ "$a" == "$others" && "$b" == "$in_chromium" ]]; then
      pass "opener policy: $host$path answers $others, and $in_chromium in Chromium"
    else
      fail "opener policy: $host$path answers $a, and $b in Chromium, not $others and $in_chromium"
    fi
  done <<'EOF'
notes / unsafe-none same-origin
open / unsafe-none same-origin
files / unsafe-none -
files /own unsafe-none same-origin-allow-popups
files /missing-file unsafe-none unsafe-none
files /missing unsafe-none -
files /broken unsafe-none unsafe-none
files /old unsafe-none -
EOF
  # A service worker looks for a saved page by its request, so a page without
  # the policy must not have Vary: Sec-CH-UA, or the worker never finds it.
  got="$(field=vary answer files / "$chromium") $(field=vary answer files /) $(field=vary answer open / "$chromium") $(field=vary answer open /)"
  if [[ "$got" == "- Sec-CH-UA Sec-CH-UA Sec-CH-UA" ]]; then
    pass "opener policy: only an answer that has the policy varies by browser"
  else
    fail "opener policy: Vary is $got, not only where the answer has the policy"
  fi
  answer files /next >/dev/null
  logged="$(docker exec "$box" grep -F '/next' /var/log/caddy/access.log || true)"
  if grep -qF '"Refresh":["0;url=https://notes.example.test/edit/REDACTED"]' <<<"$logged" && ! grep -qF 0123456789abcdef <<<"$logged"; then
    pass "the access log holds no token that a Refresh header carries"
  else
    fail "the access log's entry for a Refresh header: $logged"
  fi
  docker rm -f "$box" >/dev/null 2>&1 || true
  box=""
else
  fail "opener policy: the sites do not render:"; cat "$policy.err" >&2
fi
# opener_case <name> <pass|fail>: a public site whose lines are on stdin, with
# two snippets, one of which sets the header by way of the other, and a third
# that takes the lines of a header block from its import.
opener_case() {
  # shellcheck disable=SC2016  # the snippet holds a literal placeholder
  render_case "opener-$1" "$2" 'remove Cross-Origin-Opener-Policy from this line' < <(
    printf '(outer) {\n\timport inner\n}\n# scaffold-lint: public -- a test\napp.{$DOMAIN} {\n'; cat
    printf '}\n(inner) {\n\theader Cross-Origin-Opener-Policy same-origin\n}\n(w) {\n\theader {\n\t\t{blocks.match}\n\t}\n}\n')
}
opener_case site pass <<'EOF'
	# header Cross-Origin-Opener-Policy same-origin
	header Cross-Origin-Opener-Policy-Report-Only same-origin
	header Cross-Origin-Opener-Policy unsafe-none
	reverse_proxy app:8080 {
		import strip_public
		header_down Cross-Origin-Opener-Policy same-origin
	}
	handle_errors {
		header Cross-Origin-Opener-Policy unsafe-none
		respond "x"
	}
EOF
# A site of files with the header at its top: Caddy's 404 would carry it.
opener_case top fail <<'EOF'
	header Cross-Origin-Opener-Policy same-origin
	root * /srv
	file_server
EOF
opener_case top-block fail <<'EOF'
	header {
		X-Test a
		cross-origin-opener-policy "same-origin"
	}
EOF
opener_case top-default fail <<'EOF'
	header ?Cross-Origin-Opener-Policy same-origin
EOF
opener_case top-deferred fail <<'EOF'
	handle /x {
		header /x >Cross-Origin-Opener-Policy same-origin
	}
EOF
# The matcher of a header block names the header and sets nothing.
opener_case matcher pass <<'EOF'
	header {
		match {
			header Cross-Origin-Opener-Policy *-*
		}
		+Vary Sec-CH-UA
	}
	header {
		match header Cross-Origin-Opener-Policy *-*
		+Vary Sec-CH-UA
	}
EOF
opener_case matcher-and-value fail <<'EOF'
	header {
		match {
			header Cross-Origin-Opener-Policy *-*
		}
		Cross-Origin-Opener-Policy same-origin
	}
EOF
opener_case matcher-capital fail <<'EOF'
	header {
		Match {
			Cross-Origin-Opener-Policy same-origin
		}
	}
EOF
opener_case matcher-named-block fail <<'EOF'
	import w {
		match {
			Cross-Origin-Opener-Policy same-origin
		}
	}
EOF
opener_case top-snippet fail <<'EOF'
	import outer
EOF
opener_case error-proxy fail <<'EOF'
	handle_errors {
		reverse_proxy app:8080 {
			import strip_public
			header_down Cross-Origin-Opener-Policy same-origin
		}
	}
EOF
opener_case error-line fail <<'EOF'
	handle_errors 502 503 {
		header Cross-Origin-Opener-Policy same-origin
	}
EOF
opener_case error-block fail <<'EOF'
	handle_errors {
		handle /x {
			header {
				>"cross-origin-opener-policy" same-origin-allow-popups # unsafe-none
			}
		}
	}
EOF
opener_case error-replace fail <<'EOF'
	handle_errors {
		header Cross-Origin-Opener-Policy unsafe-none same-origin
	}
EOF
opener_case error-snippet fail <<'EOF'
	handle_errors {
		import outer
	}
EOF
opener_case intercept fail <<'EOF'
	intercept {
		@page status 200
		handle_response @page {
			header Cross-Origin-Opener-Policy same-origin
			respond "x"
		}
	}
EOF

echo
if [[ $failures -gt 0 ]]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "all renderer checks passed"
