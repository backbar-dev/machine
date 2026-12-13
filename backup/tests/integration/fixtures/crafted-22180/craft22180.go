//go:build ignore

// craft22180 builds a restic repository holding the snapshot shape of
// restic issue #22180: a root tree holding a symlink "a" that points at
// LINK_TARGET, outside the restore target, followed by a directory also named
// "a" whose entries "victim" (a symlink) and "victim2" (a hard link) a restore
// before restic 0.20.0 writes through the symlink into LINK_TARGET.
//
// It uses restic's internal packages, so it runs from a restic checkout:
//
//	cp craft22180.go <restic>/cmd/craft22180/main.go
//	cd <restic> && go run ./cmd/craft22180/main.go REPO PASSWORD ../canary
//
// Built against restic v0.20.0 (commit 2126756 carries the fix it tests). Usage: craft22180 REPO_DIR PASSWORD LINK_TARGET
package main

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"time"

	"github.com/restic/restic/internal/backend/local"
	"github.com/restic/restic/internal/data"
	"github.com/restic/restic/internal/repository"
	"github.com/restic/restic/internal/restic"
)

func saveTree(ctx context.Context, up restic.BlobSaver, nodes []*data.Node) (restic.ID, error) {
	buf, err := json.Marshal(struct {
		Nodes []*data.Node `json:"nodes"`
	}{Nodes: nodes})
	if err != nil {
		return restic.ID{}, err
	}
	buf = append(buf, '\n')
	id, _, _, err := up.SaveBlob(ctx, restic.TreeBlob, buf, restic.ID{}, false)
	return id, err
}

func run() error {
	if len(os.Args) != 4 {
		return fmt.Errorf("usage: craft22180 REPO_DIR PASSWORD LINK_TARGET")
	}
	dir, password, linkTarget := os.Args[1], os.Args[2], os.Args[3]
	ctx := context.Background()

	be, err := local.Create(ctx, local.Config{Path: dir, Connections: 2}, nil)
	if err != nil {
		return err
	}
	repo, err := repository.New(be, repository.Options{})
	if err != nil {
		return err
	}
	if err := repo.Init(ctx, 2, password, nil); err != nil {
		return err
	}

	now := time.Now()
	const uid, gid = 1000, 1000
	payload := []byte("written outside the restore target\n")
	var root restic.ID
	err = repo.WithBlobUploader(ctx, func(ctx context.Context, up restic.BlobSaverWithAsync) error {
		content, _, _, err := up.SaveBlob(ctx, restic.DataBlob, payload, restic.ID{}, false)
		if err != nil {
			return err
		}
		// The layout of the report in restic issue #22180.
		file := func(name string) *data.Node {
			return &data.Node{
				Type: data.NodeTypeFile, Name: name, Mode: 0o644,
				ModTime: now, AccessTime: now, ChangeTime: now,
				UID: uid, GID: gid, Inode: 4242, DeviceID: 1, Links: 2,
				Size: uint64(len(payload)), Content: restic.IDs{content},
			}
		}
		link := func(name, target string) *data.Node {
			return &data.Node{
				Type: data.NodeTypeSymlink, Name: name, Mode: os.ModeSymlink | 0o777,
				ModTime: now, AccessTime: now, ChangeTime: now,
				UID: uid, GID: gid, Links: 1, LinkTarget: target,
			}
		}
		sub, err := saveTree(ctx, up, []*data.Node{
			file("victim2"),
			link("victim", "/nonexistent-crm-010"),
		})
		if err != nil {
			return err
		}
		root, err = saveTree(ctx, up, []*data.Node{
			file("0src"),
			link("a", linkTarget),
			{
				Type: data.NodeTypeDir, Name: "a", Mode: os.ModeDir | 0o755,
				ModTime: now, AccessTime: now, ChangeTime: now,
				UID: uid, GID: gid, Subtree: &sub,
			},
		})
		return err
	})
	if err != nil {
		return err
	}

	sn, err := data.NewSnapshot([]string{"/crafted"}, []string{"crafted-files"}, "crm-010", now)
	if err != nil {
		return err
	}
	// Nothing about the machine that made the fixture goes into it.
	sn.Username, sn.UID, sn.GID = "fixture", uid, gid
	sn.Tree = &root
	id, err := data.SaveSnapshot(ctx, repo, sn)
	if err != nil {
		return err
	}
	fmt.Println(id.Str())
	return nil
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "craft22180:", err)
		os.Exit(1)
	}
}
