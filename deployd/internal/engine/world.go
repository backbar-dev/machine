package engine

import (
	"errors"
	"github.com/backbar-dev/machine/deployd/internal/plan"
	"time"
)

// The engine reaches the host only through these interfaces. internal/system
// implements them with vps-release, docker and the Caddy admin socket;
// internal/fake implements them in memory (and on disk, for the crash tests).

// Releases is vps-release: the root mirror, the signature check, the export
// and secrets render, the /opt/deploy link and the hold. The engine never
// does any of these itself.
type Releases interface {
	Current() (commit string, err error) // vps-release current ("none" when nothing is deployed)
	LiveDir() (string, error)            // readlink -f /opt/deploy ("" when it is not a release link)
	Prepare() (dir string, err error)    // vps-release prepare
	Previous() (dir string, err error)   // vps-release previous ("" when there is none)
	Recheck(dir string) error            // vps-release recheck
	Switch(dir string) error             // vps-release switch
	// BackupSet installs a release's backup set into /etc/restic after the
	// gates, keeping the installed file of each held copy (vps-release
	// backup-set).
	BackupSet(dir string, held []string) error
	Hold(commit string) error               // vps-release hold
	HoldMigration(commit string) error      // vps-release hold COMMIT migration
	Held() (string, error)                  // vps-release held
	HeldForMigration() bool                 // vps-release held-why
	Unhold() error                          // vps-release unhold
	Prune() error                           // vps-release prune
	Field(dir, key string) string           // a field of <dir>/.release
	Fingerprint(dir string) (string, error) // hash of <dir>/.release and <dir>/.manifest
	ReadFile(dir, rel string) ([]byte, error)
	IsAncestor(a, b string) bool
	// ChangedPaths lists the paths two commits differ in; an error means
	// they could not be compared.
	ChangedPaths(a, b string) ([]string, error)
	LastDeployed() string
	// DemoClosed reports a demonstration that is closed until its reset
	// succeeds (vps-demo-reset's record).
	DemoClosed() bool
	// MountsRead records whether StaleMounts gave a complete answer, and
	// reports whether to send an alert: once until it succeeds again.
	MountsRead(ok bool) (alert bool)
	RecordDeployed(commit string) error
	// ExecutableHooks names the apps with an executable apps/<app>/deploy.sh
	// in a release.
	ExecutableHooks(dir string) []string
}

// UpOptions are the arguments of one `docker compose up`.
type UpOptions struct {
	Services      []string
	ForceRecreate bool
	NoDeps        bool
}

// Container is a running or stopped container the engine cares about.
type Container struct {
	Name    string
	Service string
	Running bool
	Healthy bool // true when it has no healthcheck and is running
	// Health is what its own healthcheck last said: starting, healthy or
	// unhealthy. It is empty when the container has none.
	Health  string
	Started time.Time // when it last started
	// Restarting: it has stopped, and Docker is about to start it again. Docker
	// calls it running meanwhile, since the time it last started.
	Restarting bool
	Image      string
	// CandidateOf names the service a candidate stands in for.
	CandidateOf string
	DeployID    string
}

// Stack is Docker Compose for project "deploy", and the containers around it.
type Stack interface {
	Config(dir string) ([]byte, error) // docker compose config --format json
	Pull(dir string) error             // docker compose pull --policy always
	Images(dir string) ([]string, error)
	ImageIDs(refs []string) (map[string]string, error)
	ChangedNetworks(dir string) (map[string]bool, error)
	// StaleMounts maps each service whose running container has mounted files
	// that differ from the release in dir to those paths. The error says that
	// not every container was examined; what was found is still returned.
	StaleMounts(dir string) (map[string][]string, error)
	Up(dir string, o UpOptions) error // with --wait and --remove-orphans, one retry
	RunCandidate(dir, service, name, deployID string) error
	Remove(name string, stopTimeout time.Duration) error
	Container(name string) (Container, bool, error)
	ServiceContainer(service string) (Container, bool, error)
	Candidates() ([]Container, error)
	// ImageLabels reads a pulled image's labels (data only: never trusted
	// for what an app may do, only to know it is a kit app).
	ImageLabels(ref string) (map[string]string, error)
	// BaseCaddy resolves the Compose file that Machine ships Caddy in, by
	// itself, as the release carries it.
	BaseCaddy(dir string) ([]byte, error)
	// CandidateIP is a container's IP on the network it shares with Caddy.
	CandidateIP(name string) (string, error)
	MemoryUsage(name string) (int64, error)
	PruneImages() error
	DockerRoot() (string, error)
	// NotUp lists the project's containers that are not up, as "NAME:
	// STATUS" (a one-shot container that exited 0 is up), for the alert
	// after a failed health wait.
	NotUp() ([]string, error)
}

// Router is Caddy's admin API.
type Router interface {
	// Dials returns every upstream address in the live configuration.
	Dials() ([]string, error)
	// Retarget rewrites every upstream whose host is from to host to, keeping
	// the port, and loads the result through a graceful reload. Caddy
	// validates the configuration before it replaces the running one.
	Retarget(from, to string) error
	// Close makes Caddy answer 503 in place of a service, and leaves every
	// check that comes before it, such as sign-in, as it was. Open undoes it.
	// Both may be repeated.
	Close(service string) error
	// Stop is Close with the page for a service that needs a person. The page
	// says that an alert was sent only when alerted is true.
	Stop(service string, alerted bool) error
	Open(service string) error
	// Closed names the services that Close or Stop has closed.
	Closed() ([]string, error)
}

// Probe is one HTTP answer.
type Probe struct {
	Status  int
	Release string // X-Release
	Err     error
}

// Prober asks questions over HTTP.
type Prober interface {
	// Ready asks the container by name on its network, through Caddy's
	// network namespace, which is how Caddy will reach it.
	Ready(container, port, path string) Probe
	// ThroughCaddy asks the local Caddy for https://host/path.
	ThroughCaddy(host, path string, headers map[string]string) Probe
	// External asks https://host/path through public DNS, verifying TLS.
	// ok=false means the host is not in public DNS.
	External(host, path string) (Probe, bool)
	// LocalProbes runs vps-deploy-probes quietly and returns the failures.
	LocalProbes(dir string) ([]string, error)
	// Smoke runs the authenticated smoke hook when one is configured.
	Smoke(input []byte) (configured bool, err error)
}

// Host is the machine.
type Host interface {
	Disk(path string) (freeBytes, freeInodes uint64, err error)
	MemAvailable() (int64, error)
	// RunHooks runs the included apps' hooks, less the apps in skip.
	RunHooks(dir string, skip map[string]bool) error
	// SaveContainerLogs keeps the containers' log lines before compose
	// replaces them (vps-container-logs save), where the host has it.
	SaveContainerLogs() error
	// Notify sends one alert, and reports whether it is known to have gone out.
	Notify(title, body, priority, tags string) bool
	HeavyLockHeld() (present, held bool)
	HostPlayNotice(oldScaffold, newScaffold string) (title, body string)
	Sleep(d time.Duration)
	Now() time.Time
}

// ErrStackGateMissing is the error Gates.Stack wraps when the stack gate is
// not installed, which the shell names in its own alert.
var ErrStackGateMissing = errors.New("the stack gate is not installed")

// Hold is an app a gate held back, with its services and the reason.
// StackRefusal is the stack gate's refusal: the alert's title and reason,
// and the check's own output.
type StackRefusal struct {
	Title, Why, Detail string
}

type Hold struct {
	App      string
	Services []string
	Why      string
}

// PrecheckArgs are vps-deploy-precheck's arguments.
type PrecheckArgs struct {
	Commit         string
	AllDue         bool
	Force          []string
	NetworkChanged []string
	// Skip are services a declaration held back: the check must not run
	// their new image at all (vps-deploy-precheck --skip).
	Skip []string
}

// Gates are the shell wrapper's per-app checks, run by the same helpers:
// check-app-declarations.py from the release's scaffold, and
// vps-deploy-precheck. A helper the release or host does not have is
// skipped, as the shell does; present reports whether it ran.
type Gates interface {
	// Stack runs the stack gate (vps-deploy-stack-gate, the script the shell
	// wrapper's stack_gate runs too) on the release in dir. A refusal comes
	// back as a *StackRefusal; err is set when the gate could not run.
	Stack(dir string) (refusal *StackRefusal, err error)
	// Declarations runs the checker from checkerRoot's scaffold against the
	// release at target (--root), as the shell does.
	Declarations(checkerRoot, target string) (holds []Hold, present bool, err error)
	Precheck(dir string, a PrecheckArgs) (held []string, present bool, err error)
}

// World is everything the engine touches.
type World struct {
	Releases Releases
	Stack    Stack
	Router   Router
	Prober   Prober
	Host     Host
	Gates    Gates
	// Data is what an update that changes an app's data needs beyond the
	// rest. Without it the engine reads no fingerprint.
	Data Data
	// Backups is what a restore needs. Nothing else uses it.
	Backups Backups
}

// Running is a service's own container, as Docker reports it.
type Running struct {
	Container string
	Image     string // the reference it was created from
	ImageID   string
	Labels    map[string]string // the image's labels, never the container's
	Running   bool
	ExitCode  int    // when it is not running
	NeverRan  bool   // it was created and never started
	Restart   string // its restart policy, as docker update takes it
	Mounts    []Mounted
}

// Mounted is one mount of a container.
type Mounted struct {
	Type     string // volume, bind, tmpfs
	Name     string // a volume's name
	Source   string
	Target   string
	ReadOnly bool
	// Plain: a volume of Docker's own local driver with no options, whose
	// folder is Source.
	Plain bool
}

// PrivateRun is one start of a service's new version with no network.
type PrivateRun struct {
	Dir     string // the release
	Service string
	Name    string
	Deploy  string
	Env     map[string]string
	// Health runs the service's own health check in the container, every
	// HealthEvery and with this many Retries.
	Health  bool
	Retries int
	// Replace maps a volume's name to the folder mounted in its place.
	Replace map[string]string
}

// HealthEvery is how often a copy's health check runs, whatever the app sets.
// An app that clears out its expired rows a minute after it starts has then
// said that it is ready, and is stopped, before it does.
const HealthEvery = 2 * time.Second

// Backup is one backup of an app's folders.
type Backup struct {
	ID    string // restic's full ID
	Taken time.Time
	Image string // the app's image when the backup was made, as a reference or a local ID
	Data  string // that image's run.backbar.data value, or something else when it had none
	// Other says that it does not hold exactly the folders that the app has now.
	Other bool
}

// Backups is the server's backups, through /opt/backup/restore.sh.
type Backups interface {
	// List finds the service in the backup's settings whose folders are exactly
	// these, and its backups. why says that the app has none to restore from.
	List(folders []string) (name string, found []Backup, why string, err error)
	// Stage reads one backup from the repository into a folder of the engine's
	// own. The app goes on, and no lock is needed.
	Stage(name, id string) error
	// Staged reports whether Stage has read this backup in full.
	Staged(name, id string) bool
	// Place moves what Stage has read into the app's folders, without the
	// repository. The app is stopped, and the caller holds the deploy lock and
	// the backup lock.
	Place(name, id string) error
	// Quiet waits until no Stage and no Place is at work, also one that outlived
	// its engine, and removes what they have left. None can begin until release.
	Quiet(wait time.Duration) (release func(), err error)
	// Expire removes what a Stage has left for longer than maxAge.
	Expire(maxAge time.Duration) error
	// Unfinished gives the restore gate's message when restore.sh has left the
	// files of a service only partly restored, or "".
	Unfinished() (string, error)
}

// Data is the part of the host an update that changes an app's data uses.
type Data interface {
	Running(service string) (Running, bool, error)
	// Users names the containers, running or not, that mount a volume.
	Users(volume string) ([]Container, error)
	// Place looks at a volume, by the name Docker knows it by, or at a folder of
	// the server, and reports whether anything is in it. One that does not
	// exist holds nothing, and one that cannot be looked into counts as holding
	// something.
	Place(typ, source string) (m Mounted, holds bool, err error)
	// MountPoints lists the host's mount points.
	MountPoints() ([]string, error)
	// Halt takes away a container's restart policy and stops it.
	Halt(container string, timeout time.Duration) error
	// Resume starts a halted container and gives the policy back.
	Resume(container, restart string) error
	// StartPrivate starts a one-off container of the service from the
	// release, with no network, no published port and no restart policy.
	StartPrivate(p PrivateRun) error
	// AskPrivate asks a private container from inside its own network.
	AskPrivate(name, port, path string) Probe
	// ImageHealth reads the health check built into an image.
	ImageHealth(image string) (plan.Health, error)
	// KeepOutput keeps the end of a private container's output for root
	// alone, in place of the service's last one, and says where. An app may
	// print personal data.
	KeepOutput(name, service string) (path string, err error)
	// ExpireOutput deletes what KeepOutput kept for longer than maxAge.
	ExpireOutput(maxAge time.Duration) error
	// Privates lists the private containers.
	Privates() ([]string, error)
	// BackupLock keeps a backup from reading data that is being changed.
	BackupLock(wait time.Duration) (release func(), err error)
}
