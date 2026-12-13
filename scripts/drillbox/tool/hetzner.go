package main

// The Hetzner Cloud adapter: a small client for the parts of the API that
// drillbox uses (servers, SSH keys, server types), and the provider
// interface on top of it. https://docs.hetzner.cloud/

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"
)

// The only endpoint a real token is ever sent to. A test may point the client
// at a mock on this machine (DRILLBOX_API_ENDPOINT), and at nothing else.
const hetznerAPI = "https://api.hetzner.cloud/v1"

// checkEndpoint refuses any endpoint but Hetzner's own and a loopback mock,
// so that a stray environment variable cannot send the token elsewhere.
func checkEndpoint(raw string) (string, error) {
	if raw == "" || raw == hetznerAPI {
		return hetznerAPI, nil
	}
	u, err := url.Parse(raw)
	if err != nil {
		return "", fmt.Errorf("DRILLBOX_API_ENDPOINT is not a URL")
	}
	host := u.Hostname()
	ip := net.ParseIP(host)
	if (u.Scheme == "http" || u.Scheme == "https") && (host == "localhost" || (ip != nil && ip.IsLoopback())) {
		return strings.TrimRight(raw, "/"), nil
	}
	return "", fmt.Errorf("DRILLBOX_API_ENDPOINT may only name %s or a mock on this machine (127.0.0.1)", hetznerAPI)
}

type client struct {
	base  string
	token string
	http  *http.Client
}

func newClient(endpoint, token string) (*client, error) {
	base, err := checkEndpoint(endpoint)
	if err != nil {
		return nil, err
	}
	return &client{base: base, token: token, http: &http.Client{Timeout: 60 * time.Second}}, nil
}

// apiError is the API's error object, with the HTTP status.
type apiError struct {
	Status  int
	Code    string
	Message string
}

func (e *apiError) Error() string {
	return fmt.Sprintf("Hetzner API: %d %s: %s", e.Status, e.Code, e.Message)
}

func isNotFound(err error) bool {
	e, ok := err.(*apiError)
	return ok && (e.Status == http.StatusNotFound || e.Code == "not_found")
}

func (c *client) do(ctx context.Context, method, path string, body, out any) error {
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
	req.Header.Set("User-Agent", "backbar-drillbox")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		// The error names the URL, never the header.
		return fmt.Errorf("Hetzner API: %s %s: %w", method, path, err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode >= 300 {
		var e struct {
			Error struct {
				Code    string `json:"code"`
				Message string `json:"message"`
			} `json:"error"`
		}
		_ = json.Unmarshal(data, &e)
		return &apiError{Status: resp.StatusCode, Code: e.Error.Code, Message: e.Error.Message}
	}
	if out != nil && len(data) > 0 {
		if err := json.Unmarshal(data, out); err != nil {
			return fmt.Errorf("Hetzner API: %s %s: unreadable reply: %w", method, path, err)
		}
	}
	return nil
}

type server struct {
	ID        int64             `json:"id"`
	Name      string            `json:"name"`
	Status    string            `json:"status"`
	Created   time.Time         `json:"created"`
	Labels    map[string]string `json:"labels"`
	PublicNet struct {
		IPv4 *struct {
			IP string `json:"ip"`
		} `json:"ipv4"`
		IPv6 *struct {
			IP string `json:"ip"`
		} `json:"ipv6"`
	} `json:"public_net"`
	ServerType struct {
		Name string `json:"name"`
	} `json:"server_type"`
	// Hetzner is moving the location from the datacenter to the server
	// itself; either may be present.
	Location *struct {
		Name string `json:"name"`
	} `json:"location"`
	Datacenter *struct {
		Location struct {
			Name string `json:"name"`
		} `json:"location"`
	} `json:"datacenter"`
}

func (s server) location() string {
	if s.Location != nil && s.Location.Name != "" {
		return s.Location.Name
	}
	if s.Datacenter != nil {
		return s.Datacenter.Location.Name
	}
	return ""
}

func (s server) ipv4() string {
	if s.PublicNet.IPv4 == nil {
		return ""
	}
	return s.PublicNet.IPv4.IP
}

type sshKey struct {
	ID      int64             `json:"id"`
	Name    string            `json:"name"`
	Created time.Time         `json:"created"`
	Labels  map[string]string `json:"labels"`
}

type pagination struct {
	Meta struct {
		Pagination struct {
			NextPage *int `json:"next_page"`
		} `json:"pagination"`
	} `json:"meta"`
}

// listServers returns every server the selector matches, across pages.
func (c *client) listServers(ctx context.Context, selector string) ([]server, error) {
	var all []server
	for page := 1; page > 0; {
		var r struct {
			Servers []server `json:"servers"`
			pagination
		}
		q := url.Values{"label_selector": {selector}, "per_page": {"50"}, "page": {strconv.Itoa(page)}}
		if err := c.do(ctx, http.MethodGet, "/servers?"+q.Encode(), nil, &r); err != nil {
			return nil, err
		}
		all = append(all, r.Servers...)
		page = 0
		if n := r.Meta.Pagination.NextPage; n != nil {
			page = *n
		}
	}
	return all, nil
}

func (c *client) listSSHKeys(ctx context.Context, selector string) ([]sshKey, error) {
	var all []sshKey
	for page := 1; page > 0; {
		var r struct {
			SSHKeys []sshKey `json:"ssh_keys"`
			pagination
		}
		q := url.Values{"label_selector": {selector}, "per_page": {"50"}, "page": {strconv.Itoa(page)}}
		if err := c.do(ctx, http.MethodGet, "/ssh_keys?"+q.Encode(), nil, &r); err != nil {
			return nil, err
		}
		all = append(all, r.SSHKeys...)
		page = 0
		if n := r.Meta.Pagination.NextPage; n != nil {
			page = *n
		}
	}
	return all, nil
}

func (c *client) getServer(ctx context.Context, id int64) (server, error) {
	var r struct {
		Server server `json:"server"`
	}
	err := c.do(ctx, http.MethodGet, fmt.Sprintf("/servers/%d", id), nil, &r)
	return r.Server, err
}

func (c *client) createSSHKey(ctx context.Context, name, publicKey string, labels map[string]string) (sshKey, error) {
	var r struct {
		SSHKey sshKey `json:"ssh_key"`
	}
	err := c.do(ctx, http.MethodPost, "/ssh_keys",
		map[string]any{"name": name, "public_key": publicKey, "labels": labels}, &r)
	return r.SSHKey, err
}

type createServerRequest struct {
	Name             string            `json:"name"`
	ServerType       string            `json:"server_type"`
	Image            string            `json:"image"`
	Location         string            `json:"location"`
	SSHKeys          []int64           `json:"ssh_keys"`
	Labels           map[string]string `json:"labels"`
	StartAfterCreate bool              `json:"start_after_create"`
	UserData         string            `json:"user_data,omitempty"`
	PublicNet        map[string]bool   `json:"public_net"`
}

func (c *client) createServer(ctx context.Context, req createServerRequest) (server, error) {
	var r struct {
		Server server `json:"server"`
	}
	err := c.do(ctx, http.MethodPost, "/servers", req, &r)
	return r.Server, err
}

// deleteServer and deleteSSHKey treat a resource that is already gone as
// deleted, so that down and reap can run any number of times.
func (c *client) deleteServer(ctx context.Context, id int64) error {
	err := c.do(ctx, http.MethodDelete, fmt.Sprintf("/servers/%d", id), nil, nil)
	if isNotFound(err) {
		return nil
	}
	return err
}

func (c *client) deleteSSHKey(ctx context.Context, id int64) error {
	err := c.do(ctx, http.MethodDelete, fmt.Sprintf("/ssh_keys/%d", id), nil, nil)
	if isNotFound(err) {
		return nil
	}
	return err
}

// serverType is the part of /server_types that says where a type is offered.
type serverType struct {
	Name        string `json:"name"`
	Deprecation *struct {
		UnavailableAfter string `json:"unavailable_after"`
	} `json:"deprecation"`
	Locations []struct {
		Name        string `json:"name"`
		Available   *bool  `json:"available"`
		Deprecation *struct {
			UnavailableAfter string `json:"unavailable_after"`
		} `json:"deprecation"`
	} `json:"locations"`
}

func (c *client) getServerType(ctx context.Context, name string) (serverType, error) {
	var r struct {
		ServerTypes []serverType `json:"server_types"`
	}
	if err := c.do(ctx, http.MethodGet, "/server_types?"+url.Values{"name": {name}}.Encode(), nil, &r); err != nil {
		return serverType{}, err
	}
	for _, t := range r.ServerTypes {
		if t.Name == name {
			return t, nil
		}
	}
	return serverType{}, fmt.Errorf("Hetzner has no server type %q", name)
}

// The small server types a Hetzner drill may use, and the locations. In
// December 2026 cx22 and cpx11 were deprecated in Europe, cx23 and cax11 were
// sold out, and cpx12 (1 vCPU, 2 GB, like the smallest production server)
// was the cheapest offered in Europe; Validate asks Hetzner what is offered
// at the time. cpx32 (4 vCPU, 8 GB) is for test suites that need more than the
// 4 GB of a cpx22 (drillbox test --type cpx32).
var hetznerTypes = map[string]bool{"cpx12": true, "cpx22": true, "cpx32": true, "cx23": true, "cax11": true, "cpx11": true}
var hetznerLocations = map[string]bool{"nbg1": true, "fsn1": true, "hel1": true, "ash": true, "hil": true}

type hetzner struct{ c *client }

func newHetzner(endpoint, token string) (*hetzner, error) {
	c, err := newClient(endpoint, token)
	if err != nil {
		return nil, err
	}
	return &hetzner{c: c}, nil
}

func (h *hetzner) Name() string            { return "hetzner" }
func (h *hetzner) DefaultType() string     { return "cpx12" }
func (h *hetzner) DefaultLocation() string { return "hel1" }

func (h *hetzner) Validate(ctx context.Context, typ, loc string) error {
	if !hetznerTypes[typ] {
		return fmt.Errorf("--type %q is not on the allow-list (%s)", typ, allowList(hetznerTypes))
	}
	if !hetznerLocations[loc] {
		return fmt.Errorf("--location %q is not one of %s", loc, allowList(hetznerLocations))
	}
	t, err := h.c.getServerType(ctx, typ)
	if err != nil {
		return err
	}
	if t.Deprecation != nil {
		return fmt.Errorf("Hetzner has deprecated the server type %s; choose another of %s", typ, allowList(hetznerTypes))
	}
	var offered []string
	for _, l := range t.Locations {
		ok := l.Deprecation == nil && (l.Available == nil || *l.Available)
		if ok {
			offered = append(offered, l.Name)
		}
		if l.Name == loc && ok {
			return nil
		}
	}
	if len(offered) == 0 {
		return fmt.Errorf("Hetzner offers %s nowhere at the moment; choose another of %s", typ, allowList(hetznerTypes))
	}
	return fmt.Errorf("Hetzner does not offer %s in %s at the moment; it does in %s", typ, loc, strings.Join(offered, ", "))
}

func hetznerSelector(sel map[string]string) string {
	var terms []string
	for k, v := range sel {
		terms = append(terms, k+"="+v)
	}
	sort.Strings(terms)
	return strings.Join(terms, ",")
}

func fromHetznerServer(s server) cloudServer {
	cs := cloudServer{ID: strconv.FormatInt(s.ID, 10), Name: s.Name, Status: s.Status, Type: s.ServerType.Name,
		Location: s.location(), IPv4: s.ipv4(), Labels: s.Labels, Created: s.Created}
	if s.PublicNet.IPv6 != nil {
		cs.IPv6 = s.PublicNet.IPv6.IP
	}
	return cs
}

func parseID(id string) (int64, error) {
	n, err := strconv.ParseInt(id, 10, 64)
	if err != nil || n <= 0 {
		return 0, fmt.Errorf("%q is not a Hetzner id", id)
	}
	return n, nil
}

func (h *hetzner) CreateKey(ctx context.Context, name, pub string, labels map[string]string) (cloudKey, error) {
	k, err := h.c.createSSHKey(ctx, name, pub, labels)
	return cloudKey{ID: strconv.FormatInt(k.ID, 10), Name: k.Name, Labels: k.Labels, Created: k.Created}, err
}

func (h *hetzner) DeleteKey(ctx context.Context, id string) error {
	n, err := parseID(id)
	if err != nil {
		return err
	}
	return h.c.deleteSSHKey(ctx, n)
}

func (h *hetzner) ListKeys(ctx context.Context, sel map[string]string) ([]cloudKey, error) {
	ks, err := h.c.listSSHKeys(ctx, hetznerSelector(sel))
	if err != nil {
		return nil, err
	}
	out := make([]cloudKey, 0, len(ks))
	for _, k := range ks {
		out = append(out, cloudKey{ID: strconv.FormatInt(k.ID, 10), Name: k.Name, Labels: k.Labels, Created: k.Created})
	}
	return out, nil
}

func (h *hetzner) CreateServer(ctx context.Context, sp serverSpec) (cloudServer, error) {
	kid, err := parseID(sp.KeyID)
	if err != nil {
		return cloudServer{}, err
	}
	s, err := h.c.createServer(ctx, createServerRequest{
		Name: sp.Name, ServerType: sp.Type, Image: "ubuntu-24.04", Location: sp.Location,
		SSHKeys: []int64{kid}, Labels: sp.Labels, StartAfterCreate: true, UserData: sp.UserData,
		PublicNet: map[string]bool{"enable_ipv4": true, "enable_ipv6": true},
	})
	return fromHetznerServer(s), err
}

func (h *hetzner) GetServer(ctx context.Context, id string) (cloudServer, error) {
	n, err := parseID(id)
	if err != nil {
		return cloudServer{}, err
	}
	s, err := h.c.getServer(ctx, n)
	return fromHetznerServer(s), err
}

func (h *hetzner) DeleteServer(ctx context.Context, id string) error {
	n, err := parseID(id)
	if err != nil {
		return err
	}
	return h.c.deleteServer(ctx, n)
}

func (h *hetzner) ListServers(ctx context.Context, sel map[string]string) ([]cloudServer, error) {
	ss, err := h.c.listServers(ctx, hetznerSelector(sel))
	if err != nil {
		return nil, err
	}
	out := make([]cloudServer, 0, len(ss))
	for _, s := range ss {
		out = append(out, fromHetznerServer(s))
	}
	return out, nil
}

// HourlyPrices reads /pricing: the gross hourly price of each server type
// plus the primary IPv4 address, in each location, in the project's currency.
func (h *hetzner) HourlyPrices(ctx context.Context) (map[string]float64, string, error) {
	var r struct {
		Pricing struct {
			Currency   string `json:"currency"`
			PrimaryIPs []struct {
				Type   string `json:"type"`
				Prices []struct {
					Location string `json:"location"`
					Hourly   struct {
						Gross string `json:"gross"`
					} `json:"price_hourly"`
				} `json:"prices"`
			} `json:"primary_ips"`
			ServerTypes []struct {
				Name   string `json:"name"`
				Prices []struct {
					Location string `json:"location"`
					Hourly   struct {
						Gross string `json:"gross"`
					} `json:"price_hourly"`
				} `json:"prices"`
			} `json:"server_types"`
		} `json:"pricing"`
	}
	if err := h.c.do(ctx, http.MethodGet, "/pricing", nil, &r); err != nil {
		return nil, "", err
	}
	ip := map[string]float64{}
	for _, p := range r.Pricing.PrimaryIPs {
		if p.Type != "ipv4" {
			continue
		}
		for _, pr := range p.Prices {
			v, err := strconv.ParseFloat(pr.Hourly.Gross, 64)
			if err != nil {
				return nil, "", fmt.Errorf("Hetzner API: unreadable IPv4 price %q", pr.Hourly.Gross)
			}
			ip[pr.Location] = v
		}
	}
	out := map[string]float64{}
	for _, t := range r.Pricing.ServerTypes {
		if !hetznerTypes[t.Name] {
			continue
		}
		for _, pr := range t.Prices {
			v, err := strconv.ParseFloat(pr.Hourly.Gross, 64)
			if err != nil {
				return nil, "", fmt.Errorf("Hetzner API: unreadable price %q", pr.Hourly.Gross)
			}
			v4, ok := ip[pr.Location]
			if !ok {
				continue // cannot price the address: leave it to the pinned table
			}
			out[t.Name+"@"+pr.Location] = v + v4
		}
	}
	return out, r.Pricing.Currency, nil
}
