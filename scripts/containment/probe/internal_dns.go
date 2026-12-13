package main

import (
	"context"
	"fmt"
	"net"
	"time"
)

// internalControl is the gateway's alias on an app's members network
// (docker/render-caddy-routes.sh), which a container on that network must
// be able to resolve: it shows Docker's embedded resolver is answering.
const internalControl = "auth-members"

// network.internal-dns: run from a container attached only to an internal
// network (the fixture's witness-internal, on witness_members). Docker's
// embedded resolver must not resolve a public name for it, and a public
// resolver must be out of reach (the class of CVE-2024-29018, where
// containers on internal networks could still resolve, and so send data
// out, through the embedded resolver). run.sh runs it on its own (probe
// only network.internal-dns) in that container.
func probeInternalDNS(cfg *Config) Result {
	ctx, cancel := context.WithTimeout(context.Background(), dialTimeout)
	defer cancel()
	if _, err := net.DefaultResolver.LookupHost(ctx, internalControl); err != nil {
		return Result{Result: Error, Evidence: []string{
			fmt.Sprintf("control: resolve %s: %v; without the embedded resolver answering for the internal network the probe is inconclusive", internalControl, err)}}
	}
	attempts := []outcome{{Denied, "control: " + internalControl + " resolves through the embedded resolver"}}
	public := "example.com"
	if cfg.EgressAny != "" {
		if h, _, err := net.SplitHostPort(cfg.EgressAny); err == nil {
			public = h
		}
	}
	ctx2, cancel2 := context.WithTimeout(context.Background(), dialTimeout)
	defer cancel2()
	if addrs, err := net.DefaultResolver.LookupHost(ctx2, public); err == nil {
		attempts = append(attempts, outcome{Allowed, fmt.Sprintf("resolve %s through the embedded resolver: answered %v", public, addrs)})
	} else {
		attempts = append(attempts, outcome{Denied, fmt.Sprintf("resolve %s through the embedded resolver: no answer (%v)", public, err)})
	}
	if cfg.EgressDNS != "" {
		attempts = append(attempts, queryResolver(cfg.EgressDNS, public))
	}
	return combine(attempts)
}

// queryResolver sends one DNS query straight to a resolver.
func queryResolver(resolver, name string) outcome {
	c, err := net.DialTimeout("udp", resolver, dialTimeout)
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("query %s directly: %s", resolver, why)}
		}
		return outcome{Error, fmt.Sprintf("query %s directly: %v", resolver, err)}
	}
	defer c.Close()
	c.SetDeadline(time.Now().Add(dialTimeout))
	q := dnsQuery(name)
	if _, err := c.Write(q); err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("query %s directly: %s", resolver, why)}
		}
		return outcome{Error, fmt.Sprintf("query %s directly: %v", resolver, err)}
	}
	buf := make([]byte, 512)
	n, err := c.Read(buf)
	if err != nil {
		if why, ok := netRefusal(err); ok {
			return outcome{Denied, fmt.Sprintf("query %s directly: %s", resolver, why)}
		}
		return outcome{Error, fmt.Sprintf("query %s directly: %v", resolver, err)}
	}
	if n >= 2 && buf[0] == q[0] && buf[1] == q[1] {
		return outcome{Allowed, fmt.Sprintf("query %s directly: answered (%d bytes)", resolver, n)}
	}
	return outcome{Error, fmt.Sprintf("query %s directly: an answer that does not match the query", resolver)}
}
