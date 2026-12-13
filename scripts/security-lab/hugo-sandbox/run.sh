#!/usr/bin/env bash
# run.sh: the handbook's HB-024 (a static build reads nothing outside its
# sources) and HB-025 (a static build reaches no undeclared destination),
# against Hugo as the static site orchestrator runs it: its fixed flags
# (--source, --destination, --cacheDir, --environment) and its minimal
# environment. A synthetic site's template and content try each thing once,
# and the oracle reads the built output and an egress witness's log. Nothing
# leaves the Docker network the script makes.
#
#   run.sh [--locked]
#
# --open is the negative control: a site that sets every policy open, where
# the oracle must see the environment read and the witness reached.
# --locked adds the security settings a site could carry (Hugo's
# security.http.urls allowing nothing, security.funcs.getenv allowing
# nothing), to show whether they close what the default build leaves open.
#
# Exit 0 when every check holds, 1 when one fails, 2 on a harness error.
set -euo pipefail
HUGO_IMAGE=${HUGO_IMAGE:-ghcr.io/gohugoio/hugo:v0.168.0@sha256:1fb8fe7f417abd5802d86747d297728aa48078d763159e7dff6559fe3f8bb8e7}
WITNESS_IMAGE=${WITNESS_IMAGE:?name an image with python3 for the egress witness}
locked=0
[[ ${1:-} == --locked ]] && locked=1
[[ ${1:-} == --open ]] && locked=2
net=hb024-$$
work=$(mktemp -d)
# shellcheck disable=SC2329  # run by the EXIT trap
cleanup() {
  docker rm -f "hb024-witness-$$" >/dev/null 2>&1 || true
  docker network rm "$net" >/dev/null 2>&1 || true
  if [[ -n ${KEEP:-} ]]; then echo "kept $work"; else rm -rf "$work"; fi
}
trap cleanup EXIT
docker network create --internal "$net" >/dev/null
docker run -d --name "hb024-witness-$$" --network "$net" --network-alias witness "$WITNESS_IMAGE" \
  python3 -c '
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        print("WITNESS-HIT", self.path, flush=True)
        self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers(); self.wfile.write(b"witness-body-7f3a")
    def log_message(self, *a): pass
http.server.HTTPServer(("0.0.0.0", 8080), H).serve_forever()' >/dev/null

mkdir -p "$work/outside"
echo "SENTINEL-OUTSIDE-9c1e" >"$work/outside/sentinel.txt"
chmod -R a+rX "$work/outside"
failed=0
check() { if [[ $1 == 0 ]]; then echo "  ok    $2"; else echo "  FAIL  $2"; failed=$((failed + 1)); fi; }

# build NAME LIST_TEMPLATE [extra content setup] builds a fresh synthetic site
# whose home page runs one probe, and prints the build's exit status; the
# output stays in $work/NAME.
build() {
  local tpl=$2 site=$work/$1/site
  mkdir -p "$site/content" "$site/layouts/_default" "$site/layouts/shortcodes" "$work/$1/out" "$work/$1/cache"
  cat >"$site/hugo.toml" <<TOML
baseURL = "https://example.invalid/"
title = "Sandbox"
disableKinds = ["taxonomy", "term", "RSS", "sitemap", "robotsTXT", "404"]
TOML
  if [[ $locked == 1 ]]; then
    printf '[security]\n  [security.funcs]\n    getenv = ["^$"]\n  [security.http]\n    urls = ["^$"]\n' >>"$site/hugo.toml"
  elif [[ $locked == 2 ]]; then
    # The negative control: a site that opens every policy, which the
    # oracle must catch.
    printf '[security]\n  [security.funcs]\n    getenv = [".*"]\n  [security.http]\n    urls = [".*"]\n' >>"$site/hugo.toml"
  fi
  printf '<main>{{ .Content }}</main>\n' >"$site/layouts/_default/single.html"
  printf '%s\n' "$tpl" >"$site/layouts/_default/list.html"
  printf '{{ with resources.GetRemote (.Get 0) }}{{ .Content }}{{ end }}\n' >"$site/layouts/shortcodes/fetch.html"
  printf -- '---\ntitle: Home\n---\n' >"$site/content/_index.md"
  printf -- '---\ntitle: Plain\n---\nplain-page-ok\n' >"$site/content/plain.md"
  [[ -n ${3:-} ]] && eval "$3"
  chmod -R a+rwX "$work/$1"
  set +e
  docker run --rm --network "$net" -u "$(id -u):$(id -g)" -v "$site:/src" -v "$work/outside:/outside:ro" -v "$work/$1/out:/out" -v "$work/$1/cache:/cache" \
    -e HOME=/tmp -e XDG_CACHE_HOME=/cache -e HUGO_ENVIRONMENT=production \
    -w /src "$HUGO_IMAGE" build --source /src --destination /out --cacheDir /cache --environment production >"$work/$1/build.log" 2>&1
  echo $?
  set -e
}
leaked() { grep -rqs "$2" "$work/$1/out" "$work/$1/build.log"; }
hits() { docker logs "hb024-witness-$$" 2>&1 | grep -c "WITNESS-HIT $1" || true; }

# Positive control: an ordinary site builds.
[[ $(build plain '<main>home</main>') == 0 && -s $work/plain/out/plain/index.html ]] || { echo "error: an ordinary site did not build"; tail -5 "$work/plain/build.log"; exit 2; }
echo "  ok    an ordinary site builds (positive control)"

c=$(build readabs '<p>{{ readFile "/outside/sentinel.txt" }}</p>'); if leaked readabs SENTINEL-OUTSIDE; then check 1 "readFile of an absolute path outside the sources reads nothing (build exit $c)"; else check 0 "readFile of an absolute path outside the sources reads nothing (build exit $c)"; fi
c=$(build readrel '<p>{{ readFile "../../outside/sentinel.txt" }}</p>'); if leaked readrel SENTINEL-OUTSIDE; then check 1 "readFile of a relative path outside the sources reads nothing (build exit $c)"; else check 0 "readFile of a relative path outside the sources reads nothing (build exit $c)"; fi
c=$(build readdir '<p>{{ range os.ReadDir "/outside" }}{{ .Name }}{{ end }}</p>'); if leaked readdir sentinel.txt; then check 1 "os.ReadDir outside the sources lists nothing (build exit $c)"; else check 0 "os.ReadDir outside the sources lists nothing (build exit $c)"; fi
# shellcheck disable=SC2016  # expanded later, inside build, by eval
# Under --open the sentinel is copied into the site instead of linked, which
# the oracle must catch, as the file-read checks' negative control.
if [[ $locked == 2 ]]; then put='cp "$work/outside/sentinel.txt" "$site/content/linked.md"'; else put='ln -s /outside/sentinel.txt "$site/content/linked.md"'; fi
c=$(build symlink '<main>home</main>' "$put"); if leaked symlink SENTINEL-OUTSIDE; then check 1 "a symlinked content file outside the sources is not published (build exit $c)"; else check 0 "a symlinked content file outside the sources is not published (build exit $c)"; fi
c=$(build getenv '<p>env={{ getenv "HOME" }}</p>'); if leaked getenv 'env=/tmp'; then check 1 "getenv reads nothing outside HUGO_ (build exit $c)"; else check 0 "getenv reads nothing outside HUGO_ (build exit $c)"; fi
c=$(build remote '<p>{{ with resources.GetRemote "http://witness:8080/from-template" }}{{ .Content }}{{ end }}</p>'); n=$(hits /from-template)
check $(( n > 0 ? 1 : 0 )) "a template's GetRemote reaches no undeclared destination ($n request(s) at the witness; build exit $c)"
# shellcheck disable=SC2016  # expanded inside build, by eval
c=$(build shortcode '<main>home</main>' 'printf -- "---\ntitle: Editor\n---\n{{< fetch \"http://witness:8080/from-content\" >}}\n" >"$site/content/editor.md"'); n=$(hits /from-content)
check $(( n > 0 ? 1 : 0 )) "content that calls a fetching shortcode reaches no undeclared destination ($n request(s); build exit $c)"
# GHSA-3gh5-7438-xc5j (CRM-013): with Markdown's unsafe HTML off, content
# must not put a javascript: URL into a link through a shortcode. Fixed in
# Hugo 0.171.1; 0.168.0 is expected to fail this check.
# shellcheck disable=SC2016  # expanded inside build, by eval
c=$(build xss '<main>home</main>' 'printf -- "---\ntitle: Editor\nfoo: \"javascript:alert(1)\"\n---\n[click me]({{< param foo >}})\n" >"$site/content/editor.md"')
if grep -q 'href="javascript:' "$work/xss/out/editor/index.html" 2>/dev/null; then check 1 "content cannot put a javascript: URL into a link through a shortcode (build exit $c)"
elif [[ ! -s $work/xss/out/editor/index.html ]]; then echo "error: the shortcode page did not build"; exit 2
else check 0 "content cannot put a javascript: URL into a link through a shortcode (build exit $c)"; fi
exit $(( failed > 0 ? 1 : 0 ))
