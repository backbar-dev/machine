#!/usr/bin/env bash
# render-app-roles.sh -- render the app-roles manifest from the apps' Caddy
# snippets. Called by render-caddy-routes.sh, after its route lint has passed:
#
#   render-app-roles.sh <repo_root> <out_file>
#
# A site whose handles are guarded with
#
#   import role "<app>" "<role>" <upstream>
#
# is an app decided by app roles. An app that must add something to the
# request toward its upstream (a header, say) writes the route out instead,
# and the gate inside it,
#
#   import auth_gate_role "<app>" "<role>"
#
# counts as the same guard everywhere below. So do the gate for a site that
# serves files itself, with its own handler after the gate,
#
#   import role_gate "<app>" "<role>"
#
# or its form for pages only a signed-in person may open,
#
#   import role_gate_person "<app>" "<role>"
#
# and the gate that redirects once the person is let through,
#
#   import role_redir "<app>" "<role>" "<target>"
#
# all defined in the gateway's deploy/auth.caddy. The gateway reads the
# manifest this script writes (APP_ROLES_FILE; the format is described in the gateway's
# internal/roles/manifest.go) to learn each app's roles, which paths need
# which role, which paths are open by design and why, and which pages a
# break-glass card may open. One TAB separates the fields:
#
#   app  role  label  hosts           a role of an app; hosts comma-separated
#   @label  app  label                the app's display name
#   @source  app  file                the snippet that declares the app
#   @path  app  patterns  role        paths that need role
#   @open  app  patterns  reason      paths open by design, and why
#   @card-page  app  path  label      a page a break-glass card may open
#   @card-role  app  role             a role only break-glass cards hold
#   @card-may-hold  app  role         a role people hold that a break-glass card may also hold
#                                     (backbarproxy.py writes one for each card: true role)
#   @network-grant  app  networks     a Backbar copy's granted networks, comma-separated
#                                     (backbarproxy.py writes one for every copy)
#   @directory-grant  app  groups     a Backbar copy's granted directory groups, comma-separated
#                                     (backbarproxy.py writes one for every copy)
#   @contract  N                      the guard contract of apps/auth/auth.caddy
#                                     (only when its first line declares one)
#
# The snippet declares what the app is with markers on comment lines just
# above the site address or inside the site block:
#
#   # scaffold-app: enquiries
#   # scaffold-app-label: "Fellowship enquiries"
#   # scaffold-roles: admin "Administrator" editor "Editor"
#   # scaffold-card-pages: /enquiry "Your enquiry" /status "Status"
#   # scaffold-card-roles: emergency
#
# Backbar has no teams: a group that needs its own records runs its own copy
# of the app. The render refuses the retired scaffold-team marker, so a
# snippet that still carries one fails rather than rendering without it.
#
# A card role is one of the app's declared roles that only a break-glass card
# can hold; the gateway never gives it to a person, list, group, network or
# guest. A path guarded by a card role admits the card and anyone holding one
# of the app's ordinary roles; a path guarded by the user role admits a User
# card too, and a path guarded by any other role admits that role only. A card
# role may guard pages or whole sections; the overlap rule keeps its paths
# apart from every other role's, and CI refuses a role that was ordinary in
# the base becoming a card role (scripts/server/check-card-roles.sh), which
# would open its pages to every ordinary role.
#
# A Backbar copy never has a card role. Its roles declared with card: true are
# ordinary roles that the administrator gives to people and that a card may
# also hold, written as @card-may-hold lines: a path guarded by one admits only
# its holders, a card included, and a card for the copy never holds the user
# role (A3, A10.5).
#
# The app marker is optional, and when present must name the guards' app.
#
# The user role is always declared, with the label "User". Without an
# app-label marker the label is the app name with its first letter in
# capitals and - or _ read as a space. Paths come from the matcher of each
# top-level handle (an inline path, a one-line "@name path ..." matcher, or no
# matcher at all, which is "*"); an open handle is the one carrying the
# renderer's "# scaffold-lint: open-path -- <paths>: <reason>" marker, and the
# manifest takes its reason from the text after the colon. A catch-all handle
# may be open only when its marker names the whole site outright, as
#
#   # scaffold-lint: open-path -- /*: <reason>
#
# (or "*"), for a site that is public apart from the sections its other
# handles guard; the manifest then has "@open app * reason", and the guarded
# handles still decide their own paths. A path_regexp matcher is refused,
# open or guarded, because Caddy may answer more paths than any list of
# patterns says.
#
# The render fails, with the file and line, on: a guard that names a role the
# app does not declare; one app in two site blocks (in one snippet or two); a
# site that guards with two apps; a site that mixes a role guard with
# forward_auth, which names no app; a route block at the top level of the
# site, which Caddy runs after every handle whatever its path (import role or
# a role gate at the top level is the one exception, and decides "*"); an
# open-path marker at the top level of the site; an open-path
# marker on a catch-all handle that lists anything but the whole site (see
# below); a card page that neither a user-guarded nor a card-role-guarded
# path decides; a card role that is not declared, or is "user"; a path with
# an empty, "." or ".." segment;
# an app with role guards but none for the user role; a path the manifest
# cannot express; a path declared twice; two handles whose paths overlap
# (ignoring case) but that decide differently, because Caddy does not always
# try the more specific handle first; a marker on a site with no role guard;
# an app marker that names an app other than the
# guards'; in a site whose catch-all is open, a guarded exact path P whose
# paths below (P/*, or P* for a P that ends in /) the same role does not
# guard; and a handle, handle_path or invoke nested inside a guarded
# handle, which Caddy runs before the route the guard expands to.
#
# An open handle may still ask the gateway who is signed in, so that a public
# page can greet a signed-in visitor: a reverse_proxy to the gateway's /verify,
# made only when a session cookie is present, that sends
#
#   header_up X-Auth-App "<app>"
#   header_up X-Auth-Role "<role>"
#
# and serves the page whatever the answer. Such a handle is an open path, with
# its marker and reason, and is not a guard. The render fails when X-Auth-App
# names an app other than the one the site guards with, when X-Auth-Role names
# a role the app does not declare, or when the site has no role guard at all.
set -euo pipefail
export LC_ALL=C

repo_root="${1:?usage: render-app-roles.sh <repo_root> <out_file>}"
out_file="${2:?usage: render-app-roles.sh <repo_root> <out_file>}"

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

# The guard contract (the gateway's README, "The guard contract"): the
# catalogue apps/auth/auth.caddy declares on its first line the version of the
# guard snippets it carries, "# guard-contract: N", and the manifest repeats
# it as "@contract<TAB>N", which the gateway's -check-config compares with the
# versions it accepts. A catalogue without the marker gives no @contract line,
# so a server pinned to a gateway that predates the contract renders as
# before. Only the first line counts, as in the gateway.
contract=""
catalogue="$repo_root/apps/auth/auth.caddy"
if [[ -f "$catalogue" ]]; then
  IFS= read -r first_line < "$catalogue" || true
  first_line="${first_line%$'\r'}"
  if [[ "$first_line" =~ ^#[[:space:]]*guard-contract ]]; then
    if [[ "$first_line" =~ ^#\ guard-contract:\ ([1-9][0-9]{0,5})[[:space:]]*$ ]]; then
      contract="${BASH_REMATCH[1]}"
    else
      echo "ERROR: apps/auth/auth.caddy:1: the guard-contract marker must read \"# guard-contract: N\", N a whole number from 1, as the gateway's deploy/auth.caddy writes it; got: $first_line" >&2
      exit 1
    fi
  fi
fi

# A copy declared in backbar.yaml has its snippet written by
# render-backbar-compose.py, and its records come from its backbar.yaml
# (backbarproxy.py --manifest), not from the snippet's guards.
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
backbar_header="# Generated by scaffold/scripts/server/render-backbar-compose.py from"
snippets=()
backbar_copies=()
if [[ -d "$repo_root/apps" ]]; then
  while IFS= read -r f; do
    dir="$(basename "$(dirname "$f")")"
    first_line=""
    IFS= read -r first_line < "$f" || true
    if [[ -f "$(dirname "$f")/backbar.yaml" ]]; then
      # The copy's only snippet is <copy>.caddy with the generated header
      # (render-caddy-routes.sh refuses any other), so its rows come once.
      if [[ "$(basename "$f")" != "$dir.caddy" || "$first_line" != "$backbar_header" ]]; then
        echo "ERROR: $f: apps/$dir is declared in backbar.yaml, so its only snippet is $dir.caddy, which render-backbar-compose.py writes" >&2
        exit 1
      fi
      backbar_copies+=("$dir")
    else
      snippets+=("$f")
    fi
  done < <(find "$repo_root/apps" -mindepth 2 -maxdepth 2 -type f -name '*.caddy' | sort)
fi

body="$(mktemp)"
trap 'rm -f "$body" "$out_file.tmp"' EXIT

if [[ ${#snippets[@]} -gt 0 ]]; then
  awk -v root="$repo_root/" -v contract="$contract" '
    function err(file, n, msg) {
      printf "ERROR: %s:%d: %s\n", file, n, msg > "/dev/stderr"
      bad = 1
    }
    function valid_name(s) { return s ~ /^[a-z0-9_-]+$/ && length(s) <= 64 }
    # A manifest pattern: "*", an exact path, or a prefix ending in "*".
    function valid_pattern(s,    t) {
      if (s == "*") { return 1 }
      t = s; sub(/\*$/, "", t)
      # Normal paths only: no empty, "." or ".." segment, which Caddy never
      # matches as written, so such a pattern would say nothing true.
      if (t ~ /\/\// || t ~ /\/\.\.?(\/|$)/) { return 0 }
      return substr(s, 1, 1) == "/" && t !~ /\*/ && s !~ /[[:cntrl:][:space:]]/
    }
    # Pairs of <token> "<label>", as in the roles and card-pages markers.
    # Fills names[] and labels[], returns the count, or -1 if malformed.
    function pairs(text, names, labels,    n, m) {
      n = 0
      sub(/^[[:space:]]+/, "", text); sub(/[[:space:]]+$/, "", text)
      while (text != "") {
        if (!match(text, /^[^[:space:]"]+[[:space:]]+"[^"\t]*"/)) { return -1 }
        m = substr(text, 1, RLENGTH)
        text = substr(text, RLENGTH + 1)
        if (text != "" && text !~ /^[[:space:]]/) { return -1 }
        sub(/^[[:space:]]+/, "", text)
        n++
        names[n] = m; sub(/[[:space:]].*/, "", names[n])
        labels[n] = m; sub(/^[^"]*"/, "", labels[n]); sub(/"$/, "", labels[n])
        sub(/^[[:space:]]+/, "", labels[n]); sub(/[[:space:]]+$/, "", labels[n])
        if (labels[n] == "") { return -1 }
      }
      return n
    }
    function marker(trimmed, n,    text, k, nm, lb, cnt) {
      if (trimmed ~ /scaffold-roles:/) {
        text = trimmed; sub(/.*scaffold-roles:/, "", text)
        cnt = pairs(text, nm, lb)
        if (cnt <= 0) { err(FILENAME, n, "the marker must read: # scaffold-roles: <role> \"<Label>\" ..."); return }
        for (k = 1; k <= cnt; k++) {
          if (!valid_name(nm[k])) { err(FILENAME, n, "role \"" nm[k] "\" must be lower-case letters, digits, - or _"); continue }
          if (nm[k] == "user") { err(FILENAME, n, "the user role is always declared, with the label \"User\"; list only the other roles"); continue }
          if (nm[k] in role_label) { err(FILENAME, n, "role \"" nm[k] "\" is declared twice"); continue }
          role_label[nm[k]] = lb[k]; nroles++; role_order[nroles] = nm[k]
        }
        has_marker = 1; if (!marker_line) { marker_line = n }
      } else if (trimmed ~ /scaffold-card-pages:/) {
        text = trimmed; sub(/.*scaffold-card-pages:/, "", text)
        cnt = pairs(text, nm, lb)
        if (cnt <= 0) { err(FILENAME, n, "the marker must read: # scaffold-card-pages: <path> \"<Label>\" ..."); return }
        for (k = 1; k <= cnt; k++) { ncards++; card_path[ncards] = nm[k]; card_label[ncards] = lb[k]; card_line[ncards] = n }
        has_marker = 1; if (!marker_line) { marker_line = n }
      } else if (trimmed ~ /scaffold-card-roles:/) {
        text = trimmed; sub(/.*scaffold-card-roles:/, "", text)
        sub(/^[[:space:]]+/, "", text); sub(/[[:space:]]+$/, "", text)
        cnt = split(text, nm, /[[:space:]]+/)
        if (text == "" || cnt <= 0) { err(FILENAME, n, "the marker must read: # scaffold-card-roles: <role> ..."); return }
        for (k = 1; k <= cnt; k++) {
          if (!valid_name(nm[k])) { err(FILENAME, n, "card role \"" nm[k] "\" must be lower-case letters, digits, - or _"); continue }
          if (nm[k] == "user") { err(FILENAME, n, "the user role cannot be a card role: a card may hold the user role, but people hold it too"); continue }
          if (nm[k] in card_role) { err(FILENAME, n, "card role \"" nm[k] "\" is named twice"); continue }
          card_role[nm[k]] = n; ncardroles++; card_role_order[ncardroles] = nm[k]
        }
        has_marker = 1; if (!marker_line) { marker_line = n }
      } else if (trimmed ~ /scaffold-(team|tenant)([^a-z-]|$)/) {  # retired-term-ok: the older name
        err(FILENAME, n, "teams have been removed from Backbar, so delete the scaffold-team marker and run a separate copy of the app for each group that needs its own records"); return
      } else if (trimmed ~ /scaffold-app:/) {
        text = trimmed; sub(/.*scaffold-app:[[:space:]]*/, "", text); sub(/[[:space:]]+$/, "", text)
        if (!valid_name(text)) { err(FILENAME, n, "the marker must read: # scaffold-app: <app>, with the app name in lower-case letters, digits, - or _"); return }
        if (decl_app != "") { err(FILENAME, n, "the app is named twice"); return }
        decl_app = text; decl_app_line = n
        has_marker = 1; if (!marker_line) { marker_line = n }
      } else if (trimmed ~ /scaffold-app-label:/) {
        text = trimmed; sub(/.*scaffold-app-label:[[:space:]]*/, "", text); sub(/[[:space:]]+$/, "", text)
        if (text !~ /^"[^"\t]+"$/) { err(FILENAME, n, "the marker must read: # scaffold-app-label: \"<Label>\""); return }
        if (app_label != "") { err(FILENAME, n, "the app label is declared twice"); return }
        app_label = substr(text, 2, length(text) - 2)
        has_marker = 1; if (!marker_line) { marker_line = n }
      }
    }
    function is_app_marker(t) { return t ~ /scaffold-(app|roles|card-pages|card-roles|app-label):/ || t ~ /^#[[:space:]]*scaffold-(team|tenant)([^a-z-]|$)/ }  # retired-term-ok: the old name
    function reset_site(    k) {
      split("", role_label); split("", role_order); nroles = 0
      split("", card_path); split("", card_label); split("", card_line); ncards = 0
      split("", card_role); split("", card_role_order); ncardroles = 0
      split("", mkind); split("", mpats)
      split("", h_line); split("", h_spec); split("", h_open); split("", h_reason); split("", h_mpaths); split("", h_nested)
      split("", h_app); split("", h_role); split("", h_guard_line); nh = 0
      split("", ask_kind); split("", ask_value); split("", ask_line); nask = 0
      app_label = ""; has_marker = 0; marker_line = 0; decl_app = ""; decl_app_line = 0
      top_app = ""; top_role = ""; top_line = 0; top_open_line = 0; route_line = 0
      fwd_line = 0; cur = 0; in_errors = 0; pending_open = 0
    }
    # The guard line: import role "<app>" "<role>" <upstream>; the gate
    # written out in a route, import auth_gate_role "<app>" "<role>"; the
    # gate in front of a site handler, import role_gate (or
    # role_gate_person) "<app>" "<role>";
    # or import role_redir "<app>" "<role>" "<target>". Sets g_app and
    # g_role, or reports the malformed line.
    function guard(trimmed, n,    p, k) {
      k = split(trimmed, p, "\"")
      if (trimmed ~ /^import (auth_gate_role|role_gate|role_gate_person)([[:space:]]|$)/) {
        g_kind = trimmed; sub(/^import[[:space:]]+/, "", g_kind); sub(/[[:space:]].*/, "", g_kind)
        if (k != 5 || p[1] !~ /^import (auth_gate_role|role_gate|role_gate_person)[[:space:]]+$/ || p[3] !~ /^[[:space:]]+$/ || p[5] != "") {
          err(FILENAME, n, "the gate must read import " g_kind " \"<app>\" \"<role>\"")
          return 0
        }
      } else if (trimmed ~ /^import role_redir([[:space:]]|$)/) {
        if (k != 7 || p[1] !~ /^import role_redir[[:space:]]+$/ || p[3] !~ /^[[:space:]]+$/ || p[5] !~ /^[[:space:]]+$/ || p[6] !~ /[^[:space:]]/ || p[7] != "") {
          err(FILENAME, n, "the guard must read import role_redir \"<app>\" \"<role>\" \"<target>\"")
          return 0
        }
      } else if (k < 5 || p[1] !~ /^import role[[:space:]]+$/ || p[3] !~ /^[[:space:]]+$/ || p[5] !~ /^[[:space:]]+[^[:space:]]/) {
        err(FILENAME, n, "the guard must read import role \"<app>\" \"<role>\" <upstream>")
        return 0
      }
      g_app = p[2]; g_role = p[4]
      if (!valid_name(g_app) || !valid_name(g_role)) {
        err(FILENAME, n, "app \"" g_app "\" and role \"" g_role "\" must be lower-case letters, digits, - or _")
        return 0
      }
      return 1
    }
    # The patterns a handle answers, from its matcher; "" with an error
    # reported when the manifest cannot say.
    function patterns(i,    spec, name, out, k, n, t) {
      spec = h_spec[i]
      if (spec == "" || spec == "*") { return "*" }
      if (substr(spec, 1, 1) == "@") {
        name = spec
        if (!(name in mkind)) {
          err(FILENAME, h_line[i], "matcher " name " is not defined on one line in this site, so the manifest cannot say which paths this handle answers; define it here as \"" name " path ...\"")
          return ""
        }
        if (mkind[name] == "path") {
          spec = mpats[name]
        } else if (mkind[name] == "path_regexp") {
          err(FILENAME, h_line[i], "in a site guarded by app roles, a handle cannot use a path_regexp matcher, because Caddy may answer more paths than the manifest lists; name the paths in a path matcher instead (" name " path /exact /prefix/*)")
          return ""
        } else {
          err(FILENAME, h_line[i], "in a site guarded by app roles, a handle needs a path matcher, so the manifest can say which paths it answers; " name " is a " mkind[name] " matcher")
          return ""
        }
      }
      n = split(spec, t, /[[:space:]]+/); out = ""
      for (k = 1; k <= n; k++) {
        if (t[k] == "") { continue }
        if (!valid_pattern(t[k])) {
          err(FILENAME, h_line[i], "path \"" t[k] "\" cannot be written in the app-roles manifest: use an exact path, or a prefix ending in *")
          return ""
        }
        out = out (out == "" ? "" : " ") t[k]
      }
      return out
    }
    # The decision the gateway makes (roles.App.Decide): an exact pattern
    # first, then the longest prefix, then "*". Returns the line index.
    function decide(path,    i, k, n, t, s, best, score, pre) {
      best = 0; score = -1
      for (i = 1; i <= nl; i++) {
        n = split(l_pats[i], t, " ")
        for (k = 1; k <= n; k++) {
          s = -1
          if (t[k] == "*") { s = 0 }
          else if (t[k] ~ /\*$/) { pre = substr(t[k], 1, length(t[k]) - 1); if (substr(path, 1, length(pre)) == pre) { s = 1 + length(pre) } }
          else if (t[k] == path) { s = 1048576 }
          if (s > score) { score = s; best = i }
        }
      }
      return best
    }
    function add_line(kind, pats, value, n,    k, t, m) {
      m = split(pats, t, " ")
      for (k = 1; k <= m; k++) {
        if (t[k] in pat_line) { err(FILENAME, n, "path " t[k] " is already decided at line " pat_line[t[k]]); return }
      }
      for (k = 1; k <= m; k++) { pat_line[t[k]] = n }
      nl++; l_kind[nl] = kind; l_pats[nl] = pats; l_value[nl] = value; l_line[nl] = n
    }
    # Whether Caddy could match one path against both patterns. The Caddy path
    # matcher ignores case, so the comparison does too; "*" is the catch-all,
    # which Caddy always tries last.
    function overlap(a, b,    pa, pb) {
      if (a == "*" || b == "*") { return 0 }
      a = tolower(a); b = tolower(b)
      pa = (a ~ /\*$/) ? substr(a, 1, length(a) - 1) : ""
      pb = (b ~ /\*$/) ? substr(b, 1, length(b) - 1) : ""
      if (pa == "" && pb == "") { return a == b }
      if (pa == "") { return substr(a, 1, length(pb)) == pb }
      if (pb == "") { return substr(b, 1, length(pa)) == pa }
      return substr(pa, 1, length(pb)) == pb || substr(pb, 1, length(pa)) == pa
    }
    # Whether pattern p is on a @path line with the role of line i.
    function same_role(p, i,    j, m, u, k) {
      for (j = 1; j <= nl; j++) {
        if (l_kind[j] != "@path" || l_value[j] != l_value[i]) { continue }
        m = split(l_pats[j], u, " ")
        for (k = 1; k <= m; k++) { if (u[k] == p) { return 1 } }
      }
      return 0
    }
    function decision(i) { return l_kind[i] == "@open" ? "open" : "the " l_value[i] " role" }
    function finish_site(    i, j, m, q, u, app, guarded, has_user, pats, buf, k, n, t, d, open_rest) {
      app = ""; guarded = 0; has_user = 0
      if (top_app != "") { app = top_app; guarded = 1 }
      for (i = 1; i <= nh; i++) {
        if (h_app[i] == "") { continue }
        guarded = 1
        if (app == "") { app = h_app[i] }
        else if (h_app[i] != app) { err(FILENAME, h_guard_line[i], "site " site_addr " guards with two apps, \"" app "\" and \"" h_app[i] "\"; one site block is one app") }
      }
      if (!guarded) {
        if (nask) { err(FILENAME, ask_line[1], "site " site_addr " sends " ask_kind[1] " to the gateway but has no import role guard") }
        if (has_marker) { err(FILENAME, marker_line, "site " site_addr " carries an app-roles marker but has no import role guard") }
        return
      }
      if (decl_app != "" && decl_app != app) {
        err(FILENAME, decl_app_line, "# scaffold-app: names app \"" decl_app "\", but site " site_addr " guards with app \"" app "\"")
      }
      if (route_line) {
        err(FILENAME, route_line, "in site " site_addr ", which is guarded by app roles, a route block at the top level runs after every handle whatever its path, so the manifest cannot say which paths it decides; write it as a handle with the same matcher (a route inside a handle is fine)")
      }
      if (fwd_line) {
        err(FILENAME, fwd_line, "site " site_addr " mixes import role with forward_auth, which names no app, so the manifest cannot say who may reach it; guard the whole site by app role")
      }
      if (app in app_file) {
        err(FILENAME, site_line, "app \"" app "\" is already declared by the site at " app_file[app] ":" app_line[app] "; one app is one site block (list several addresses on it to serve more hosts)")
        return
      }
      app_file[app] = FILENAME; app_line[app] = site_line
      # The roles each guard names must be declared.
      if (top_app != "") {
        if (top_role == "user") { has_user = 1 }
        else if (!(top_role in role_label)) { err(FILENAME, top_line, "role \"" top_role "\" is not declared for app \"" app "\": declare it above the site with # scaffold-roles: " top_role " \"<Label>\"") }
      }
      for (i = 1; i <= nh; i++) {
        if (h_app[i] == "") { continue }
        if (h_role[i] == "user") { has_user = 1 }
        else if (!(h_role[i] in role_label)) { err(FILENAME, h_guard_line[i], "role \"" h_role[i] "\" is not declared for app \"" app "\": declare it above the site with # scaffold-roles: " h_role[i] " \"<Label>\"") }
      }
      # A cookie-optional verify on an open path asks about this app, and
      # about a role it declares.
      for (k = 1; k <= nask; k++) {
        if (ask_kind[k] == "X-Auth-App" && ask_value[k] != app) { err(FILENAME, ask_line[k], "X-Auth-App names app \"" ask_value[k] "\", but site " site_addr " is app \"" app "\"") }
        if (ask_kind[k] == "X-Auth-Role" && ask_value[k] != "user" && !(ask_value[k] in role_label)) { err(FILENAME, ask_line[k], "X-Auth-Role names role \"" ask_value[k] "\", which app \"" app "\" does not declare") }
      }
      if (!has_user) {
        err(FILENAME, site_line, "app \"" app "\" has role guards but none for the user role: guard the paths every signed-in user may open with import role \"" app "\" \"user\" <upstream>")
      }
      if (top_open_line) {
        err(FILENAME, top_open_line, "an open-path marker at the top level of site " site_addr " would open every path of app \"" app "\" that no handle names; give the open paths their own handle and matcher, or, if every path no other handle names is public, put the directive in a catch-all handle with the marker \"# scaffold-lint: open-path -- /*: <reason>\"")
      }
      # A role guard expands to a route, and Caddy sorts handle, handle_path
      # and invoke ahead of route inside a block, so anything nested that way
      # in a guarded handle answers before the gate does.
      for (i = 1; i <= nh; i++) {
        if (h_app[i] != "" && h_nested[i]) {
          err(FILENAME, h_nested[i], "this block sits inside a handle guarded by import role (line " h_guard_line[i] "), but Caddy runs a nested handle, handle_path or invoke before the gate, so it would answer without one; give these paths a top-level handle of their own with the guard inside it")
        }
      }
      # The path lines, in the order of the handles.
      split("", pat_line); split("", l_kind); split("", l_pats); split("", l_value); split("", l_line); nl = 0
      for (i = 1; i <= nh; i++) {
        if (h_app[i] != "" && h_open[i]) {
          err(FILENAME, h_line[i], "this handle carries both a role guard and an open-path marker; a path is either guarded or open")
          continue
        }
        # A catch-all handle may be open only when its marker names the
        # whole site outright, "/*" or "*": a public site with protected
        # sections. Any other list would open more than it says.
        if (h_open[i] && (h_spec[i] == "" || h_spec[i] == "*")) {
          if (h_mpaths[i] != "/*" && h_mpaths[i] != "*") {
            err(FILENAME, h_line[i], "an open-path marker on a catch-all handle would open every path of app \"" app "\" that no other handle names, but it lists \"" h_mpaths[i] "\"; give those paths their own matcher, or, if every path no other handle names is public, write the marker as \"# scaffold-lint: open-path -- /*: <reason>\"")
            continue
          }
          add_line("@open", "*", h_reason[i], h_line[i])
          continue
        }
        if (h_app[i] == "" && !h_open[i]) { continue }
        pats = patterns(i)
        if (pats == "") { continue }
        if (h_open[i]) { add_line("@open", pats, h_reason[i], h_line[i]) }
        else { add_line("@path", pats, h_role[i], h_guard_line[i]) }
      }
      if (top_app != "") { add_line("@path", "*", top_role, top_line) }
      # With the catch-all open, a guarded exact path P leaves P/ and the
      # paths below it to the catch-all, which a file server or an app may
      # answer as the same page or directory. The paths below must be
      # guarded by the same role.
      open_rest = 0
      for (i = 1; i <= nl; i++) { if (l_kind[i] == "@open" && l_pats[i] == "*") { open_rest = 1 } }
      for (i = 1; open_rest && i <= nl; i++) {
        if (l_kind[i] != "@path") { continue }
        n = split(l_pats[i], t, " ")
        for (k = 1; k <= n; k++) {
          if (t[k] == "*" || t[k] ~ /\*$/) { continue }
          q = (t[k] ~ /\/$/) ? t[k] "*" : t[k] "/*"
          if (!(same_role(q, i) || (t[k] !~ /\/$/ && same_role(t[k] "*", i)))) {
            err(FILENAME, l_line[i], "guarded path " t[k] " is exact, but the open catch-all of site " site_addr " would answer " (t[k] ~ /\/$/ ? "" : t[k] "/ and ") "every path below it; add " q " to the same guarded matcher")
          }
        }
      }
      # Caddy does not always try the more specific of two handles first: it
      # sorts handles by path length only when both have a single path, and
      # keeps the written order otherwise, so the manifest cannot know which
      # of two overlapping handles Caddy picks. Overlapping handles must
      # therefore decide the same way.
      for (i = 1; i <= nl; i++) {
        n = split(l_pats[i], t, " ")
        for (j = i + 1; j <= nl; j++) {
          if (decision(i) == decision(j)) { continue }
          m = split(l_pats[j], u, " ")
          for (k = 1; k <= n; k++) {
            for (q = 1; q <= m; q++) {
              if (overlap(t[k], u[q])) {
                err(FILENAME, l_line[j], "path " u[q] " overlaps " t[k] " at line " l_line[i] ", and the two handles decide differently (" decision(j) " here, " decision(i) " there); Caddy does not always try the more specific handle first, so in a site guarded by app roles two handles whose paths overlap must decide the same way: move one path out from under the other, or give both handles the same guard")
                k = n; q = m
              }
            }
          }
        }
      }
      # Card pages: exact paths that a user-guarded line decides.
      for (k = 1; k <= ncards; k++) {
        if (!valid_pattern(card_path[k]) || card_path[k] ~ /\*/) {
          err(FILENAME, card_line[k], "card page \"" card_path[k] "\" must be an exact path")
          continue
        }
        for (i = 1; i < k; i++) { if (card_path[i] == card_path[k]) { err(FILENAME, card_line[k], "card page " card_path[k] " is declared twice") } }
        d = decide(card_path[k])
        if (d == 0 || l_kind[d] != "@path" || (l_value[d] != "user" && !(l_value[d] in card_role))) {
          err(FILENAME, card_line[k], "card page " card_path[k] " is not under a path guarded by import role \"" app "\" \"user\" or by a card role; a break-glass card holds only the user role or a card role" (d == 0 ? "" : (l_kind[d] == "@open" ? " (an open path decides it)" : " (the " l_value[d] " role decides it)")))
        }
      }
      # Card roles must be declared roles. Their paths stay apart from every
      # other role by the overlap rule above; a role that was ordinary and
      # becomes a card role is refused from history, by the CI step
      # check-card-roles.sh, since one snippet cannot show it.
      for (k = 1; k <= ncardroles; k++) {
        q = card_role_order[k]
        if (!(q in role_label)) { err(FILENAME, card_role[q], "card role \"" q "\" is not declared for app \"" app "\": declare it in # scaffold-roles: " q " \"<Label>\"") }
      }
      # The records.
      buf = records(app)
      for (i = 1; i <= nl; i++) { buf = buf l_kind[i] "\t" app "\t" l_pats[i] "\t" l_value[i] "\n" }
      for (k = 1; k <= ncards; k++) { buf = buf "@card-page\t" app "\t" card_path[k] "\t" card_label[k] "\n" }
      for (k = 1; k <= ncardroles; k++) { buf = buf "@card-role\t" app "\t" card_role_order[k] "\n" }
      napps++; out[napps] = buf
    }
    # The role lines, @label and @source of the app this site declares.
    function records(app,    buf, k, label, src) {
      label = app_label
      if (label == "") { label = app; gsub(/[-_]/, " ", label); label = toupper(substr(label, 1, 1)) substr(label, 2) }
      buf = app "\tuser\tUser\t" site_addr "\n"
      for (k = 1; k <= nroles; k++) { buf = buf app "\t" role_order[k] "\t" role_label[role_order[k]] "\t" site_addr "\n" }
      src = FILENAME; if (index(src, root) == 1) { src = substr(src, length(root) + 1) }
      return buf "@label\t" app "\t" label "\n@source\t" app "\t" src "\n"
    }
    # Markers left over after the last site of a file belong to no site.
    function flush_pending(    k) {
      for (k = 1; k <= pend_n; k++) { err(pend_file, pend_line[k], "an app-roles marker belongs just above a site address or inside its block") }
      pend_n = 0
    }
    FNR == 1 {
      flush_pending()
      depth = 0; in_site = 0; split("", pend_text); split("", pend_line)
    }
    {
      line = $0
      trimmed = line; sub(/^[[:space:]]*/, "", trimmed); sub(/[[:space:]]+$/, "", trimmed)
      comment = (substr(trimmed, 1, 1) == "#")
      opens = comment ? 0 : gsub(/\{/, "{", line)
      closes = comment ? 0 : gsub(/\}/, "}", line)

      if (depth == 0) {
        if (comment) {
          if (is_app_marker(trimmed)) { pend_n++; pend_text[pend_n] = trimmed; pend_line[pend_n] = FNR; pend_file = FILENAME }
        } else if (trimmed != "") {
          if (line ~ /\{[[:space:]]*$/ && substr(trimmed, 1, 1) != "(") {
            in_site = 1; site_line = FNR
            site_addr = trimmed; sub(/[[:space:]]*\{$/, "", site_addr)
            gsub(/[[:space:]]*,[[:space:]]*/, ",", site_addr)
            na = split(site_addr, addrs, ","); site_addr = ""
            for (k = 1; k <= na; k++) { sub(/^https?:\/\//, "", addrs[k]); site_addr = site_addr (k > 1 ? "," : "") addrs[k] }
            reset_site()
            for (k = 1; k <= pend_n; k++) { marker(pend_text[k], pend_line[k]) }
          } else {
            flush_pending()
          }
          pend_n = 0
        }
      } else if (in_site) {
        if (comment) {
          if (is_app_marker(trimmed)) { marker(trimmed, FNR) }
          if (trimmed ~ /scaffold-lint: open-path/ && !in_errors) {
            mt = trimmed; sub(/.*scaffold-lint: open-path[[:space:]]*(--)?[[:space:]]*/, "", mt)
            mpaths = mt; sub(/:.*/, "", mpaths); sub(/^[[:space:]]+/, "", mpaths); sub(/[[:space:]]+$/, "", mpaths)
            reason = mt; sub(/^[^:]*:[[:space:]]*/, "", reason); gsub(/\t/, " ", reason)
            if (cur) { h_open[cur] = 1; h_reason[cur] = reason; h_mpaths[cur] = mpaths }
            else { pending_open = FNR; p_reason = reason; p_mpaths = mpaths }
          }
        } else if (trimmed != "") {
          if (trimmed ~ /^forward_auth([[:space:]]|\{|$)/) {
            if (!fwd_line) { fwd_line = FNR }
          }
          # header_up X-Auth-App "<app>" or X-Auth-Role "<role>": a
          # cookie-optional verify, checked when the site closes.
          if (trimmed ~ /^header_up X-Auth-(App|Role)[[:space:]]/) {
            nask++; ask_line[nask] = FNR
            ask_kind[nask] = trimmed; sub(/^header_up[[:space:]]+/, "", ask_kind[nask]); sub(/[[:space:]].*/, "", ask_kind[nask])
            ask_value[nask] = trimmed; sub(/^header_up[[:space:]]+[^[:space:]]+[[:space:]]+/, "", ask_value[nask]); gsub(/"/, "", ask_value[nask])
          }
          if (depth == 1) {
            if (substr(trimmed, 1, 1) == "@") {
              mname = trimmed; sub(/[[:space:]].*/, "", mname)
              rest = trimmed; sub(/^@[^[:space:]]+[[:space:]]*/, "", rest)
              if (rest ~ /^\{/ ) { mkind[mname] = "block" }
              else if (rest ~ /^path[[:space:]]/) { mkind[mname] = "path"; mpats[mname] = rest; sub(/^path[[:space:]]+/, "", mpats[mname]) }
              else { k2 = rest; sub(/[[:space:]].*/, "", k2); mkind[mname] = k2 }
            } else if (trimmed ~ /^handle_errors([[:space:]]|\{)/ && line ~ /\{[[:space:]]*$/) {
              in_errors = 1; pending_open = 0
            } else if (trimmed ~ /^(handle|handle_path|route)([[:space:]]|\{)/ && line ~ /\{[[:space:]]*$/) {
              nh++; cur = nh; h_line[nh] = FNR
              if (trimmed ~ /^route/ && !route_line) { route_line = FNR }
              spec = trimmed; sub(/^[a-z_]+[[:space:]]*/, "", spec); sub(/[[:space:]]*\{$/, "", spec)
              h_spec[nh] = spec; h_app[nh] = ""
              if (pending_open) { h_open[nh] = 1; h_reason[nh] = p_reason; h_mpaths[nh] = p_mpaths; pending_open = 0 }
            } else if (trimmed ~ /^import (role|role_gate|role_gate_person|role_redir|auth_gate_role)([[:space:]]|$)/) {
              if (guard(trimmed, FNR)) {
                if (top_app != "") { err(FILENAME, FNR, "a second role guard at the top level of the site") }
                else { top_app = g_app; top_role = g_role; top_line = FNR }
              }
              pending_open = 0
            } else {
              if (pending_open) { top_open_line = pending_open; pending_open = 0 }
            }
          } else if (cur && !in_errors && (trimmed ~ /^(handle|handle_path)([[:space:]]|\{)/ && line ~ /\{[[:space:]]*$/ || trimmed ~ /^invoke([[:space:]]|$)/)) {
            # Caddy sorts a nested handle, handle_path or invoke ahead of the
            # route a role guard expands to; checked when the site closes.
            if (!h_nested[cur]) { h_nested[cur] = FNR }
          } else if (cur && !in_errors && trimmed ~ /^import (role|role_gate|role_gate_person|role_redir|auth_gate_role)([[:space:]]|$)/) {
            if (guard(trimmed, FNR)) {
              if (h_app[cur] != "") { err(FILENAME, FNR, "a second role guard in one handle; give each role its own handle") }
              else { h_app[cur] = g_app; h_role[cur] = g_role; h_guard_line[cur] = FNR }
            }
          }
        }
      }

      depth += opens - closes
      if (in_site && depth <= 1) { cur = 0; in_errors = 0 }
      if (in_site && depth == 0 && FNR != site_line) {
        finish_site(); in_site = 0
      }
    }
    END {
      flush_pending()
      if (bad) { exit 1 }
      for (i = 1; i <= napps; i++) { printf "%s%s", (i > 1 ? "\n" : ""), out[i] }
    }
  ' "${snippets[@]}" > "$body"
fi
for copy in "${backbar_copies[@]+"${backbar_copies[@]}"}"; do
  [[ -s "$body" ]] && printf '\n' >> "$body"
  python3 -I -B "$script_dir/../scripts/server/backbarproxy.py" --manifest "$repo_root" "$copy" >> "$body"
done

{
  printf '# Generated by scaffold/docker/render-app-roles.sh; do not edit.\n'
  printf '# The app-roles manifest (APP_ROLES_FILE): each app'\''s roles, the paths that\n'
  printf '# need each role, the paths open by design and the pages a break-glass card\n'
  printf '# may open. Fields are separated by one TAB; the gateway'\''s\n'
  printf '# internal/roles/manifest.go describes the format.\n'
  if [[ -n "$contract" ]]; then printf '@contract\t%s\n' "$contract"; fi
  if [[ -s "$body" ]]; then printf '\n'; cat "$body"; fi
} > "$out_file.tmp"
mv "$out_file.tmp" "$out_file"
