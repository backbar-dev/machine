// recordsapp is the end-to-end rig's test app (deployd/e2e, CRM-008, HB-008,
// HB-031). It is built on the app kit, so it drains, reports readiness and
// stamps X-Release as a real kit app does, and it keeps the records the
// continuity check reconciles:
//
//	POST /records          client=C&seq=N: one row per (client, seq); 201, or
//	                       409 when that row exists; every 50th seq enqueues
//	                       a one-shot job through the kit's queue, in the
//	                       same transaction
//	GET  /records?client=C the seqs stored for C
//	GET  /records/all      every record and every job run, for the check
//	GET  /stream?s=20      one line a second for s seconds, flushed
//	GET  /                 200, or 500 with FAIL_ROOT=1, which fails the
//	                       deploy's local probes and so asks for a rollback
//
// The schema is chosen when the image is built (-ldflags -X main.schema=):
// v1, v2a (v1 and an added nullable column) or v2b (v1 and a renamed
// column, which v1 cannot read). NEVER_READY=1 keeps /readyz unready, for
// the unhealthy-candidate case.
package main

import (
	"context"
	"database/sql"
	"embed"
	"encoding/json"
	"fmt"
	"io/fs"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/backbar-dev/circuit/jobs"
	"github.com/backbar-dev/circuit/release"
	"github.com/backbar-dev/circuit/serve"
	"github.com/backbar-dev/circuit/sqlitex"
)

//go:embed migrations
var migrations embed.FS

// schema is set at link time: v1, v2a or v2b.
var schema = "v1"

// seqCol is the column this build names for the sequence number.
func seqCol() string {
	if schema == "v2b" {
		return "sequence"
	}
	return "seq"
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "-healthcheck" {
		serve.Healthcheck("127.0.0.1:8080")
		return
	}
	log := serve.Logger()
	path := os.Getenv("DB_PATH")
	if path == "" {
		path = "/data/records.db"
	}
	db, err := sqlitex.Open(path)
	if err != nil {
		log.Error("open", "err", err)
		os.Exit(1)
	}
	mig, err := fs.Sub(migrations, "migrations/"+schema)
	if err != nil {
		log.Error("schema", "err", err)
		os.Exit(1)
	}
	ctx := context.Background()
	if err := sqlitex.Migrate(ctx, db, mig); err != nil {
		log.Error("migrate", "err", err)
		os.Exit(1)
	}
	rel := release.Current()

	q, err := jobs.New(ctx, db, jobs.Options{Log: log, Lock: 20 * time.Second})
	if err != nil {
		log.Error("queue", "err", err)
		os.Exit(1)
	}
	q.Handle("oneshot", func(ctx context.Context, j jobs.Job) error {
		_, err := db.ExecContext(ctx, `INSERT INTO job_runs (job_key, release, ran_at) VALUES (?, ?, ?)`,
			j.Key, rel, time.Now().UTC().Format(time.RFC3339Nano))
		return err
	})
	qctx, stopQueue := context.WithCancel(ctx)
	queueDone := make(chan struct{})
	go func() { _ = q.Run(qctx); close(queueDone) }()

	failRoot := os.Getenv("FAIL_ROOT") == "1"
	neverReady := os.Getenv("NEVER_READY") == "1"
	col := seqCol()

	mux := http.NewServeMux()
	// The kit's router registers /healthz; this app uses a plain mux, so it
	// registers its own: the process is alive.
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintln(w, "ok")
	})
	mux.HandleFunc("GET /{$}", func(w http.ResponseWriter, r *http.Request) {
		if failRoot {
			http.Error(w, "FAIL_ROOT is set", http.StatusInternalServerError)
			return
		}
		fmt.Fprintf(w, "records %s (%s)\n", rel, schema)
	})
	mux.HandleFunc("POST /records", func(w http.ResponseWriter, r *http.Request) {
		client := r.FormValue("client")
		seq, err := strconv.Atoi(r.FormValue("seq"))
		if client == "" || len(client) > 64 || err != nil || seq < 0 {
			http.Error(w, "client and seq are required", http.StatusBadRequest)
			return
		}
		tx, err := db.BeginTx(r.Context(), nil)
		if err != nil {
			http.Error(w, err.Error(), http.StatusServiceUnavailable)
			return
		}
		defer func() { _ = tx.Rollback() }()
		res, err := tx.ExecContext(r.Context(),
			`INSERT INTO records (client, `+col+`, release, created_at) VALUES (?, ?, ?, ?) ON CONFLICT DO NOTHING`,
			client, seq, rel, time.Now().UTC().Format(time.RFC3339Nano))
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		if n, _ := res.RowsAffected(); n == 0 {
			http.Error(w, "exists", http.StatusConflict)
			return
		}
		if seq > 0 && seq%50 == 0 {
			key := fmt.Sprintf("%s:%d", client, seq)
			if _, _, err := q.EnqueueTx(r.Context(), tx, "oneshot", nil, jobs.Key(key)); err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
		}
		if err := tx.Commit(); err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusCreated)
		_ = json.NewEncoder(w).Encode(map[string]any{"client": client, "seq": seq, "release": rel})
	})
	mux.HandleFunc("GET /records", func(w http.ResponseWriter, r *http.Request) {
		rows, err := db.QueryContext(r.Context(), `SELECT `+col+` FROM records WHERE client = ? ORDER BY `+col, r.FormValue("client"))
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		defer rows.Close()
		seqs := []int{}
		for rows.Next() {
			var s int
			if err := rows.Scan(&s); err != nil {
				http.Error(w, err.Error(), http.StatusInternalServerError)
				return
			}
			seqs = append(seqs, s)
		}
		if err := rows.Err(); err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"seqs": seqs, "release": rel})
	})
	mux.HandleFunc("GET /records/all", func(w http.ResponseWriter, r *http.Request) {
		out := map[string]any{"release": rel, "schema": schema}
		recs, err := dump(r.Context(), db, `SELECT client, `+col+`, release FROM records`)
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		runs, err := dump(r.Context(), db, `SELECT job_key, release, ran_at FROM job_runs`)
		if err != nil {
			http.Error(w, err.Error(), http.StatusInternalServerError)
			return
		}
		out["records"], out["job_runs"] = recs, runs
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(out)
	})
	mux.HandleFunc("GET /stream", func(w http.ResponseWriter, r *http.Request) {
		n, _ := strconv.Atoi(r.FormValue("s"))
		if n <= 0 || n > 50 {
			n = 20
		}
		fl, _ := w.(http.Flusher)
		w.Header().Set("Content-Type", "text/plain")
		for i := 1; i <= n; i++ {
			fmt.Fprintf(w, "line %d of %d from %s\n", i, n, rel)
			if fl != nil {
				fl.Flush()
			}
			if i < n {
				select {
				case <-r.Context().Done():
					return
				case <-time.After(time.Second):
				}
			}
		}
		fmt.Fprintf(w, "end\n")
	})

	err = serve.RunWith(ctx, serve.Options{
		Addr:    ":8080",
		Handler: mux,
		Log:     log,
		Ready: func(ctx context.Context) error {
			if neverReady {
				return fmt.Errorf("NEVER_READY is set")
			}
			if err := sqlitex.Applied(ctx, db, mig); err != nil {
				return err
			}
			// This build's own column must exist: a build that cannot read
			// the table is not ready.
			_, err := db.ExecContext(ctx, `SELECT `+col+` FROM records LIMIT 0`)
			return err
		},
		OnDrain: stopQueue,
		AfterShutdown: func(ctx context.Context) error {
			select {
			case <-queueDone:
				return nil
			case <-ctx.Done():
				return ctx.Err()
			}
		},
	})
	if err != nil && !strings.Contains(err.Error(), "closed") {
		log.Error("serve", "err", err)
		os.Exit(1)
	}
}

func dump(ctx context.Context, db *sql.DB, query string) ([][]any, error) {
	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	out := [][]any{}
	for rows.Next() {
		var a, c string
		var b any
		if err := rows.Scan(&a, &b, &c); err != nil {
			return nil, err
		}
		out = append(out, []any{a, b, c})
	}
	return out, rows.Err()
}
