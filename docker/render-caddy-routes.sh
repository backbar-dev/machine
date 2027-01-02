#!/usr/bin/env bash
# render-caddy-routes.sh -- render the committed Caddy bundle for this server repo.
#
# Emits these generated-but-committed artifacts under .generated/caddy/:
#
#   apps.caddy    -- all apps/*/*.caddy snippets concatenated (snippet definitions
#                    first, then site blocks with per-site defaults injected).
#                    Mounted read-only into the Caddy container, which must NOT
#                    mount the deploy repo: .env and backup secrets stay outside
#                    the reverse proxy's filesystem.
#   networks.yml  -- compose overlay wiring one private proxy network per enabled
#                    app (from the include list in docker-compose.yml): Caddy
#                    joins the <app>_proxy network of every app that has a
#                    snippet (an app with no site has none, so Caddy does not
#                    join its network), each app joins only its own. Apps never share a proxy network, so a compromised app
#                    cannot reach another app's backend or forge Remote-* headers.
#                    An app whose snippet carries "# scaffold-signed-identity
#                    -- <why>" is also given its gateway's signing-keys.pub,
#                    read-only at /etc/vps-auth/signing-keys.pub.
#   app-links.yml, app-links.tsv -- only when an app declares a link to
#                    another (render-app-links.py): one internal network for
#                    each linked pair, joined by the two web services alone.
#   site-gateways.tsv, demo-side.yml -- only while the inventory names a
#                    demonstration gateway: the gateway of each site, and the
#                    label of what belongs to that one (render-demo-side.py).
#   route-access.tsv -- each site's access rules, one "host<TAB>kind<TAB>value"
#                    line each: a roles row, "<app> <role>", for each role
#                    guard ("import role", an "import auth_gate_role" written
#                    out in a route, "import role_gate" or "import
#                    role_redir"; "import role_gate_person" adds a third
#                    word, "person"), and a public row with the marker's reason
#                    for a public site or for an open path beside a gate,
#                    declared with "# scaffold-lint: open-path -- <paths>:
#                    <why>", whose value is "<paths>: <why>". A copy
#                    declared in backbar.yaml gets the same rows: a roles row
#                    for each gate backbarproxy.py writes out, and a public
#                    row for its public routes and its webhooks. The auth
#                    service shows it as a "who can reach what" table.
#   app-roles.tsv -- the app-roles manifest (APP_ROLES_FILE) for every site
#                    guarded by a role guard, rendered by the sibling
#                    render-app-roles.sh, which describes the format and the
#                    markers it reads. Mounted read-only into the auth
#                    service at /etc/vps-auth/app-roles.tsv.
#   member-readers.tsv -- the groups each app may read from the gateway's
#                    members endpoint, one "app<TAB>group" line each, from the
#                    "# scaffold-members: <groups> -- <why>" markers in the
#                    enabled apps' snippets. Written even when no app reads
#                    members. Mounted read-only into the auth service at
#                    /etc/vps-auth/member-readers.tsv (MEMBER_READERS_FILE).
#
# A server may run a second gateway for a domain that is managed apart from
# the others: an app folder apps/auth-<name>/ whose snippet carries
#
#   # scaffold-gateway-domains: example.net
#
# Each site belongs to the gateway whose domain covers its host (the domain
# itself or a subdomain, the longest domain winning), and every other site,
# including one whose host is written with a placeholder such as {$DOMAIN},
# belongs to apps/auth. The renderer adds "vars scaffold_gateway
# <service>:8080" to every site block, and the guard snippets in
# apps/auth/auth.caddy ask {vars.scaffold_gateway}, so a guard always asks the
# gateway of its own site. A second gateway gets its own app-roles.tsv,
# member-readers.tsv and route-access.tsv under .generated/caddy/<service>/,
# holding only its own apps and sites, and its own members networks. The
# top-level route-access.tsv still lists every site. See docs/07-auth.md.
#
# Before it writes anything, the renderer refuses a compose service that sets
# RESTORE_GUARD_DIR without its own named *_guard volume there, or without
# read_only: true, read from `docker compose config`, which it needs only on a
# server whose apps mention the variable (check-restore-guard.py;
# docs/gateway-restores.md). The
# app-roles manifests carry "@contract N" when apps/auth/auth.caddy declares
# "# guard-contract: N" on its first line (render-app-roles.sh).
#
# A copy declared in backbar.yaml has its snippet, apps/<copy>/<copy>.caddy,
# written by render-backbar-compose.py (backbarproxy.py, A3 and A9), and
# carries that script's header on its first line. Its gates are written out
# from the checked backbar.yaml, so the guard checks below for a hand-written
# snippet do not apply to it; the bundle defines A9's cookie rename once for
# every such copy. Older snippets may carry "# scaffold-log-delete: <Header>"
# lines that leave named headers out of the access log. The "# scaffold-framable"
# line keeps the X-Frame-Options default off a copy that another copy may frame.
#
# All of them are derived purely from committed sources, so they are committed
# like lockfiles: run this after adding/changing apps and commit the result.
# CI fails if they drift (scripts/check-generated-sync.sh).
#
# Convention: an app's web-facing service must be named after its directory
# (apps/myapp/ -> service "myapp"); this script fails loudly otherwise.
set -euo pipefail

# The generated files are sorted, and the sort order must not depend on the
# machine that rendered them: a Mac's locale orders the access table
# differently from the CI runner's, and the drift check then fails. Render in
# the C collation everywhere.
export LC_ALL=C

# --without-compose leaves out the restore guard check, which runs Docker
# Compose. Only render-server.py passes it, for the scaffold update, whose
# result the server's CI renders again with the check.
with_compose=1
if [[ "${1:-}" == --without-compose ]]; then with_compose=0; shift; fi
repo_root="${1:-$(pwd)}"
out_dir="${2:-$repo_root/.generated/caddy}"
routes_file="$out_dir/apps.caddy"
networks_file="$out_dir/networks.yml"
access_file="$out_dir/route-access.tsv"
roles_file="$out_dir/app-roles.tsv"
members_file="$out_dir/member-readers.tsv"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The first line of a snippet that render-backbar-compose.py wrote.
backbar_header="# Generated by scaffold/scripts/server/render-backbar-compose.py from"
backbar_sites=0
snippets="$(mktemp)"
sites="$(mktemp)"
site_gateways="$(mktemp)"
all_roles="$(mktemp)"

cleanup() {
  rm -f "$snippets" "$sites" "$site_gateways" "$all_roles"
}
trap cleanup EXIT

# Every script that reads apps/ lists the same files: an app's folder and its
# snippets must be the real thing, not symbolic links. find, which lists the
# snippets, skips a link, while a glob follows it, so a linked snippet would be
# read for its markers and never checked. Any such entry is refused.
if [[ -d "$repo_root/apps" ]]; then
  not_regular="$({ find "$repo_root/apps" -mindepth 1 -maxdepth 1 -type l
                   find "$repo_root/apps" -mindepth 2 -maxdepth 2 -name '*.caddy' ! -type f; } | sort)"
  if [[ -n "$not_regular" ]]; then
    while IFS= read -r entry; do
      echo "ERROR: $entry: an app's folder and each of its .caddy snippets must be a regular folder or file, not a link" >&2
    done <<< "$not_regular"
    exit 1
  fi
fi

# The same holds at every other path this script reads or writes, from the
# folders apps and .generated down (render-links.py).
if ! python3 -I -B "$script_dir/../scripts/server/render-links.py" "$repo_root" "$out_dir"; then
  echo "ERROR: the check for links did not pass (above); nothing was rendered" >&2
  exit 1
fi

# --- the gateways' restore guards ---------------------------------------------
# RESTORE_GUARD_DIR without its own named volume would make every recreate
# look like a rebuild and sign everyone out (check-restore-guard.py says why).
# Checked before anything is written, so a refusal leaves the bundle as it was.
if [[ $with_compose -eq 1 ]] && ! python3 -I -B "$script_dir/check-restore-guard.py" "$repo_root"; then
  echo "ERROR: a gateway's restore guard is not mounted as it must be; nothing was rendered" >&2
  exit 1
fi

# --- routes on which nobody could sign in -------------------------------------
# From guard contract 6, a route file that looks for the older session cookie
# or keeps /_backbar from the gateway breaks sign-in, and every other check
# still passes (check-gateway-routes.py says why).
if ! python3 -I -B "$script_dir/check-gateway-routes.py" "$repo_root"; then
  echo "ERROR: the route files above do not work with this gateway; nothing was rendered. The steps are in scaffold/upgrading.d/2027-01-02-move-a-gateway-to-guard-contract-6-or-later.md" >&2
  exit 1
fi

mkdir -p "$out_dir"
: > "$snippets"
: > "$sites"
: > "$site_gateways"

# --- gateways: apps/auth, and any apps/auth-<name> that names its domains ------
# gateways holds the service names, apps/auth first. gateway_map holds
# "domain=service" pairs separated by ";", which the awk passes below read.
gateways=(auth)
gateway_map=""
gateway_bad=0
if [[ -d "$repo_root/apps" ]]; then
  while IFS= read -r snippet; do
    app_dir="$(basename "$(dirname "$snippet")")"
    lineno=0
    while IFS= read -r line || [[ -n "$line" ]]; do
      lineno=$((lineno + 1))
      [[ "$line" =~ ^[[:space:]]*#[[:space:]]*scaffold-gateway-domains: ]] || continue
      if [[ ! "$app_dir" =~ ^auth-[a-z0-9][a-z0-9-]*$ ]]; then
        echo "ERROR: $snippet:$lineno: only a second gateway, an app folder named auth-<name>, may carry a scaffold-gateway-domains marker; apps/auth serves every domain no other gateway names" >&2
        gateway_bad=1
        continue
      fi
      domains="${line#*scaffold-gateway-domains:}"
      read -r -a domain_list <<<"${domains//,/ }"
      if [[ ${#domain_list[@]} -eq 0 ]]; then
        echo "ERROR: $snippet:$lineno: the scaffold-gateway-domains marker names no domain" >&2
        gateway_bad=1
        continue
      fi
      for d in "${domain_list[@]}"; do
        if [[ ! "$d" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ ]]; then
          echo "ERROR: $snippet:$lineno: \"$d\" is not a domain (lower case, written out in full, with no placeholder)" >&2
          gateway_bad=1
        elif [[ ";$gateway_map" == *";$d="* ]]; then
          echo "ERROR: $snippet:$lineno: the domain $d is already claimed by another gateway" >&2
          gateway_bad=1
        else
          gateway_map+="$d=$app_dir;"
        fi
      done
      known=0
      for g in "${gateways[@]}"; do [[ "$g" == "$app_dir" ]] && known=1; done
      [[ $known -eq 1 ]] || gateways+=("$app_dir")
    done < "$snippet"
  done < <(find "$repo_root/apps" -mindepth 2 -maxdepth 2 -type f -name '*.caddy' | sort)
fi
if [[ $gateway_bad -ne 0 ]]; then
  exit 1
fi

# gateway_dir <service>: where that gateway's manifests are written.
gateway_dir() {
  if [[ "$1" == auth ]]; then printf '%s' "$out_dir"; else printf '%s/%s' "$out_dir" "$1"; fi
}

# The awk functions that place a site with its gateway. gw_site returns the
# service for a site address (one or more addresses separated by commas or
# spaces), or "" when its addresses belong to two gateways.
gateway_awk='
function gw_host(a,    h, best, bl, n, i, kv, d) {
  h = tolower(a)
  sub(/^[a-z][a-z0-9+.-]*:\/\//, "", h)
  sub(/\/.*$/, "", h)
  sub(/:[0-9]+$/, "", h)
  sub(/^\*\./, "", h)
  sub(/\.$/, "", h)
  if (h == "" || h ~ /[{}]/) { return gw_default }
  best = gw_default; bl = 0
  n = split(gw_map, gw_pairs, ";")
  for (i = 1; i <= n; i++) {
    if (gw_pairs[i] == "") { continue }
    split(gw_pairs[i], kv, "=")
    d = kv[1]
    if ((h == d || (length(h) > length(d) && substr(h, length(h) - length(d)) == "." d)) && length(d) > bl) {
      best = kv[2]; bl = length(d)
    }
  }
  return best
}
function gw_site(addr,    n, i, g, first) {
  n = split(addr, gw_addrs, /[[:space:],]+/)
  first = ""
  for (i = 1; i <= n; i++) {
    if (gw_addrs[i] == "") { continue }
    g = gw_host(gw_addrs[i])
    if (first == "") { first = g } else if (g != first) { return "" }
  }
  return (first == "") ? gw_default : first
}
# gw_upstream: whether a reverse_proxy line goes to a gateway, which is the
# one upstream that must see the session cookie.
function gw_upstream(line,    n, i) {
  if (line ~ /\{(http\.)?vars\.scaffold_gateway\}/) { return 1 }
  n = split(gw_services, gw_svc, " ")
  for (i = 1; i <= n; i++) {
    if (index(line, " " gw_svc[i] ":8080") > 0) { return 1 }
  }
  return 0
}
# gw_own_sites: fills gw_own with the first line of each site of a gateway
# itself: a site in its folder that is a sign-in host, auth.<domain>, or that
# passes requests to a gateway.
function gw_own_sites(file, dir,    l, n, at, open) {
  if (dir !~ /^auth(-[a-z0-9][a-z0-9-]*)?$/) { return }
  while ((getline l < file) > 0) {
    n++
    if (l ~ /^[[:space:]]*#/) { continue }
    if (!open && l ~ /^[^[:space:](].*\{[[:space:]]*$/) {
      at = n
      if (tolower(l) ~ /^(https?:\/\/)?auth\./) { gw_own[at] = 1 }
    }
    if (open && l ~ /^[[:space:]]*reverse_proxy[[:space:]]/ && gw_upstream(l)) { gw_own[at] = 1 }
    open += gsub(/\{/, "{", l) - gsub(/\}/, "}", l)
  }
  close(file)
}
'

gateway_files=()
for g in "${gateways[@]}"; do
  [[ "$g" == auth ]] && continue
  gateway_files+=("$(gateway_dir "$g")/app-roles.tsv" "$(gateway_dir "$g")/member-readers.tsv" "$(gateway_dir "$g")/route-access.tsv")
done
for f in "$routes_file" "$networks_file" "$access_file" "$roles_file" "$members_file" ${gateway_files[@]+"${gateway_files[@]}"}; do
  if [[ -d "$f" ]]; then
    echo "ERROR: $f is a directory (docker compose was started before the bundle" >&2
    echo "was rendered, so Docker created the bind-mount source as a directory)." >&2
    echo "Remove it and re-run: rm -rf '$f'" >&2
    exit 1
  fi
done

# --- enabled apps: the include list in docker-compose.yml ---------------------
# Enabled apps are the uncommented `- apps/<name>/docker-compose.yml` lines in
# the root docker-compose.yml include list — the same single opt-in point that
# controls which apps run.
enabled_apps=()
if [[ -f "$repo_root/docker-compose.yml" ]]; then
  while IFS= read -r app; do
    enabled_apps+=("$app")
  done < <(grep -E '^[[:space:]]*-[[:space:]]+apps/[^/]+/docker-compose\.yml[[:space:]]*$' \
             "$repo_root/docker-compose.yml" \
           | sed -E 's|.*apps/([^/]+)/docker-compose\.yml.*|\1|')
fi

# The demonstration gateway that the inventory names, or nothing. Whether the
# declaration counts is for scripts/server/demogateway.py to say.
demo_gateway="$(sed -nE "s/^[[:space:]]*provision_demo_gateway[[:space:]]*:[[:space:]]*[\"']?(auth-[a-z0-9-]+).*/\1/p" \
  "$repo_root/ansible/inventory.yml" 2>/dev/null | head -n1 || true)"

is_enabled() {
  local a
  for a in "${enabled_apps[@]+"${enabled_apps[@]}"}"; do [[ "$a" == "$1" ]] && return 0; done
  return 1
}

# A gateway that is off serves no site of its own. Its snippet file still
# carries the guard catalogue every other app imports, so it cannot be
# renamed away as an app's .caddy.disabled can; its snippet definitions are
# kept, and its site blocks are checked as usual but left out of apps.caddy
# and route-access.tsv. Otherwise Caddy would ask for a certificate for
# auth.{$DOMAIN} and answer it with a 502, and the deploy probes, which
# check every site in route-access.tsv, would fail the first deploy of a
# server that has no email service and so runs without a gateway.
# gateway_off <app folder>: true for a gateway folder not enabled in
# docker-compose.yml.
gateway_off() {
  [[ "$1" =~ ^auth(-[a-z0-9][a-z0-9-]*)?$ ]] && ! is_enabled "$1"
}

# --- apps.caddy: concatenate route snippets, definitions before site blocks ---
if [[ -d "$repo_root/apps" ]]; then
  while IFS= read -r snippet; do
    snippet_app="$(basename "$(dirname "$snippet")")"
    site_target="$sites"
    if gateway_off "$snippet_app"; then site_target=/dev/null; fi
    # A copy declared in backbar.yaml has its snippet written by
    # render-backbar-compose.py (backbarproxy.py), with its gates written out
    # in a route as A9 says, so the checks below for a hand-written snippet's
    # guards do not apply to it. Its access is that of its backbar.yaml, which
    # check-backbar.py checks, and server CI refuses a snippet that differs
    # from a fresh render (render-backbar-compose.py --check). The header
    # alone does not make a snippet generated: the folder must hold the
    # backbar.yaml it was written from.
    # A copy's folder holds one snippet, <copy>.caddy, the one the script
    # writes: any other .caddy file there is refused, so a second file cannot
    # borrow the header to skip the guard checks.
    backbar_copy=0
    first_line=""
    IFS= read -r first_line < "$snippet" || true
    if [[ -f "$(dirname "$snippet")/backbar.yaml" ]]; then
      if [[ "$(basename "$snippet")" != "$snippet_app.caddy" ]]; then
        echo "ERROR: $snippet: apps/$snippet_app is declared in backbar.yaml, so its only snippet is $snippet_app.caddy, which render-backbar-compose.py writes; remove this file" >&2
        exit 1
      fi
      if [[ "$first_line" != "$backbar_header" ]]; then
        echo "ERROR: $snippet: apps/$snippet_app is declared in backbar.yaml, so this snippet must be the one render-backbar-compose.py writes; run it and commit the result" >&2
        exit 1
      fi
      backbar_copy=1
      backbar_sites=1
    elif [[ "$first_line" == "$backbar_header" ]]; then
      echo "ERROR: $snippet: the snippet says it was written from backbar.yaml, and apps/$snippet_app has no backbar.yaml" >&2
      exit 1
    fi
    awk -v snip="$snippets" -v site="$site_target" -v gw_map="$gateway_map" -v gw_default=auth \
        -v backbar_copy="$backbar_copy" \
        -v gw_services="${gateways[*]}" -v gw_out="$site_gateways" -v app_dir="$snippet_app" -v demo_gw="$demo_gateway" "$gateway_awk"'
      FNR == 1 { gw_own_sites(FILENAME, app_dir) }
      {
        line = $0
        trimmed = line
        opens = gsub(/\{/, "{", line)
        closes = gsub(/\}/, "}", line)
        sub(/^[[:space:]]*/, "", trimmed)

        # A brace inside a comment is still counted below and would fold one
        # block into the next: fail the render instead of mis-wiring a route.
        if (substr(trimmed, 1, 1) == "#" && line ~ /[{}]/) {
          printf "ERROR: %s:%d: brace inside a comment (the renderer counts braces)\n", FILENAME, FNR > "/dev/stderr"
          bad = 1
        }

        # The renderer alone sets the gateway a site asks. A snippet may read
        # {vars.scaffold_gateway}, but a line that sets it would send the
        # guards of its site to another gateway.
        if (substr(trimmed, 1, 1) != "#") {
          gw_probe = trimmed
          gsub(/\{(http\.)?vars\.scaffold_gateway\}/, "", gw_probe)
          if (gw_probe ~ /scaffold_gateway/) {
            printf "ERROR: %s:%d: a snippet may not set scaffold_gateway; the renderer sets it on every site from the gateways and their domains\n", FILENAME, FNR > "/dev/stderr"
            bad = 1
          }
        }

        if (depth == 0 && target == "") {
          target = (substr(trimmed, 1, 1) == "(") ? snip : site
        }

        # The older guards are gone: the gateway decides by app role alone, so
        # an import of protected*, auth_gate and its variants, or a *_gate or
        # *_redir form other than role_gate and role_redir fails the render,
        # with the snippet named, wherever it is written.
        if (substr(trimmed, 1, 1) != "#" && match(trimmed, /^import[[:space:]]+[A-Za-z0-9_-]+/)) {
          imported = substr(trimmed, 1, RLENGTH); sub(/^import[[:space:]]+/, "", imported)
          if (imported ~ /^protected/ || imported ~ /^auth_gate(_labeled|_alt|_common)?$/ || (imported ~ /_(gate|redir)$/ && imported !~ /^role_(gate|gate_person|redir)$/)) {
            printf "ERROR: %s:%d: import %s is an older guard, which the gateway no longer accepts; guard the site by app role with import role, role_gate, role_gate_person or role_redir\n", FILENAME, FNR, imported > "/dev/stderr"
            bad = 1
          }
        }

        # Every site must declare who may reach it: import one of the role
        # guards (role, role_gate, role_redir, or auth_gate_role written out in
        # a route) or forward_auth somewhere in the block, or carry the marker
        #   # scaffold-lint: public -- <why this site is open to everyone>
        # on a comment line just above the site address or inside the block.
        # A site with neither fails the render, so a forgotten gate on a new
        # app cannot reach a deployment unnoticed.
        if (depth == 0) {
          if (substr(trimmed, 1, 1) == "#") {
            if (trimmed ~ /scaffold-lint: public/) { pending_public = 1 }
            # Keep honoring access log exclusions in older generated snippets.
            if (backbar_copy && trimmed ~ /^#[[:space:]]*scaffold-log-delete:[[:space:]]*[A-Za-z][A-Za-z0-9-]*[[:space:]]*$/) {
              hdr = trimmed; sub(/^#[[:space:]]*scaffold-log-delete:[[:space:]]*/, "", hdr); sub(/[[:space:]]*$/, "", hdr)
              log_delete[++nlog_delete] = hdr
            }
            # A copy that lets another copy frame it (A2.5): frame-ancestors
            # alone decides, so the site gets no X-Frame-Options default.
            if (backbar_copy && trimmed ~ /^#[[:space:]]*scaffold-framable[[:space:]]*$/) { framable = 1 }
            if (trimmed ~ /scaffold-lint: open-path/) {
              printf "ERROR: %s:%d: an open-path marker belongs inside a site block, inside or just above the handle it describes\n", FILENAME, FNR > "/dev/stderr"
              bad = 1
            }
          } else if (trimmed != "" && !(line ~ /\{[[:space:]]*$/ && substr(trimmed, 1, 1) != "(")) {
            pending_public = 0
          }
        }
        if (depth == 0 && target == site && line ~ /\{[[:space:]]*$/ && substr(trimmed, 1, 1) != "(") {
          in_site = 1; site_line = FNR; site_addr = trimmed; sub(/[[:space:]]*\{[[:space:]]*$/, "", site_addr)
          site_declared = pending_public || backbar_copy; site_guarded = 0; pending_public = 0
          site_gw = gw_site(site_addr)
          if (site_gw == "") {
            printf "ERROR: %s:%d: site %s names hosts of two gateways; give each gateway its own site block\n", FILENAME, FNR, site_addr > "/dev/stderr"
            bad = 1; site_gw = gw_default
          }
          printf "site\t%s\t%s\t%s:%d\t%s\n", site_gw, app_dir, FILENAME, FNR, site_addr >> gw_out
        } else if (in_site && depth > 0) {
          if (trimmed ~ /^import (role(_gate|_gate_person|_redir)?|auth_gate_role)[[:space:]]/ || trimmed ~ /^forward_auth([[:space:]]|$)/) { site_guarded = 1 }
          if (backbar_copy && trimmed ~ /^header_up X-Auth-Role "/) { site_guarded = 1 }
          if (substr(trimmed, 1, 1) == "#" && trimmed ~ /scaffold-lint: public/) { site_declared = 1 }
        }

        # Open paths beside a gate. In a site that has a guard, every handle,
        # handle_path or route block that serves something itself (a
        # reverse_proxy, file_server or respond line) must be guarded, by a
        # guard import or forward_auth inside it, in a route block nested in
        # it, or in an enclosing block, or it must carry the marker
        #   # scaffold-lint: open-path -- <paths>: <why these paths are open>
        # inside the block or on the comment line just above it (a named
        # matcher may sit between). route-access.tsv lists the marker as a
        # public row, so the "who can reach what" table shows the open paths
        # of a gated site and not only its gate. A comment line never counts
        # as code, and a handle_errors block is not a door. The check is
        # settled when the site block closes, once it is known whether the
        # site has a guard at all; a site with no guard is covered by the
        # public marker above. The site block itself is the outermost frame:
        # a reverse_proxy, file_server or respond written at the top level of the
        # site, beside a guard that sits only inside a handle, answers every
        # path that handle does not match, so it needs a guard or a marker at
        # the top level just as a handle would.
        # An import counts as serving too, because a snippet can wrap a
        # reverse_proxy: only the role guards, the strip snippets,
        # error_pages (a handle_errors block) and the header snippets of the static
        # sites (static_site_headers, static_page_csp: header lines only)
        # are known to serve nothing.
        #
        # A gate written out by hand, import auth_gate_role, must sit in a
        # route block after import strip_client_identity in that same block,
        # so the Remote-* headers a client sends are deleted before the gate
        # copies in the values the gateway returns.
        if (in_site && depth > 0) {
          if (substr(trimmed, 1, 1) == "#") {
            if (trimmed ~ /scaffold-lint: open-path/) {
              marker_text = trimmed; sub(/.*scaffold-lint: open-path[[:space:]]*(--)?[[:space:]]*/, "", marker_text)
              if (marker_text !~ /^[^:]+:[[:space:]]*[^[:space:]]/) {
                printf "ERROR: %s:%d: the marker must read \"# scaffold-lint: open-path -- <paths>: <reason>\"\n", FILENAME, FNR > "/dev/stderr"
                bad = 1
              }
              pending_open = 1; site_declared = 1
            }
          } else if (trimmed ~ /^(handle|handle_path|route|handle_errors)([[:space:]]|\{)/ && line ~ /\{[[:space:]]*$/) {
            nframes++
            frame_depth[nframes] = depth; frame_line[nframes] = FNR
            frame_route[nframes] = (trimmed ~ /^route/)
            frame_code[nframes] = 0; frame_guard[nframes] = 0; frame_fwd[nframes] = 0; frame_sci[nframes] = 0
            frame_marker[nframes] = pending_open; pending_open = 0
            frame_exempt[nframes] = backbar_copy || (trimmed ~ /^handle_errors/) || (nframes > 1 && frame_exempt[nframes - 1])
          } else if (trimmed != "" && substr(trimmed, 1, 1) != "@") {
            if (pending_open) {
              if (nframes > 0) { frame_marker[nframes] = 1 } else { top_marker = 1 }
              pending_open = 0
            }
            serves = (trimmed ~ /^(reverse_proxy|file_server|respond)([[:space:]]|\{|$)/) || (trimmed ~ /^import[[:space:]]/ && trimmed !~ /^import[[:space:]]+(role|role_gate|role_gate_person|role_redir|auth_gate_role|strip_client_identity|strip_public|strip_auth_cookie|error_pages|static_site_headers|static_page_csp)([[:space:]]|$)/)
            if (trimmed ~ /^import[[:space:]]+strip_client_identity([[:space:]]|$)/ && nframes > 0) { frame_sci[nframes] = 1 }
            if (trimmed ~ /^import[[:space:]]+auth_gate_role([[:space:]]|$)/ && (nframes == 0 || !frame_route[nframes] || !frame_sci[nframes])) {
              printf "ERROR: %s:%d: import auth_gate_role must sit in a route block after import strip_client_identity in that same block, so the Remote-* headers a client sends are deleted before the gate runs\n", FILENAME, FNR > "/dev/stderr"
              bad = 1
            }
            if (nframes > 0) {
              if (serves) { frame_code[nframes] = 1 }
              if (trimmed ~ /^import (role(_gate|_gate_person|_redir)?|auth_gate_role)[[:space:]]/ || trimmed ~ /^forward_auth([[:space:]]|$)/) { frame_guard[nframes] = 1 }
              if (trimmed ~ /^forward_auth([[:space:]]|$)/) { frame_fwd[nframes] = 1 }
            } else if (depth == 1) {
              if (serves && !top_code && !backbar_copy) { top_code = 1; top_code_line = FNR }
              if (trimmed ~ /^import (role(_gate|_gate_person|_redir)?|auth_gate_role)[[:space:]]/ || trimmed ~ /^forward_auth([[:space:]]|$)/) { top_guard = 1 }
            }
          }
        }

        # Every app upstream in a site block must drop the gateway session
        # cookie (import strip_auth_cookie; on a public route import
        # strip_public, which also drops client-sent Remote-* headers; or an
        # equivalent header_up Cookie rewrite): the cookie is scoped to the
        # whole domain and is a live
        # estate-wide bearer credential no app needs. The guards do this
        # already; this catches hand-written reverse_proxy lines. The auth
        # service itself (auth:8080) is the one upstream that must see it. A
        # deliberate exception is declared on the preceding line with
        #   # scaffold-lint: allow-session-cookie
        if (target == site && depth > 0 && trimmed ~ /^reverse_proxy([[:space:]]|$)/ && trimmed !~ /auth:8080/ && !gw_upstream(trimmed)) {
          if (prev_trimmed ~ /scaffold-lint: allow-session-cookie/) {
            # explicit opt-out
          } else if (line ~ /\{[[:space:]]*$/) {
            in_proxy = 1; proxy_depth = depth; proxy_line = FNR; seen_strip = 0
          } else {
            printf "ERROR: %s:%d: reverse_proxy without a block; use a block with import strip_auth_cookie so the gateway session cookie never reaches the app\n", FILENAME, FNR > "/dev/stderr"
            bad = 1
          }
        } else if (in_proxy && (trimmed ~ /^import strip_auth_cookie/ || trimmed ~ /^import strip_public/ || trimmed ~ /^header_up Cookie/)) {
          seen_strip = 1
        }

        print $0 >> target

        if (depth == 0 && target == site && line ~ /\{[[:space:]]*$/ && substr(trimmed, 1, 1) != "(") {
          print "    encode zstd gzip" >> target
          # The gateway this site asks: the guard snippets in
          # apps/auth/auth.caddy send their check to {vars.scaffold_gateway}.
          print "    vars scaffold_gateway " site_gw ":8080" >> target
          if (demo_gw != "" && site_gw == demo_gw) { print "    import demonstration_updating" >> target }
          # Which Cross-Origin-Opener-Policy a page keeps: in a browser built
          # on Chromium, which names its engine in Sec-CH-UA, the one its app
          # sends, and in every other browser the default. The lines hold for
          # the whole site, a public or a static one included. They come before
          # every other header line, because Caddy lets the first deferred one
          # decide. Vary goes only on an answer that has the policy: on every
          # answer, it would keep the service worker of a static site from
          # finding, and so from deleting, the pages that it saved.
          # The sites of a gateway itself are left out: their pages name no
          # such policy.
          if (!(FNR in gw_own)) {
            print "    @scaffold_opener_default not header_regexp Sec-CH-UA \"\\\"Chromium\\\";v=\\\"\"" >> target
            print "    header {" >> target
            print "        match {" >> target
            print "            header Cross-Origin-Opener-Policy *-*" >> target
            print "        }" >> target
            print "        +Vary Sec-CH-UA" >> target
            print "    }" >> target
            print "    header @scaffold_opener_default Cross-Origin-Opener-Policy unsafe-none" >> target
            print "    header @scaffold_opener_default {" >> target
            print "        Cross-Origin-Opener-Policy unsafe-none" >> target
            print "        defer" >> target
            print "    }" >> target
          }
          # Bearer tokens in URLs stay out of the access log. A magic link, an
          # unsubscribe link, a guest pass: any run of 16+ URL-safe base64
          # characters standing as a whole path segment or a query value is
          # replaced, in the request line, in the two headers that carry the
          # referring page (Referer, and Hx-Current-Url from htmx) and in the
          # Location header of a redirect, which carries the gated URL a
          # signed-out person asked for and, after sign-in, where they were
          # sent. A Refresh header may carry such an address too. A token that
          # carries a file extension (a per-user calendar feed, a signed file
          # URL) is caught by the second alternative, which asks for 32+
          # characters so ordinary long file names stay readable.
          # The delimiters are accepted percent-encoded as well (%2F %3D before,
          # %2F %3F %26 after), because the login redirect carries the asked-for
          # URL encoded inside its rd= value. Fingerprinted asset names have a
          # dot before the hash, short parameters are short, so neither
          # matches. The same filter is on the default logger (run-caddy.sh),
          # which the request dumps in the error log go through; the offline
          # test in docker/tests/test-render-caddy-routes.sh keeps the two
          # identical and checks the token shapes above.
          # The access log rolls at 50 MiB, keeps 20 rolled files for at
          # most 90 days, and does not compress a rolled file. Caddy gzips a
          # rolled file inside the request path, and a load test found that
          # gzipping 20 MiB every 30 to 40 seconds stalled requests for up to
          # a second; the hourly log export compresses what it ships. The
          # worst case on disk is 21 files of 50 MiB, about 1 GiB. The hourly
          # log export reads every file written since its last run, so it
          # ships every entry while the log grows by less than about 1 GiB an
          # hour (docs/08, "Caddy access log").
          print "    log {" >> target
          print "        output file /var/log/caddy/access.log {" >> target
          print "            roll_size 50MiB" >> target
          print "            roll_keep 20" >> target
          print "            roll_keep_for 2160h" >> target
          print "            roll_compression none" >> target
          print "        }" >> target
          print "        format filter {" >> target
          print "            wrap json" >> target
          print "            fields {" >> target
          for (k = 1; k <= nlog_delete; k++) { print "                request>headers>" log_delete[k] " delete" >> target }
          nlog_delete = 0
          print "                request>uri regexp ([/=]|%2[Ff]|%3[Dd])(?:[A-Za-z0-9_-]{16,}([/?&]|%2[Ff]|%3[Ff]|%26|$)|[A-Za-z0-9_-]{32,}(\\.[A-Za-z0-9]{1,8}(?:[/?&]|%2[Ff]|%3[Ff]|%26|$))) ${1}REDACTED${2}${3}" >> target
          print "                request>headers>Referer regexp ([/=]|%2[Ff]|%3[Dd])(?:[A-Za-z0-9_-]{16,}([/?&]|%2[Ff]|%3[Ff]|%26|$)|[A-Za-z0-9_-]{32,}(\\.[A-Za-z0-9]{1,8}(?:[/?&]|%2[Ff]|%3[Ff]|%26|$))) ${1}REDACTED${2}${3}" >> target
          print "                request>headers>Hx-Current-Url regexp ([/=]|%2[Ff]|%3[Dd])(?:[A-Za-z0-9_-]{16,}([/?&]|%2[Ff]|%3[Ff]|%26|$)|[A-Za-z0-9_-]{32,}(\\.[A-Za-z0-9]{1,8}(?:[/?&]|%2[Ff]|%3[Ff]|%26|$))) ${1}REDACTED${2}${3}" >> target
          print "                resp_headers>Location regexp ([/=]|%2[Ff]|%3[Dd])(?:[A-Za-z0-9_-]{16,}([/?&]|%2[Ff]|%3[Ff]|%26|$)|[A-Za-z0-9_-]{32,}(\\.[A-Za-z0-9]{1,8}(?:[/?&]|%2[Ff]|%3[Ff]|%26|$))) ${1}REDACTED${2}${3}" >> target
          print "                resp_headers>Refresh regexp ([/=]|%2[Ff]|%3[Dd])(?:[A-Za-z0-9_-]{16,}([/?&]|%2[Ff]|%3[Ff]|%26|$)|[A-Za-z0-9_-]{32,}(\\.[A-Za-z0-9]{1,8}(?:[/?&]|%2[Ff]|%3[Ff]|%26|$))) ${1}REDACTED${2}${3}" >> target
          print "            }" >> target
          print "        }" >> target
          print "    }" >> target
          # Access-log user attribution: forward_auth injects Remote-User on
          # protected routes; recording it gives a per-user access trail that
          # ships to the tamper-evident log bucket. Empty on public routes.
          print "    log_append user {http.request.header.Remote-User}" >> target
          # Security-header baseline for every site. ?-prefix sets a header
          # only when the app did not set its own, so apps can override. One
          # directive per header: inside a single header block Caddy folds the
          # four ?-conditions into one handler that fires only when ALL four
          # are absent, so an app setting one of them (Authelia, fellows) lost
          # the other three, HSTS included.
          print "    header ?Strict-Transport-Security \"max-age=31536000; includeSubDomains\"" >> target
          print "    header ?X-Content-Type-Options nosniff" >> target
          print "    header ?Referrer-Policy strict-origin-when-cross-origin" >> target
          if (!framable) { print "    header ?X-Frame-Options DENY" >> target }
          framable = 0
          # Static-asset caching. A *fingerprinted* asset URL changes whenever
          # its bytes change, so the browser may cache it forever and never
          # revalidate -- no round-trip, and on a gated app no repeat hit on the
          # forward_auth check (a warm asset never touches the network at all).
          # Two fingerprint conventions are honoured so any app can opt in with
          # whatever its stack already emits:
          #   * content hash in the filename -- app.9f3a1c2b.css
          #     (Vite / webpack / Django ManifestStaticFilesStorage, WhiteNoise),
          #     or a Hugo processed-image name -- photo_hu_9f3a1c2b4d5e6f70.webp
          #     (the hash covers the source bytes and the processing options)
          #   * a ?v= build tag -- coffee.css?v=9f3a1c2b (hand-rolled busting)
          # Both are scoped to static file extensions, so a *document* URL that
          # happens to carry ?v= is never frozen. "private" (not "public") keeps
          # gated assets out of any shared/CDN cache -- they stay per-browser.
          # ?-prefix defers to an app that sets its own Cache-Control. An app
          # that serves un-fingerprinted assets matches neither rule and keeps
          # its existing ETag revalidation, so this is a no-op until adopted.
          print "    @scaffold_static_hashed path_regexp (?:\\.[0-9a-f]{8,}|_hu_[0-9a-f]{12,16})\\.(?:css|js|mjs|woff2?|ttf|otf|svg|png|jpe?g|webp|avif|gif|ico)$" >> target
          print "    header @scaffold_static_hashed ?Cache-Control \"private, max-age=31536000, immutable\"" >> target
          print "    @scaffold_static_versioned {" >> target
          print "        query v=*" >> target
          print "        path *.css *.js *.mjs *.woff *.woff2 *.ttf *.otf *.svg *.png *.jpg *.jpeg *.webp *.avif *.gif *.ico" >> target
          print "    }" >> target
          print "    header @scaffold_static_versioned ?Cache-Control \"private, max-age=31536000, immutable\"" >> target
        }

        depth += opens - closes
        if (in_proxy && depth <= proxy_depth) {
          if (!seen_strip) {
            printf "ERROR: %s:%d: reverse_proxy block lacks import strip_auth_cookie (gateway session cookie would reach the app)\n", FILENAME, proxy_line > "/dev/stderr"
            bad = 1
          }
          in_proxy = 0
        }
        while (nframes > 0 && depth <= frame_depth[nframes]) {
          covered = frame_guard[nframes] || frame_marker[nframes] || frame_exempt[nframes]
          # An enclosing marker covers the block. An enclosing guard covers
          # it only where Caddy runs the guard first: inside a route block,
          # which keeps the written order, or where the block on the way down
          # is itself a route, or where the guard is a forward_auth, which
          # Caddy sorts ahead of handle. Elsewhere Caddy sorts a nested handle
          # or handle_path ahead of the guard (the route a guard snippet
          # expands to, or the reverse_proxy of auth_gate_role), so it would answer
          # before the guard runs.
          for (k = nframes - 1; k >= 1 && !covered; k--) {
            if (frame_marker[k] || (frame_guard[k] && (frame_route[k] || frame_route[k + 1] || frame_fwd[k]))) { covered = 1 }
          }
          if (frame_code[nframes] && !covered) { nopen++; open_line[nopen] = frame_line[nframes] }
          # A route block runs its directives and falls through, so a guard
          # inside it also guards what follows in the enclosing block. A
          # handle block answers only the requests it matched, so its guard
          # says nothing about its siblings. A route block at the top level of
          # the site guards the top level the same way.
          if (nframes > 1 && frame_route[nframes] && frame_guard[nframes]) { frame_guard[nframes - 1] = 1 }
          if (nframes == 1 && frame_route[1] && frame_guard[1]) { top_guard = 1 }
          nframes--
        }
        if (depth == 0 && in_site && FNR != site_line) {
          if (!site_guarded && !site_declared) {
            printf "ERROR: %s:%d: site %s declares no access: import a gateway guard, or mark it public with a comment \"# scaffold-lint: public -- <reason>\"\n", FILENAME, site_line, site_addr > "/dev/stderr"
            bad = 1
          }
          if (site_guarded) {
            printf "guarded\t%s\t%s\t%s:%d\t%s\n", site_gw, app_dir, FILENAME, site_line, site_addr >> gw_out
            for (k = 1; k <= nopen; k++) {
              printf "ERROR: %s:%d: site %s has a gate, but this block serves without one: import a gateway guard, or declare the open path with a comment \"# scaffold-lint: open-path -- <paths>: <reason>\" so route-access.tsv lists it\n", FILENAME, open_line[k], site_addr > "/dev/stderr"
              bad = 1
            }
            if (top_code && !top_guard && !top_marker) {
              printf "ERROR: %s:%d: site %s has a gate, but this block serves without one: this directive at the top level of the site answers every path the guarded handle does not match; import a gateway guard beside it, or declare the open paths with a comment \"# scaffold-lint: open-path -- <paths>: <reason>\" so route-access.tsv lists them\n", FILENAME, top_code_line, site_addr > "/dev/stderr"
              bad = 1
            }
          }
          nopen = 0; nframes = 0; pending_open = 0
          top_code = 0; top_code_line = 0; top_guard = 0; top_marker = 0
          in_site = 0
        }
        if (depth == 0) { target = "" }
        prev_trimmed = trimmed
      }
      END {
        if (depth != 0) {
          printf "ERROR: %s: unbalanced braces (depth %d at end of file)\n", FILENAME, depth > "/dev/stderr"
          bad = 1
        }
        if (bad) { exit 1 }
      }
    ' "$snippet"
    printf '\n' >> "$snippets"
    printf '\n' >> "$sites"
  done < <(find "$repo_root/apps" -mindepth 2 -maxdepth 2 -type f -name '*.caddy' | sort)
fi

# --- a site that sets Cross-Origin-Opener-Policy itself -----------------------
# The lines written above decide the header for every site. A header line of the
# site would decide it instead in the answers that Caddy writes after an error,
# such as the 404 of file_server. So no site may hold one with another value than
# unsafe-none, itself or through a snippet. A header_down line in a proxy names
# what the app sends, as the app could itself, and is refused only inside
# handle_errors and intercept, which the lines above do not reach. One exact line
# may name the header: the matcher "header Cross-Origin-Opener-Policy *-*", which
# asks whether an answer has it. The files are read twice, since a snippet may be
# defined after its use.
caddy_files=()
if [[ -d "$repo_root/apps" ]]; then
  while IFS= read -r snippet; do caddy_files+=("$snippet"); done \
    < <(find "$repo_root/apps" -mindepth 2 -maxdepth 2 -type f -name '*.caddy' | sort)
fi
if [[ ${#caddy_files[@]} -gt 0 ]]; then
  awk '
    FNR == 1 { depth = 0; inside = 0; name = ""; if (seen[FILENAME]++) { second = 1 } }
    second && !closed {
      closed = 1
      do {
        more = 0
        for (k in uses) {
          split(k, u, SUBSEP)
          if ((u[2] in names) && !(u[1] in names)) { names[u[1]] = 1; more = 1 }
          if ((u[2] in downs) && !(u[1] in downs)) { downs[u[1]] = 1; more = 1 }
        }
      } while (more)
    }
    {
      line = tolower($0)
      if (line ~ /^[[:space:]]*#/) { next }
      gsub(/["`]/, "", line); sub(/[[:space:]]+#.*$/, "", line); sub(/^[[:space:]]+/, "", line); sub(/[[:space:]]+$/, "", line)
      opens = gsub(/\{/, "{", line); closes = gsub(/\}/, "}", line)
      if (depth == 0) { name = ""; if (line ~ /^\([^)]*\)/) { name = line; sub(/^\(/, "", name); sub(/\).*/, "", name) } }
      used = ""
      if (line ~ /^import[[:space:]]/) { split(line, w, /[[:space:]]+/); used = w[2] }
      sets = line ~ /cross-origin-opener-policy([^a-z-]|$)/ && line !~ /cross-origin-opener-policy[[:space:]]+unsafe-none$/
      if (line ~ /^(match[[:space:]]+)?header[[:space:]]+cross-origin-opener-policy[[:space:]]+\*-\*$/) { sets = 0 }
      down = line ~ /^header_down[[:space:]]/
      if (!second && name != "") {
        if (sets && !down) { names[name] = 1 }
        if (sets && down) { downs[name] = 1 }
        if (used != "") { uses[name, used] = 1 }
      }
      if (!inside && line ~ /^(handle_errors|intercept)([[:space:]{]|$)/ && opens > closes) { inside = depth + 1 }
      if (second && ((name == "" && ((sets && !down) || (used in names))) || (inside && (sets || (used in names) || (used in downs))))) {
        printf "ERROR: %s:%d: remove Cross-Origin-Opener-Policy from this line, or from the snippet it imports, because the renderer writes that header for every site and an app may send its own value\n", FILENAME, FNR > "/dev/stderr"
        bad = 1
      }
      depth += opens - closes
      if (inside && depth < inside) { inside = 0 }
    }
    END { if (bad) { exit 1 } }
  ' "${caddy_files[@]}" "${caddy_files[@]}"
fi

# --- enabled apps: checked against their compose files ------------------------
# Match the service key's quoting in the network overlay, including names like "null".
service_keys=()
for app in "${enabled_apps[@]+"${enabled_apps[@]}"}"; do
  compose_file="$repo_root/apps/$app/docker-compose.yml"
  if [[ ! -f "$compose_file" ]]; then
    echo "ERROR: docker-compose.yml includes apps/$app/docker-compose.yml but it does not exist" >&2
    exit 1
  fi
  if grep -Eq "^  ${app}:[[:space:]]*$" "$compose_file"; then
    service_keys+=("$app")
  elif grep -Eq "^  (\"${app}\"|'${app}'):[[:space:]]*$" "$compose_file"; then
    service_keys+=("\"$app\"")
  else
    echo "ERROR: apps/$app/docker-compose.yml has no service named '$app'." >&2
    echo "The web-facing service must be named after the app directory so the" >&2
    echo "scaffold can attach it to its private proxy network." >&2
    exit 1
  fi
done

# --- the gateways the guards need ---------------------------------------------
# app_gateway <app folder>: the gateway of the app's sites, or "" when its
# sites belong to two gateways. An app with no site belongs to apps/auth.
app_gateway() {
  local found
  found="$(awk -F'\t' -v a="$1" '$1 == "site" && $3 == a { print $2 }' "$site_gateways" | sort -u)"
  case "$(printf '%s' "$found" | grep -c .)" in
    0) printf 'auth' ;;
    1) printf '%s' "$found" ;;
    *) printf '' ;;
  esac
}
second_gateway_enabled=0
for g in "${gateways[@]}"; do
  [[ "$g" == auth ]] && continue
  if is_enabled "$g"; then second_gateway_enabled=1; fi
done
# A guarded site whose second gateway is not running would refuse everyone;
# say so at render time instead. (A guarded site of apps/auth renders without
# apps/auth enabled, as it always has.)
missing="$(awk -F'\t' '$1 == "guarded" && $2 != "auth" { print $2 "\t" $4 "\t" $5 }' "$site_gateways")"
if [[ -n "$missing" ]]; then
  while IFS=$'\t' read -r g where addr; do
    if ! is_enabled "$g"; then
      echo "ERROR: $where: site $addr is guarded and belongs to the gateway apps/$g, which is not enabled in docker-compose.yml" >&2
      gateway_bad=1
    fi
  done <<<"$missing"
fi
# With a second gateway running, a guard that still names auth:8080 would ask
# apps/auth about the other gateway's sites. The catalogue must ask the
# gateway of the site, in (auth_gate_role) and in the static-site gates
# (auth_gate_static, auth_gate_person) when the catalogue has them.
if [[ $second_gateway_enabled -eq 1 ]]; then
  catalogue="$repo_root/apps/auth/auth.caddy"
  bad_gates=""
  if [[ ! -f "$catalogue" ]]; then
    bad_gates="(auth_gate_role)"
  else
    bad_gates="$(awk '
      /^\((auth_gate_role|auth_gate_static|auth_gate_person)\)[[:space:]]*\{/ {
        f = $1; sub(/[[:space:]]*\{.*/, "", f); seen[f] = 1; ok = 0; next
      }
      f != "" && /reverse_proxy[[:space:]]+\{vars\.scaffold_gateway\}/ { ok = 1 }
      f != "" && /^\}/ { if (!ok) { bad[f] = 1 }; f = "" }
      END {
        if (!("(auth_gate_role)" in seen)) { printf "%s ", "(auth_gate_role)" }
        for (g in bad) { printf "%s ", g }
      }' "$catalogue")"
  fi
  for g in $bad_gates; do
    echo "ERROR: apps/auth/auth.caddy: a second gateway is enabled, so the $g snippet must send its check to {vars.scaffold_gateway}, not to auth:8080 (see scaffold/UPGRADING.md)" >&2
    gateway_bad=1
  done
fi
if [[ $gateway_bad -ne 0 ]]; then
  exit 1
fi

# --- apps that read group members from the gateway ----------------------------
# Such an app carries one or more
#   # scaffold-members: <groups> -- <why>
# lines in its snippets (Circuit writes them from the app's app.yaml). The
# groups are separated by spaces or commas, and the text after " -- " is the
# app's own and is not read here. Each such app gets its own internal network
# to the gateway's members endpoint, <app>_members, which only the gateway and
# that app join; no app ever joins auth_proxy, and the endpoint's port is never
# published. The same markers give member-readers.tsv, the list of groups each
# app may read, which the gateway reads as MEMBER_READERS_FILE.
member_rows=""
members_apps=()
members_bad=0
for app in "${enabled_apps[@]+"${enabled_apps[@]}"}"; do
  app_rows=""
  for snippet in "$repo_root/apps/$app/"*.caddy; do
    [[ -f "$snippet" ]] || continue
    lineno=0
    while IFS= read -r line || [[ -n "$line" ]]; do
      lineno=$((lineno + 1))
      [[ "$line" =~ ^[[:space:]]*#[[:space:]]*scaffold-members: ]] || continue
      groups="${line#*scaffold-members:}"
      # The why starts at the first " -- "; everything after it is free text.
      groups="$(printf '%s\n' "$groups" | sed -E 's/[[:space:]]--([[:space:]].*)?$//')"
      read -r -a group_list <<<"${groups//,/ }"
      if [[ ${#group_list[@]} -eq 0 ]]; then
        echo "ERROR: $snippet:$lineno: app \"$app\": a scaffold-members marker names no groups" >&2
        members_bad=1
        continue
      fi
      for g in "${group_list[@]}"; do
        # The base roles are refused in any case, before the name is checked,
        # so "User" is reported as the base role it names.
        if [[ "$(printf '%s' "$g" | tr '[:upper:]' '[:lower:]')" =~ ^(admin|user|guest)$ ]]; then
          echo "ERROR: $snippet:$lineno: app \"$app\": \"$g\" is a base role, and an app may not read its members" >&2
          members_bad=1
        # The gateway's group-name grammar (ValidGroupName, and feedGroupName
        # for the leading character): lower case only, no dots.
        elif [[ ! "$g" =~ ^[a-z0-9][a-z0-9_-]*$ ]]; then
          echo "ERROR: $snippet:$lineno: app \"$app\": \"$g\" is not a group name (lower case letters, digits, hyphens and underscores, starting with a letter or digit)" >&2
          members_bad=1
        else
          app_rows+="$app"$'\t'"$g"$'\n'
        fi
      done
    done < "$snippet"
  done
  if [[ -n "$app_rows" ]]; then
    members_apps+=("$app")
    member_rows+="$app_rows"
  fi
done
if [[ $members_bad -ne 0 ]]; then
  exit 1
fi
# Each members app reads from the gateway of its own sites, which must run.
members_gateways=()
for app in "${members_apps[@]+"${members_apps[@]}"}"; do
  g="$(app_gateway "$app")"
  if [[ -z "$g" ]]; then
    echo "ERROR: apps/$app reads group members from the gateway (scaffold-members), but its sites belong to two gateways" >&2
    exit 1
  fi
  if ! is_enabled "$g"; then
    echo "ERROR: $app read group members from the gateway (scaffold-members), but apps/$g is not enabled" >&2
    exit 1
  fi
  members_gateways+=("$g")
done
# member_gateway_of <app>: the gateway a members app reads from.
member_gateway_of() {
  local i
  for i in "${!members_apps[@]}"; do
    [[ "${members_apps[$i]}" == "$1" ]] && { printf '%s' "${members_gateways[$i]}"; return 0; }
  done
  return 1
}

# --- apps that verify the gateway's signed identity ---------------------------
# Such an app carries a
#   # scaffold-signed-identity -- <why>
# line in one of its snippets (the text after " -- " is the app's own and is
# not read here). Its web service is given the public key set of the gateway
# of its own sites, apps/<gateway>/signing-keys.pub, read-only at
# /etc/vps-auth/signing-keys.pub, where Circuit reads it
# (GATEWAY_SIGNING_KEYS_FILE). The mount is written into networks.yml in the
# long syntax with create_host_path false, so that a missing file fails the
# compose up instead of Docker creating an empty directory in its place. The
# file must exist and list at least one key before the bundle is rendered,
# and vps-release and check-server-files refuse a commit without it.
signed_key_path=/etc/vps-auth/signing-keys.pub
signed_apps=()
signed_gateways=()
signed_bad=0
for app in "${enabled_apps[@]+"${enabled_apps[@]}"}"; do
  marked=0
  for snippet in "$repo_root/apps/$app/"*.caddy; do
    [[ -f "$snippet" ]] || continue
    lineno=0
    while IFS= read -r line || [[ -n "$line" ]]; do
      lineno=$((lineno + 1))
      [[ "$line" =~ ^[[:space:]]*#[[:space:]]*scaffold-signed-identity ]] || continue
      rest="${line#*scaffold-signed-identity}"
      if [[ -n "$rest" && ! "$rest" =~ ^[[:space:]]+--([[:space:]].*)?$ && ! "$rest" =~ ^[[:space:]]*$ ]]; then
        echo "ERROR: $snippet:$lineno: app \"$app\": the scaffold-signed-identity marker takes no value; write it as \"# scaffold-signed-identity -- <why>\", and the gateway is the one that guards the app's sites" >&2
        signed_bad=1
        continue
      fi
      if [[ "$app" =~ ^auth(-[a-z0-9][a-z0-9-]*)?$ ]]; then
        echo "ERROR: $snippet:$lineno: apps/$app is a gateway, which signs the assertion and mounts its own signing-keys.pub; the scaffold-signed-identity marker belongs to the apps that verify it" >&2
        signed_bad=1
        continue
      fi
      marked=1
    done < "$snippet"
  done
  compose_file="$repo_root/apps/$app/docker-compose.yml"
  own_mount=0
  if grep -Eq "^[^#]*${signed_key_path}" "$compose_file"; then own_mount=1; fi
  if [[ $marked -eq 0 ]]; then
    if [[ $own_mount -eq 1 && ! "$app" =~ ^auth(-[a-z0-9][a-z0-9-]*)?$ ]]; then
      echo "WARNING: apps/$app/docker-compose.yml mounts $signed_key_path itself. The renderer mounts the gateway's key set for an app whose snippet carries \"# scaffold-signed-identity -- <why>\"; add that marker and remove the app's own mount (docs/07-auth.md, \"Signed identity\")." >&2
    fi
    continue
  fi
  if [[ $own_mount -eq 1 ]]; then
    echo "WARNING: apps/$app/docker-compose.yml mounts $signed_key_path itself, and the renderer already mounts the gateway's key set there for this app. Remove the app's own mount." >&2
  fi
  g="$(app_gateway "$app")"
  if [[ -z "$g" ]]; then
    echo "ERROR: apps/$app verifies the gateway's signed identity (scaffold-signed-identity), but its sites belong to two gateways; give each gateway's sites an app of their own" >&2
    signed_bad=1
    continue
  fi
  if ! is_enabled "$g"; then
    echo "ERROR: apps/$app verifies the signed identity of the gateway apps/$g (scaffold-signed-identity), but apps/$g is not enabled in docker-compose.yml" >&2
    signed_bad=1
    continue
  fi
  keys="$repo_root/apps/$g/signing-keys.pub"
  if [[ -L "$keys" ]]; then
    echo "ERROR: apps/$g/signing-keys.pub is a symbolic link. The key set that apps/$app verifies against must be a file committed in apps/$g/." >&2
    signed_bad=1
  elif [[ -d "$keys" ]]; then
    echo "ERROR: apps/$g/signing-keys.pub is a directory, which Docker creates when a compose file mounts a file that does not exist. Remove the directory with rm -r apps/$g/signing-keys.pub, then add the gateway's public key set there (docs/07-auth.md, \"Signed identity\")." >&2
    signed_bad=1
  elif [[ ! -f "$keys" ]]; then
    echo "ERROR: apps/$app verifies the signed identity of the gateway apps/$g (scaffold-signed-identity), but this repo has no apps/$g/signing-keys.pub. Generate the gateway's signing key and commit its public line in apps/$g/signing-keys.pub (docs/07-auth.md, \"Signed identity\"), or remove the marker from apps/$app's snippet." >&2
    signed_bad=1
  elif ! grep -Eq '^[[:space:]]*[^#[:space:]]' "$keys"; then
    echo "ERROR: apps/$g/signing-keys.pub lists no key, so apps/$app could not verify any assertion from the gateway apps/$g. Add the gateway's public key line to the file (docs/07-auth.md, \"Signed identity\")." >&2
    signed_bad=1
  else
    signed_apps+=("$app")
    signed_gateways+=("$g")
  fi
done
if [[ $signed_bad -ne 0 ]]; then
  exit 1
fi
# signed_gateway_of <app>: the gateway whose key set the app verifies against.
signed_gateway_of() {
  local i
  for i in "${!signed_apps[@]}"; do
    [[ "${signed_apps[$i]}" == "$1" ]] && { printf '%s' "${signed_gateways[$i]}"; return 0; }
  done
  return 1
}

# --- app-roles.tsv: the manifest of every site guarded by app roles ---------
# Rendered before anything else is written, so a refusal there leaves the
# bundle as it was, as a refusal by the lint and the members check above does.
# Every app is rendered into one manifest first, so that every check spans
# the whole server; each gateway then receives the rows of its own apps, an
# app belonging to the gateway of the hosts its role rows name.
bash "$script_dir/render-app-roles.sh" "$repo_root" "$all_roles"
for g in "${gateways[@]}"; do
  mkdir -p "$(gateway_dir "$g")"
  awk -F'\t' -v gw_map="$gateway_map" -v gw_default=auth -v want="$g" "$gateway_awk"'
    FNR == NR {
      if ($0 !~ /^#/ && $0 != "" && substr($1, 1, 1) != "@" && NF >= 4) { owner[$1] = gw_site($4) }
      next
    }
    /^#/ && !body { print; next }
    # The guard contract belongs to the catalogue, which every gateway reads.
    $1 == "@contract" { print; next }
    $0 == "" { gap = 1; next }
    {
      app = (substr($1, 1, 1) == "@") ? $2 : $1
      if (owner[app] == want) {
        # One blank line after the header and between apps, as
        # render-app-roles.sh writes them.
        if (!body || gap) { print "" }
        body = 1; gap = 0
        print
      } else {
        gap = 0
      }
    }
  ' "$all_roles" "$all_roles" > "$(gateway_dir "$g")/app-roles.tsv.tmp"
  mv "$(gateway_dir "$g")/app-roles.tsv.tmp" "$(gateway_dir "$g")/app-roles.tsv"
done

# --- egress.yml: outbound access for each app (render-egress.py) -------------
# An app whose outbound access is enforced joins only internal networks and
# reaches only the hosts its scaffold-egress marker grants, through the egress
# proxy. render-egress.py describes the markers; networks.yml includes the
# overlay it writes when any app is enforced. A refusal here, as above, leaves
# the bundle as it was.
egress_out="$(python3 -I -B "$script_dir/render-egress.py" "$repo_root" "$out_dir" ${enabled_apps[@]+"${enabled_apps[@]}"})"
egress_on=0
[[ -f "$out_dir/egress.yml" ]] && egress_on=1

# --- app-users.yml: a uid of its own for each app (render-app-uids.py) -------
# An app that carries "# scaffold-app-uid -- <why>" (or every app, under
# app_uids: true in .scaffold-server.yml) runs as a uid of its own instead of
# the shared 65532. render-app-uids.py describes the markers; networks.yml
# includes the overlay it writes. A refusal here, as above, leaves the bundle
# as it was.
uids_out="$(python3 -I -B "$script_dir/render-app-uids.py" "$repo_root" "$out_dir" ${enabled_apps[@]+"${enabled_apps[@]}"})"
uids_on=0
[[ -f "$out_dir/app-users.yml" ]] && uids_on=1

# --- app-links.yml: declared links between two apps (render-app-links.py) ----
# An app that listens for another app carries "# scaffold-link-from: <caller>
# <port> <purpose> -- <why>"; each pair gets an internal network that only
# the two web services join, never Caddy. render-app-links.py describes the
# markers; networks.yml includes the overlay it writes. With no marker it
# writes nothing. A refusal here, as above, leaves the bundle as it was.
links_out="$(python3 -I -B "$script_dir/render-app-links.py" "$repo_root" "$out_dir" ${enabled_apps[@]+"${enabled_apps[@]}"})"
links_on=0
[[ -f "$out_dir/app-links.yml" ]] && links_on=1

# A copy declared in backbar.yaml imports A9's cookie rename, which the
# bundle defines once for every such copy.
if [[ $backbar_sites -eq 1 ]]; then
  python3 -I -B "$script_dir/../scripts/server/backbarproxy.py" --cookies >> "$snippets"
  printf '\n' >> "$snippets"
fi
{
  printf '# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.\n\n'
  # The page for the sites of a demonstration that is closed or being reset.
  if [[ -n "$demo_gateway" ]]; then cat "$script_dir/demonstration-updating.caddy"; echo; fi
  cat "$snippets" "$sites"
} > "$routes_file.tmp"
mv "$routes_file.tmp" "$routes_file"

# --- member-readers.tsv: the groups each app may read from the gateway ---------
# Written even when no app reads members, so the auth service's bind mount
# always names a file (Docker would otherwise create a directory there).
# Each gateway's file holds the rows of the apps that read from it.
for g in "${gateways[@]}"; do
  gw_rows=""
  while IFS=$'\t' read -r app group; do
    [[ -n "$app" ]] || continue
    [[ "$(member_gateway_of "$app")" == "$g" ]] && gw_rows+="$app"$'\t'"$group"$'\n'
  done <<<"$member_rows"
  readers="$(gateway_dir "$g")/member-readers.tsv"
  {
    printf '# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.\n'
    printf '# Groups each app may read from the gateway members endpoint, one\n'
    printf '# "app<TAB>group" per line, from each app'\''s scaffold-members markers.\n'
    printf '%s' "$gw_rows" | sort -u
  } > "$readers.tmp"
  mv "$readers.tmp" "$readers"
done

# --- site-gateways.tsv: which gateway guards each app's sites -----------------
# Written only while the inventory names one demonstration gateway beside a
# standard one, for scripts/server/demogateway.py, which compares it with the
# routes above. Fields: app, gateway, site address.
rm -f "$out_dir/site-gateways.tsv" "$out_dir/demo-side.yml"
if grep -qsE '^[[:space:]]*provision_demo_gateway[[:space:]]*:' "$repo_root/ansible/inventory.yml"; then
  {
    printf '# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.\n'
    printf '# The gateway of each site, one "app<TAB>gateway<TAB>address" per line.\n'
    awk -F'\t' '$1 == "site" { print $3 "\t" $2 "\t" $5 }' "$site_gateways" | LC_ALL=C sort \
      | while IFS=$'\t' read -r app g addr; do
          # An off gateway's own site is not served (gateway_off, above).
          gateway_off "$app" || printf '%s\t%s\t%s\n' "$app" "$g" "$addr"
        done
  } > "$out_dir/site-gateways.tsv"
  # demo-side.yml labels what belongs to that gateway (render-demo-side.py).
  python3 -I -B "$script_dir/render-demo-side.py" "$repo_root" "$out_dir" ${enabled_apps[@]+"${enabled_apps[@]}"}
fi

# --- networks.yml: one private proxy network per enabled app ------------------
# An app whose compose file carries "# scaffold-proxy-subnet: 10.232.N.0/24"
# (a backbar.yaml copy, render-backbar-compose.py) has a proxy network with
# that IPv4 subnet, no IPv6, and a dynamic range of .128 to .255, and Caddy
# joins it at the fixed address .2, below that range. Docker never gives .2
# to another container, so the app can take the proxy's identity headers
# from that address alone (BACKBAR_PROXY_ADDRESS). Two apps may not share
# a subnet.
# subnet_of APP prints N for an app with a valid marker, and nothing otherwise.
subnet_of() {
  local marks
  marks="$(grep -E '^# scaffold-proxy-subnet:' "$repo_root/apps/$1/docker-compose.yml" || true)"
  [[ -z "$marks" ]] && return 0
  if [[ "$(printf '%s\n' "$marks" | wc -l | tr -d ' ')" != 1 ]] \
     || ! [[ "$marks" =~ ^#\ scaffold-proxy-subnet:\ 10\.232\.([1-9][0-9]?|1[0-9][0-9]|2[0-4][0-9]|25[0-4])\.0/24$ ]]; then
    echo "ERROR: apps/$1/docker-compose.yml: a scaffold-proxy-subnet marker must be one line, 10.232.N.0/24 with N from 1 to 254" >&2
    return 1
  fi
  printf '%s\n' "${BASH_REMATCH[1]}"
}
seen_subnets=" "
for app in "${enabled_apps[@]+"${enabled_apps[@]}"}"; do
  n="$(subnet_of "$app")" || exit 1
  [[ -z "$n" ]] && continue
  if [[ "$seen_subnets" == *" $n:"* ]]; then
    other="${seen_subnets#* "$n":}"; other="${other%% *}"
    used=" $(sed -nE 's/^# scaffold-proxy-subnet: 10\.232\.([0-9]+)\.0\/24$/\1/p' "$repo_root"/apps/*/docker-compose.yml | tr '\n' ' ') "
    free=1
    while [[ "$used" == *" $free "* ]]; do free=$((free + 1)); done
    copy=""
    [[ ! -f "$repo_root/apps/$app/backbar.yaml" ]] || copy="python3 scaffold/scripts/server/render-backbar-compose.py $app and then "
    echo "ERROR: apps/$app and apps/$other both use the proxy subnet 10.232.$n.0/24. In apps/$app/docker-compose.yml, change the line \"# scaffold-proxy-subnet: 10.232.$n.0/24\" to \"# scaffold-proxy-subnet: 10.232.$free.0/24\", and run ${copy}bash scaffold/docker/render-caddy-routes.sh" >&2
    exit 1
  fi
  seen_subnets+="$n:$app "
done

is_members_app() {
  local a
  for a in "${members_apps[@]+"${members_apps[@]}"}"; do [[ "$a" == "$1" ]] && return 0; done
  return 1
}

{
  printf '# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.\n'
  printf '# Per-app proxy networks: Caddy joins all of them; each app joins only\n'
  printf '# its own, so apps cannot reach each other or forge Remote-* headers.\n'
  if [[ ${#members_apps[@]} -gt 0 ]]; then
    printf '# An app that reads group members also shares an internal <app>_members\n'
    printf '# network with the gateway alone.\n'
  fi
  if [[ ${#signed_apps[@]} -gt 0 ]]; then
    printf '# An app that verifies the gateway'\''s signed identity is given that\n'
    printf '# gateway'\''s signing-keys.pub, read-only; a missing file fails the start.\n'
  fi
  if [[ $egress_on -eq 1 || $uids_on -eq 1 || $links_on -eq 1 || -f "$out_dir/demo-side.yml" ]]; then
    printf 'include:\n'
  fi
  if [[ $egress_on -eq 1 ]]; then
    printf '  # Outbound access is enforced for some apps (render-egress.py).\n'
    printf '  - egress.yml\n'
  fi
  if [[ $uids_on -eq 1 ]]; then
    printf '  # Some apps run as a uid of their own (render-app-uids.py).\n'
    printf '  - app-users.yml\n'
  fi
  if [[ $links_on -eq 1 ]]; then
    printf '  # Some apps have a declared link to another (render-app-links.py).\n'
    printf '  - app-links.yml\n'
  fi
  if [[ -f "$out_dir/demo-side.yml" ]]; then
    printf '  # What belongs to the demonstration gateway (render-demo-side.py).\n'
    printf '  - demo-side.yml\n'
  fi
  if [[ ${#enabled_apps[@]} -eq 0 ]]; then
    printf 'services: {}\n'
  else
    printf 'services:\n'
    # Caddy joins the proxy network of an app that has a snippet, which is an
    # app with a site. An app with no snippet serves nothing, so Caddy has
    # nothing to reach there, and it keeps its own network to itself.
    sited=()
    for app in "${enabled_apps[@]}"; do
      if compgen -G "$repo_root/apps/$app/*.caddy" > /dev/null; then
        sited+=("$app")
      fi
    done
    if [[ ${#sited[@]} -gt 0 ]]; then
      printf '  caddy:\n'
      printf '    networks:\n'
      # The short form, as before, unless an app has a fixed subnet, which
      # needs the long form for Caddy's address.
      fixed=0
      for app in "${sited[@]}"; do [[ -n "$(subnet_of "$app")" ]] && fixed=1; done
      for app in "${sited[@]}"; do
        n="$(subnet_of "$app")"
        if [[ -n "$n" ]]; then
          printf '      %s_proxy:\n        ipv4_address: 10.232.%s.2\n' "$app" "$n"
        elif [[ $fixed -eq 1 ]]; then
          printf '      %s_proxy: {}\n' "$app"
        else
          printf '      - %s_proxy\n' "$app"
        fi
      done
    fi
    for i in "${!enabled_apps[@]}"; do
      app="${enabled_apps[i]}"
      printf '  %s:\n' "${service_keys[i]}"
      printf '    networks:\n'
      gw_members=()
      for m in "${members_apps[@]+"${members_apps[@]}"}"; do
        [[ "$(member_gateway_of "$m")" == "$app" ]] && gw_members+=("$m")
      done
      if [[ ${#gw_members[@]} -gt 0 ]]; then
        # On each members network the gateway answers to auth-members: it
        # binds its members listener (:8081) only to the addresses that name
        # resolves to, and its public :8080 refuses connections on them. A
        # gateway joins only the members networks of its own apps.
        printf '      %s_proxy: {}\n' "$app"
        for m in "${gw_members[@]}"; do
          printf '      %s_members:\n        aliases:\n          - auth-members\n' "$m"
        done
        continue
      fi
      printf '      - %s_proxy\n' "$app"
      if is_members_app "$app"; then
        printf '      - %s_members\n' "$app"
      fi
      if g="$(signed_gateway_of "$app")"; then
        # The long syntax, so that a missing key set fails the compose up;
        # the short syntax would have Docker create an empty directory.
        printf '    volumes:\n'
        printf '      - type: bind\n'
        printf '        source: ../../apps/%s/signing-keys.pub\n' "$g"
        printf '        target: %s\n' "$signed_key_path"
        printf '        read_only: true\n'
        printf '        bind:\n'
        printf '          create_host_path: false\n'
      fi
    done
    printf 'networks:\n'
    for app in "${enabled_apps[@]}"; do
      n="$(subnet_of "$app")"
      if [[ -n "$n" ]]; then
        printf '  %s_proxy:\n    enable_ipv6: false\n    ipam:\n      config:\n' "$app"
        printf '        - subnet: 10.232.%s.0/24\n          ip_range: 10.232.%s.128/25\n' "$n" "$n"
      else
        printf '  %s_proxy: {}\n' "$app"
      fi
    done
    for m in "${members_apps[@]+"${members_apps[@]}"}"; do
      printf '  %s_members:\n    internal: true\n' "$m"
    done
  fi
} > "$networks_file.tmp"
mv "$networks_file.tmp" "$networks_file"

# --- route-groups.tsv: no longer written ---------------------------------------
# The gateway decides by app role alone and no longer reads a list of the
# groups each route requires. A copy rendered by an older scaffold is removed,
# so that the drift check does not report it.
rm -f "$out_dir/route-groups.tsv"

# --- route-access.tsv: who can reach each site --------------------------------
# A roles row for each role guard, and a public row for the public marker the
# render lint requires and for the open-path marker it requires on an
# unguarded handle in a gated site. A site can apply different rules to
# different paths; every rule found in the block is listed against the site.
{
  printf '# Generated by scaffold/docker/render-caddy-routes.sh; do not edit.\n'
  printf '# Access rules per site, one "host<TAB>kind<TAB>value" per line.\n'
  if [[ -d "$repo_root/apps" ]]; then
    find "$repo_root/apps" -mindepth 2 -maxdepth 2 -type f -name '*.caddy' | sort \
      | while IFS= read -r snippet; do
          # An off gateway's own site is not served (gateway_off, above).
          gateway_off "$(basename "$(dirname "$snippet")")" && continue
          # A copy declared in backbar.yaml has its gates written out by
          # backbarproxy.py, not imported: a roles row is read from each
          # gate's X-Auth-App, X-Auth-Role and X-Auth-Readers lines, with the
          # third word "person" when the gate admits only a person, as
          # role_gate_person does. Its open routes carry open-path markers.
          copy=0
          [[ -f "$(dirname "$snippet")/backbar.yaml" ]] && copy=1
          awk -v copy="$copy" '
            function rule(kind, value) { if (site != "") { printf "%s\t%s\t%s\n", site, kind, value } }
            function quoted(line, k,    n, parts) {
              n = split(line, parts, "\"")
              return (2 * k <= n) ? parts[2 * k] : ""
            }
            {
              line = $0
              trimmed = line
              sub(/^[[:space:]]*/, "", trimmed)
              if (substr(trimmed, 1, 1) == "#") {
                if (trimmed ~ /scaffold-lint: public/) {
                  reason = trimmed; sub(/.*scaffold-lint: public[[:space:]]*(--)?[[:space:]]*/, "", reason)
                  if (depth == 0) { pending = reason; has_pending = 1 } else { rule("public", reason) }
                }
                # An open path beside a gate: "<paths>: <why>" as a public row.
                if (trimmed ~ /scaffold-lint: open-path/ && depth > 0) {
                  reason = trimmed; sub(/.*scaffold-lint: open-path[[:space:]]*(--)?[[:space:]]*/, "", reason)
                  rule("public", reason)
                }
                next
              }
              if (depth == 0 && line ~ /\{[[:space:]]*$/) {
                if (substr(trimmed, 1, 1) == "(") {
                  site = ""
                } else {
                  site = trimmed
                  sub(/[[:space:]]*\{[[:space:]]*$/, "", site)
                  gsub(/[[:space:]]*,[[:space:]]*/, ",", site)
                  if (has_pending) { rule("public", pending) }
                }
                has_pending = 0
              } else if (depth == 0 && trimmed != "") {
                has_pending = 0
              }
              if (site != "") {
                if (trimmed ~ /^import (role|role_gate|role_redir|auth_gate_role)[[:space:]]/) { rule("roles", quoted(trimmed, 1) " " quoted(trimmed, 2)) }
                # role_gate_person admits only a signed-in person: the row
                # carries a third word, "person", so the table can say that a
                # network or a card does not open it. Readers that split the
                # value on spaces and take the app keep working.
                if (trimmed ~ /^import role_gate_person[[:space:]]/) { rule("roles", quoted(trimmed, 1) " " quoted(trimmed, 2) " person") }
                if (copy && trimmed ~ /^header_up X-Auth-App "/) { gate_app = quoted(trimmed, 1) }
                if (copy && trimmed ~ /^header_up X-Auth-Role "/) { gate_role = quoted(trimmed, 1) }
                if (copy && trimmed ~ /^header_up X-Auth-Readers "/) {
                  rule("roles", gate_app " " gate_role (quoted(trimmed, 1) == "person" ? " person" : ""))
                }
              }
              opens = gsub(/\{/, "{", line)
              closes = gsub(/\}/, "}", line)
              depth += opens - closes
              if (depth == 0) { site = "" }
            }
          ' "$snippet"
        done | sort -u
  fi
} > "$access_file.tmp"
mv "$access_file.tmp" "$access_file"
# A second gateway's admin pages show only its own sites: it gets a copy of
# the table holding them alone. The table above stays whole, for apps/auth
# and for the deploy probes, which check every site.
for g in "${gateways[@]}"; do
  [[ "$g" == auth ]] && continue
  awk -F'\t' -v gw_map="$gateway_map" -v gw_default=auth -v want="$g" "$gateway_awk"'
    /^#/ { print; next }
    gw_site($1) == want { print }
  ' "$access_file" > "$(gateway_dir "$g")/route-access.tsv.tmp"
  mv "$(gateway_dir "$g")/route-access.tsv.tmp" "$(gateway_dir "$g")/route-access.tsv"
done

echo "Rendered $routes_file"
echo "Rendered $networks_file"
if [[ $egress_on -eq 1 ]]; then
  echo "Rendered $out_dir/egress.yml"
  if [[ -f "$out_dir/egress-proxy.conf" ]]; then echo "Rendered $out_dir/egress-proxy.conf"; fi
fi
if [[ -n "$egress_out" ]]; then printf '%s\n' "$egress_out"; fi
if [[ $uids_on -eq 1 ]]; then
  echo "Rendered $out_dir/app-users.yml"
  echo "Rendered $out_dir/app-uids.tsv"
  echo "Rendered $out_dir/app-services.tsv"
fi
if [[ -n "$uids_out" ]]; then printf '%s\n' "$uids_out"; fi
if [[ $links_on -eq 1 ]]; then
  echo "Rendered $out_dir/app-links.yml"
  echo "Rendered $out_dir/app-links.tsv"
fi
if [[ -n "$links_out" ]]; then printf '%s\n' "$links_out"; fi
if [[ -f "$out_dir/demo-side.yml" ]]; then
  echo "Rendered $out_dir/site-gateways.tsv"
  echo "Rendered $out_dir/demo-side.yml"
fi
echo "Rendered $access_file"
for g in "${gateways[@]}"; do
  echo "Rendered $(gateway_dir "$g")/app-roles.tsv"
  echo "Rendered $(gateway_dir "$g")/member-readers.tsv"
  [[ "$g" == auth ]] || echo "Rendered $(gateway_dir "$g")/route-access.tsv"
done
