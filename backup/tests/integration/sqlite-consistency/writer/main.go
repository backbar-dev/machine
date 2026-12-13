// Command writer is the handbook's HB-021 and HB-022 fixture: an app-like
// writer on the same SQLite engine as the kit's apps (modernc.org/sqlite),
// in WAL mode with foreign keys, committing numbered parent and child rows
// as fast as it can and recording each commit's number in ack.log only
// after the commit returns. Every so often it checkpoints, as an app's
// connection does. It runs until it is stopped.
package main

import (
	"database/sql"
	"fmt"
	"os"
	"strconv"
	"time"

	_ "modernc.org/sqlite"
)

func main() {
	dir := os.Args[1]
	db, err := sql.Open("sqlite", "file:"+dir+"/app.db?_pragma=journal_mode(WAL)&_pragma=foreign_keys(1)&_pragma=busy_timeout(5000)&_pragma=synchronous(NORMAL)")
	if err != nil {
		panic(err)
	}
	db.SetMaxOpenConns(1)
	for _, s := range []string{
		`CREATE TABLE IF NOT EXISTS parent (seq INTEGER PRIMARY KEY, body TEXT NOT NULL)`,
		`CREATE TABLE IF NOT EXISTS child (id INTEGER PRIMARY KEY, seq INTEGER NOT NULL REFERENCES parent(seq), body TEXT NOT NULL)`,
	} {
		if _, err := db.Exec(s); err != nil {
			panic(err)
		}
	}
	ack, err := os.OpenFile(dir+"/ack.log", os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		panic(err)
	}
	var seq int64
	_ = db.QueryRow(`SELECT COALESCE(MAX(seq), 0) FROM parent`).Scan(&seq)
	pad := make([]byte, 96) // small rows: the run must not fill the disk
	for i := range pad {
		pad[i] = 'x'
	}
	for seq < 400000 {
		seq++
		tx, err := db.Begin()
		if err != nil {
			panic(err)
		}
		if _, err := tx.Exec(`INSERT INTO parent(seq, body) VALUES (?, ?)`, seq, string(pad)); err != nil {
			panic(err)
		}
		for j := 0; j < 3; j++ {
			if _, err := tx.Exec(`INSERT INTO child(seq, body) VALUES (?, ?)`, seq, fmt.Sprint(seq, "-", j)); err != nil {
				panic(err)
			}
		}
		if err := tx.Commit(); err != nil {
			panic(err)
		}
		if _, err := ack.WriteString(strconv.FormatInt(seq, 10) + "\n"); err != nil {
			panic(err)
		}
		if seq%200 == 0 {
			if _, err := db.Exec(`PRAGMA wal_checkpoint(PASSIVE)`); err != nil {
				panic(err)
			}
		}
		if seq%20 == 0 {
			time.Sleep(time.Millisecond)
		}
	}
	// Past the cap the writer idles, so a long run stays bounded on disk.
	select {}
}
