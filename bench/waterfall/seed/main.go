// Command seed writes, with the gateway stopped, a staff domain that holds
// the User role of one app, and a session for each of N people at that
// domain, as the gateway's own benchload does for its end-to-end run
// (cmd/benchload seedmany), but for an app of any name. Each session was
// renewed at a random moment in the half hour before and last seen in the
// five minutes before, so that renewals and last-seen writes fall due at a
// steady rate. It prints one token a line.
package main

import (
	"bufio"
	"context"
	"flag"
	"fmt"
	"math/rand/v2"
	"os"
	"time"

	"github.com/backbar-dev/interlock/internal/authz"
	"github.com/backbar-dev/interlock/internal/session"
	"github.com/backbar-dev/interlock/internal/store"
)

func main() {
	dbPath := flag.String("db", "/data/auth.db", "the gateway's database")
	n := flag.Int("n", 500, "sessions")
	app := flag.String("app", "starterapp", "the app whose user role the staff domain holds")
	domain := flag.String("email-domain", "example.org", "")
	flag.Parse()
	st, err := store.OpenSQLite(*dbPath)
	if err != nil {
		fail("store: " + err.Error())
	}
	defer st.Close()
	ctx := context.Background()
	must := func(what string, err error) {
		if err != nil {
			fail(what + ": " + err.Error())
		}
	}
	must("domain group", st.CreateGroupOfKind(ctx, "staff", "Staff", store.GroupKindDomain))
	must("domain", st.AddGroupDomain(ctx, "staff", *domain))
	must("roles", st.ApplyRoleChanges(ctx, []store.RoleAssignment{{App: *app, Role: "user", Kind: store.AssignDomainGroup, Ref: "staff"}}, nil, nil))
	dbGroups, err := st.GroupsForEmail(ctx, "person0@"+*domain)
	must("groups", err)
	groups := authz.BuildGroups(authz.RoleUser, dbGroups)
	w := bufio.NewWriter(os.Stdout)
	defer w.Flush()
	now := time.Now()
	for i := range *n {
		token, err := session.NewToken()
		must("token", err)
		renewed := now.Add(-time.Duration(rand.Int64N(int64(30 * time.Minute))))
		seen := now.Add(-time.Duration(rand.Int64N(int64(5 * time.Minute))))
		_, err = st.CreateSession(ctx, store.Session{
			Hash: session.TokenHash(token), Email: fmt.Sprintf("person%d@%s", i, *domain), Groups: groups,
			SignedIn: renewed, Renewed: renewed, TTL: 24 * time.Hour, Expires: renewed.Add(24 * time.Hour), LastSeen: seen,
			Device: "Firefox on Linux",
		})
		must("session", err)
		fmt.Fprintln(w, token)
	}
}

func fail(msg string) {
	fmt.Fprintln(os.Stderr, "seed:", msg)
	os.Exit(1)
}
