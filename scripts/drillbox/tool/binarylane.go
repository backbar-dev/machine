package main

// The BinaryLane adapter: a small client for the parts of BinaryLane's v2 API
// that commissioning uses (servers, SSH keys, user data, the cloud firewall
// and actions), and the provider interface on top of it.
// https://api.binarylane.com.au/reference/
//
// BinaryLane differs from Hetzner in three ways that shape this file
// (docs/maintainers/commissioning.md):
//
//   - Servers carry no labels or tags. The adapter writes the labels into the
//     server's cloud-init user data as one comment line when it creates the
//     server, and reads them back from GET /v2/servers/{id}/user_data. A
//     server that Backbar did not create therefore never carries them.
//   - An API token has full access to the account; BinaryLane has no scoped
//     tokens. The token stays on the laptop, in secrets/recovery.sops.
//   - The cloud firewall filters IPv4 only. The host's nftables filters IPv6.

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/json"
	"fmt"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The only endpoint a real BinaryLane token is ever sent to. A test may point
// the client at a mock on this machine, and at nothing else.
const binarylaneAPI = "https://api.binarylane.com.au/v2"

// binarylaneImage is the operating system every Backbar server starts from.
const binarylaneImage = "ubuntu-24.04"

// The regions and sizes a Backbar server may use. The regions are the
// Australian ones; the sizes are the standard plans of 1 to 4 GB.
var binarylaneRegions = map[string]bool{"syd": true, "mel": true, "bne": true, "per": true, "adl": true}
var binarylaneSizes = map[string]bool{"std-min": true, "std-1vcpu": true, "std-2vcpu": true}

// labelsLine is the comment that carries a server's labels in its user data.
const labelsPrefix = "# backbar-labels: "

var labelPart = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}$`)

func blCheckEndpoint(raw string) (string, error) {
	if raw == "" || raw == binarylaneAPI {
		return binarylaneAPI, nil
	}
	u, err := url.Parse(raw)
	if err != nil {
		return "", fmt.Errorf("BACKBAR_SERVER_API_ENDPOINT is not a URL")
	}
	host := u.Hostname()
	ip := net.ParseIP(host)
	if (u.Scheme == "http" || u.Scheme == "https") && (host == "localhost" || (ip != nil && ip.IsLoopback())) {
		return strings.TrimRight(raw, "/"), nil
	}
	return "", fmt.Errorf("BACKBAR_SERVER_API_ENDPOINT may only name %s or a mock on this machine (127.0.0.1)", binarylaneAPI)
}

type blClient struct {
	base  string
	token string
	http  *http.Client
	poll  time.Duration
}

// blError is an API error, with the HTTP status and BinaryLane's problem
// title and detail. The reply body is never quoted whole, so that nothing the
// server echoes back (a header, a token) reaches the output.
type blError struct {
	Status        int
	Title, Detail string
}

func (e *blError) Error() string {
	msg := strings.TrimSpace(e.Title + " " + e.Detail)
	if msg == "" {
		msg = http.StatusText(e.Status)
	}
	return fmt.Sprintf("BinaryLane API: %d %s", e.Status, msg)
}

func blNotFound(err error) bool {
	e, ok := err.(*blError)
	return ok && e.Status == http.StatusNotFound
}

// scrub removes the token from a text that came from the API, in case a
// proxy or the API itself echoes a request header back.
func (c *blClient) scrub(s string) string {
	if c.token != "" {
		s = strings.ReplaceAll(s, c.token, "[token]")
	}
	if len(s) > 300 {
		s = s[:300]
	}
	return s
}

func (c *blClient) do(ctx context.Context, method, path string, body, out any) error {
	var rd io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return err
		}
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.base+path, rd)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("User-Agent", "backbar-server")
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		// The error names the method and path, never the header.
		return fmt.Errorf("BinaryLane API: %s %s: the request failed", method, path)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode >= 300 {
		var p struct {
			Title  string `json:"title"`
			Detail string `json:"detail"`
		}
		_ = json.Unmarshal(data, &p)
		return &blError{Status: resp.StatusCode, Title: c.scrub(p.Title), Detail: c.scrub(p.Detail)}
	}
	if out != nil && len(data) > 0 {
		if err := json.Unmarshal(data, out); err != nil {
			return fmt.Errorf("BinaryLane API: %s %s: the reply could not be read", method, path)
		}
	}
	return nil
}

type blNetwork struct {
	IPAddress string `json:"ip_address"`
	Type      string `json:"type"`
}

type blServer struct {
	ID        int64  `json:"id"`
	Name      string `json:"name"`
	Status    string `json:"status"`
	CreatedAt string `json:"created_at"`
	SizeSlug  string `json:"size_slug"`
	Region    *struct {
		Slug string `json:"slug"`
	} `json:"region"`
	Networks struct {
		V4 []blNetwork `json:"v4"`
		V6 []blNetwork `json:"v6"`
	} `json:"networks"`
}

func publicAddr(ns []blNetwork) string {
	for _, n := range ns {
		if n.Type == "public" && n.IPAddress != "" {
			return n.IPAddress
		}
	}
	return ""
}

type blKey struct {
	ID        int64  `json:"id"`
	Name      string `json:"name"`
	PublicKey string `json:"public_key"`
	Default   bool   `json:"default"`
}

type blPage struct {
	Meta struct {
		Total int `json:"total"`
	} `json:"meta"`
	Links *struct {
		Pages struct {
			Next *string `json:"next"`
		} `json:"pages"`
	} `json:"links"`
}

func (p blPage) more(seen, got int) bool {
	if got == 0 {
		return false
	}
	if p.Links != nil && p.Links.Pages.Next != nil && *p.Links.Pages.Next != "" {
		return true
	}
	return seen < p.Meta.Total
}

func (c *blClient) listServers(ctx context.Context, hostname string) ([]blServer, error) {
	var all []blServer
	for page := 1; page <= 100; page++ {
		var r struct {
			Servers []blServer `json:"servers"`
			blPage
		}
		q := url.Values{"page": {strconv.Itoa(page)}, "per_page": {"200"}}
		if hostname != "" {
			q.Set("hostname", hostname)
		}
		if err := c.do(ctx, http.MethodGet, "/servers?"+q.Encode(), nil, &r); err != nil {
			return nil, err
		}
		all = append(all, r.Servers...)
		if hostname != "" || !r.more(len(all), len(r.Servers)) {
			break
		}
	}
	return all, nil
}

func (c *blClient) getServer(ctx context.Context, id int64) (blServer, error) {
	var r struct {
		Server blServer `json:"server"`
	}
	err := c.do(ctx, http.MethodGet, fmt.Sprintf("/servers/%d", id), nil, &r)
	return r.Server, err
}

func (c *blClient) userData(ctx context.Context, id int64) (string, error) {
	var r struct {
		UserData *string `json:"user_data"`
	}
	err := c.do(ctx, http.MethodGet, fmt.Sprintf("/servers/%d/user_data", id), nil, &r)
	if blNotFound(err) {
		return "", nil
	}
	if err != nil || r.UserData == nil {
		return "", err
	}
	return *r.UserData, nil
}

func (c *blClient) listKeys(ctx context.Context) ([]blKey, error) {
	var all []blKey
	for page := 1; page <= 100; page++ {
		var r struct {
			SSHKeys []blKey `json:"ssh_keys"`
			blPage
		}
		q := url.Values{"page": {strconv.Itoa(page)}, "per_page": {"200"}}
		if err := c.do(ctx, http.MethodGet, "/account/keys?"+q.Encode(), nil, &r); err != nil {
			return nil, err
		}
		all = append(all, r.SSHKeys...)
		if !r.more(len(all), len(r.SSHKeys)) {
			break
		}
	}
	return all, nil
}

// firewallRule is one rule of BinaryLane's cloud firewall.
type firewallRule struct {
	SourceAddresses      []string `json:"source_addresses"`
	DestinationAddresses []string `json:"destination_addresses"`
	DestinationPorts     []string `json:"destination_ports,omitempty"`
	Protocol             string   `json:"protocol"`
	Action               string   `json:"action"`
	Description          string   `json:"description,omitempty"`
}

func (r firewallRule) key() string {
	norm := func(xs []string) string {
		c := append([]string(nil), xs...)
		sort.Strings(c)
		return strings.Join(c, ",")
	}
	return strings.Join([]string{norm(r.SourceAddresses), norm(r.DestinationAddresses),
		norm(r.DestinationPorts), r.Protocol, r.Action}, "|")
}

type blAction struct {
	ID     int64  `json:"id"`
	Status string `json:"status"`
	Type   string `json:"type"`
}

// waitAction polls an action until it completes. An action that errors is
// reported; one still running at the deadline is reported with its id.
func (c *blClient) waitAction(ctx context.Context, a blAction, timeout time.Duration) error {
	deadline := time.Now().Add(timeout)
	for {
		switch a.Status {
		case "completed", "":
			return nil
		case "errored":
			return fmt.Errorf("BinaryLane action %d (%s) failed", a.ID, a.Type)
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("BinaryLane action %d (%s) had not finished after %s", a.ID, a.Type, timeout)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(c.poll):
		}
		var r struct {
			Action blAction `json:"action"`
		}
		if err := c.do(ctx, http.MethodGet, fmt.Sprintf("/actions/%d", a.ID), nil, &r); err != nil {
			return err
		}
		a = r.Action
	}
}

// binarylane is the provider adapter.
type binarylane struct{ c *blClient }

func newBinaryLane(endpoint, token string, poll time.Duration) (*binarylane, error) {
	if strings.TrimSpace(token) == "" {
		return nil, fmt.Errorf("BINARYLANE_TOKEN is empty; store the token with scripts/cloud-server store-token")
	}
	base, err := blCheckEndpoint(endpoint)
	if err != nil {
		return nil, err
	}
	if poll <= 0 {
		poll = 3 * time.Second
	}
	// Redirects are refused: Go keeps the Authorization header on a redirect
	// to the same host, even from https to http.
	hc := &http.Client{Timeout: 60 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error {
		return http.ErrUseLastResponse
	}}
	return &binarylane{c: &blClient{base: base, token: token, http: hc, poll: poll}}, nil
}

func (b *binarylane) Name() string            { return "binarylane" }
func (b *binarylane) DefaultType() string     { return "std-min" }
func (b *binarylane) DefaultLocation() string { return "syd" }

func (b *binarylane) Validate(ctx context.Context, size, region string) error {
	if !binarylaneSizes[size] {
		return fmt.Errorf("--size %q is not on the allow-list (%s)", size, allowList(binarylaneSizes))
	}
	if !binarylaneRegions[region] {
		return fmt.Errorf("--region %q is not one of %s", region, allowList(binarylaneRegions))
	}
	return nil
}

// labelsUserData returns the cloud-init document for a new server: the
// labels line, and SSH password logins off. A drill's own document (with its
// expiry timer) keeps its body, with the labels line after #cloud-config.
func labelsUserData(labels map[string]string, base string) (string, error) {
	var terms []string
	for k, v := range labels {
		if !labelPart.MatchString(k) || !labelPart.MatchString(v) {
			return "", fmt.Errorf("label %q=%q is not of a-z, 0-9 and -", k, v)
		}
		terms = append(terms, k+"="+v)
	}
	sort.Strings(terms)
	line := labelsPrefix + strings.Join(terms, ",")
	if base == "" {
		return "#cloud-config\n" + line + "\nssh_pwauth: false\n", nil
	}
	first, rest, _ := strings.Cut(base, "\n")
	if strings.TrimSpace(first) != "#cloud-config" {
		return "", fmt.Errorf("user data must begin with #cloud-config")
	}
	return first + "\n" + line + "\n" + rest, nil
}

// parseLabels reads the labels line from a server's user data. User data
// without the line, or with a malformed one, yields no labels.
func parseLabels(userData string) map[string]string {
	for _, l := range strings.Split(userData, "\n") {
		l = strings.TrimRight(l, "\r")
		if !strings.HasPrefix(l, labelsPrefix) {
			continue
		}
		out := map[string]string{}
		for _, term := range strings.Split(strings.TrimPrefix(l, labelsPrefix), ",") {
			k, v, ok := strings.Cut(term, "=")
			if !ok || !labelPart.MatchString(k) || !labelPart.MatchString(v) {
				return nil
			}
			out[k] = v
		}
		return out
	}
	return nil
}

func labelsMatch(sel, labels map[string]string) bool {
	if labels == nil {
		return false
	}
	for k, v := range sel {
		if labels[k] != v {
			return false
		}
	}
	return true
}

func (b *binarylane) toCloud(s blServer, labels map[string]string) cloudServer {
	cs := cloudServer{ID: strconv.FormatInt(s.ID, 10), Name: s.Name, Status: s.Status, Type: s.SizeSlug,
		IPv4: publicAddr(s.Networks.V4), IPv6: publicAddr(s.Networks.V6), Labels: labels}
	if s.Status == "active" {
		cs.Status = "running"
	}
	if s.Region != nil {
		cs.Location = s.Region.Slug
	}
	if t, err := time.Parse(time.RFC3339, s.CreatedAt); err == nil {
		cs.Created = t
	}
	return cs
}

func blParseID(id string) (int64, error) {
	n, err := strconv.ParseInt(id, 10, 64)
	if err != nil || n <= 0 {
		return 0, fmt.Errorf("%q is not a BinaryLane id", id)
	}
	return n, nil
}

// normalKey is an OpenSSH public key's type and body, without the comment.
func normalKey(pub string) string {
	f := strings.Fields(pub)
	if len(f) < 2 {
		return strings.TrimSpace(pub)
	}
	return f[0] + " " + f[1]
}

// CreateKey uploads a key, or returns the account's key with the same public
// key. BinaryLane keys carry no labels, and the key is never made a default.
func (b *binarylane) CreateKey(ctx context.Context, name, pub string, _ map[string]string) (cloudKey, error) {
	keys, err := b.c.listKeys(ctx)
	if err != nil {
		return cloudKey{}, err
	}
	want := normalKey(pub)
	for _, k := range keys {
		if normalKey(k.PublicKey) == want {
			return cloudKey{ID: strconv.FormatInt(k.ID, 10), Name: k.Name}, nil
		}
	}
	var r struct {
		SSHKey blKey `json:"ssh_key"`
	}
	if err := b.c.do(ctx, http.MethodPost, "/account/keys",
		map[string]any{"name": name, "public_key": strings.TrimSpace(pub), "default": false}, &r); err != nil {
		return cloudKey{}, err
	}
	return cloudKey{ID: strconv.FormatInt(r.SSHKey.ID, 10), Name: r.SSHKey.Name}, nil
}

// DeleteKey is refused: a key may be in use by a production server, and
// BinaryLane is not a drill provider.
func (b *binarylane) DeleteKey(context.Context, string) error {
	return fmt.Errorf("Backbar does not delete SSH keys at BinaryLane; remove a key in mPanel")
}

// ListKeys returns nothing for a non-empty selector, since BinaryLane keys
// carry no labels.
func (b *binarylane) ListKeys(ctx context.Context, sel map[string]string) ([]cloudKey, error) {
	if len(sel) > 0 {
		return nil, nil
	}
	keys, err := b.c.listKeys(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]cloudKey, 0, len(keys))
	for _, k := range keys {
		out = append(out, cloudKey{ID: strconv.FormatInt(k.ID, 10), Name: k.Name})
	}
	return out, nil
}

// randomPassword is the new server's root password: random, never stored and
// never shown, so that BinaryLane does not email one. A console login, if
// ever needed, starts with BinaryLane's password reset.
func randomPassword() (string, error) {
	const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
	var sb strings.Builder
	for i := 0; i < 32; i++ {
		n, err := rand.Int(rand.Reader, big.NewInt(int64(len(alphabet))))
		if err != nil {
			return "", err
		}
		sb.WriteByte(alphabet[n.Int64()])
	}
	return sb.String(), nil
}

func (b *binarylane) CreateServer(ctx context.Context, sp serverSpec) (cloudServer, error) {
	kid, err := blParseID(sp.KeyID)
	if err != nil {
		return cloudServer{}, err
	}
	ud, err := labelsUserData(sp.Labels, sp.UserData)
	if err != nil {
		return cloudServer{}, err
	}
	pw, err := randomPassword()
	if err != nil {
		return cloudServer{}, err
	}
	var r struct {
		Server blServer `json:"server"`
	}
	err = b.c.do(ctx, http.MethodPost, "/servers", map[string]any{
		"name": sp.Name, "size": sp.Type, "image": binarylaneImage, "region": sp.Location,
		"ssh_keys": []int64{kid}, "ipv6": true, "backups": false, "user_data": ud, "password": pw,
	}, &r)
	if err != nil {
		return cloudServer{}, err
	}
	return b.toCloud(r.Server, parseLabels(ud)), nil
}

func (b *binarylane) GetServer(ctx context.Context, id string) (cloudServer, error) {
	n, err := blParseID(id)
	if err != nil {
		return cloudServer{}, err
	}
	s, err := b.c.getServer(ctx, n)
	if err != nil {
		return cloudServer{}, err
	}
	ud, err := b.c.userData(ctx, n)
	if err != nil {
		return cloudServer{}, err
	}
	return b.toCloud(s, parseLabels(ud)), nil
}

// DeleteServer deletes only a drill server: one whose live labels, read
// again from BinaryLane just now, include backbar-drill=1. Every other server,
// and every production server, is refused.
func (b *binarylane) DeleteServer(ctx context.Context, id string) error {
	s, err := b.GetServer(ctx, id)
	if blNotFound(err) {
		return nil
	}
	if err != nil {
		return err
	}
	if s.Labels[labelDrill] != "1" || s.Labels["backbar-server"] != "" {
		return fmt.Errorf("server %s is not a Backbar drill server; Backbar never deletes it", id)
	}
	n, _ := blParseID(id)
	err = b.c.do(ctx, http.MethodDelete, fmt.Sprintf("/servers/%d", n), nil, nil)
	if blNotFound(err) {
		return nil
	}
	return err
}

// ListServers returns the servers whose labels (read from each server's
// user data) include every label in the selector. A server without the
// labels line is never returned for a non-empty selector.
func (b *binarylane) ListServers(ctx context.Context, sel map[string]string) ([]cloudServer, error) {
	ss, err := b.c.listServers(ctx, "")
	if err != nil {
		return nil, err
	}
	var out []cloudServer
	for _, s := range ss {
		ud, err := b.c.userData(ctx, s.ID)
		if err != nil {
			return nil, err
		}
		labels := parseLabels(ud)
		if len(sel) > 0 && !labelsMatch(sel, labels) {
			continue
		}
		out = append(out, b.toCloud(s, labels))
	}
	return out, nil
}

// serverByHostname returns the server whose hostname is name, if any.
func (b *binarylane) serverByHostname(ctx context.Context, name string) (*cloudServer, error) {
	ss, err := b.c.listServers(ctx, name)
	if err != nil {
		return nil, err
	}
	for _, s := range ss {
		if strings.EqualFold(s.Name, name) {
			ud, err := b.c.userData(ctx, s.ID)
			if err != nil {
				return nil, err
			}
			cs := b.toCloud(s, parseLabels(ud))
			return &cs, nil
		}
	}
	return nil, nil
}

// desiredFirewall is the cloud firewall of every Backbar server: SSH, HTTP,
// HTTPS and HTTP/3 and ICMP accepted, everything else to the server dropped.
// BinaryLane applies the first matching rule, lets return traffic through,
// and permits anything no rule matches, so the final drop is required.
func desiredFirewall(ipv4 string, sshPort int) []firewallRule {
	any4 := []string{"0.0.0.0/0"}
	dst := []string{ipv4 + "/32"}
	return []firewallRule{
		{SourceAddresses: any4, DestinationAddresses: dst, DestinationPorts: []string{strconv.Itoa(sshPort), "80", "443"},
			Protocol: "tcp", Action: "accept", Description: "Backbar: SSH, HTTP and HTTPS"},
		{SourceAddresses: any4, DestinationAddresses: dst, DestinationPorts: []string{"443"},
			Protocol: "udp", Action: "accept", Description: "Backbar: HTTP/3"},
		{SourceAddresses: any4, DestinationAddresses: dst, Protocol: "icmp", Action: "accept", Description: "Backbar: ICMP"},
		{SourceAddresses: any4, DestinationAddresses: dst, Protocol: "all", Action: "drop", Description: "Backbar: drop everything else"},
	}
}

func sameRules(a, b []firewallRule) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i].key() != b[i].key() {
			return false
		}
	}
	return true
}

// EnsureFirewall sets the server's cloud firewall to the desired rules, and
// changes nothing when it already holds them. It reports whether it changed.
func (b *binarylane) EnsureFirewall(ctx context.Context, id string, sshPort int, dryRun bool) (bool, error) {
	n, err := blParseID(id)
	if err != nil {
		return false, err
	}
	s, err := b.c.getServer(ctx, n)
	if err != nil {
		return false, err
	}
	ip := publicAddr(s.Networks.V4)
	if ip == "" {
		return false, fmt.Errorf("server %d has no public IPv4 address yet", n)
	}
	want := desiredFirewall(ip, sshPort)
	var cur struct {
		FirewallRules []firewallRule `json:"firewall_rules"`
	}
	if err := b.c.do(ctx, http.MethodGet, fmt.Sprintf("/servers/%d/advanced_firewall_rules", n), nil, &cur); err != nil {
		return false, err
	}
	if sameRules(cur.FirewallRules, want) {
		return false, nil
	}
	if dryRun {
		return true, nil
	}
	var r struct {
		Action blAction `json:"action"`
	}
	if err := b.c.do(ctx, http.MethodPost, fmt.Sprintf("/servers/%d/actions", n),
		map[string]any{"type": "change_advanced_firewall_rules", "firewall_rules": want}, &r); err != nil {
		return false, err
	}
	return true, b.c.waitAction(ctx, r.Action, 5*time.Minute)
}

// checkToken makes one cheap authenticated request, so that store-token can
// refuse a token BinaryLane does not accept.
func (b *binarylane) checkToken(ctx context.Context) error {
	var r struct {
		SSHKeys []blKey `json:"ssh_keys"`
	}
	return b.c.do(ctx, http.MethodGet, "/account/keys?per_page=1", nil, &r)
}
