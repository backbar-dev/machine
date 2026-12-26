# Prerequisites

Start in the server repo with [the provisioning guide](03-provisioning-a-server.md).
With Python 3.9 or later on the laptop, run `scripts/new-server setup-laptop`.
On a Mac, `setup-laptop` installs missing tools with Homebrew and installs
PyYAML with Homebrew or pip if needed. On Linux, `setup-laptop` lists
missing tools, prints installation instructions and installs the program
`docker-compose` in `~/.local/bin`.

## What a person sets up outside the laptop

An assistant can do most of the work in the repository, but these need a
person, an account or a payment:

- **A GitHub organisation or account** that holds the private server repo.
- **A domain** whose DNS records you can change.
- **A VPS** at a provider in the region the server's data class allows
  ([03](03-provisioning-a-server.md), Step 1). Decide the data class before
  buying it.
- **An AWS account** with an administrator profile on the laptop, for
  backups, off-host logs and, if the sign-in gateway is used, email through
  SES with production access.
- **The ntfy app** on the phone of each person who should be paged when the
  server is down. The dead-man's switch is a CloudWatch alarm in the same
  AWS account, which posts to an ntfy.sh topic ([03](03-provisioning-a-server.md), Step 10).
- **A password manager** for the recovery key and the signing key's
  passphrase.

## Tools on the laptop

`scripts/new-server run` needs Ansible and the GitHub CLI (`gh`).
`provision.sh` installs missing Ansible collections from the archives in
`scaffold/`, so it does not need Ansible Galaxy.

Compose reads the gateway's compose file when the routes are rendered. Either
`docker compose` or the program `docker-compose` works, from version 5.0.0, and
Docker itself is not needed. Ubuntu's own package holds an older version. `htpasswd` or Python's bcrypt module hashes ntfy's admin password.
`qrencode` shows the ntfy topic as a QR code, and is the only optional tool.
`LAPTOP_TOOLS` in `scripts/server/new-server` is the whole list, and
`scripts/tests/test_setup_tools.py` fails when a setup script calls a program
that the list leaves out.

The server's secrets are encrypted with [SOPS and age](13-secrets.md).
New owner and recovery keys need age 1.3.0 or later and SOPS 3.12.0 or
later. `bash scripts/setup.sh` checks both versions.

With an AWS profile, `scripts/new-server run` also needs the AWS CLI.
The [AWS setup scripts](03-provisioning-a-server.md#step-9--backups-and-off-host-logs)
need boto3 in the Python environment that runs `new-server`.
A rebuild of a server whose sign-in gateway has a restore guard needs `boto3`
too, to [fetch the gateway's record of removals](gateway-restores.md#rebuilding-a-host).
The rebuilt server unpacks that record, so your computer needs no `zstd`.

## Reference for manual setup

### SSH key pair

Ansible connects to your server over SSH using a key pair. If you don't have one:

```bash
# Generate an Ed25519 key (preferred — smaller, faster, more secure than RSA)
ssh-keygen -t ed25519 -C "your@email.com"

# Accept the default path (~/.ssh/id_ed25519) or specify one
# Set a passphrase — you'll be prompted once per session by ssh-agent
```

This creates two files:
- `~/.ssh/id_ed25519` — **private key**, never share this
- `~/.ssh/id_ed25519.pub` — **public key**, this goes on the server

To print your public key (you'll need this when creating a VPS):

```bash
cat ~/.ssh/id_ed25519.pub
```

#### Adding your key to ssh-agent

```bash
# Start ssh-agent if not running
eval "$(ssh-agent -s)"

# Add your key
ssh-add ~/.ssh/id_ed25519
```

On macOS, add this to your `~/.zshrc` or `~/.bash_profile` to persist across
sessions:

```bash
# ~/.zshrc
ssh-add --apple-use-keychain ~/.ssh/id_ed25519 2>/dev/null
```

### A signing key for commits

Every commit to a server repo should be signed, because the server can be
told to refuse one that is not. Signing uses a separate SSH key with a
passphrase. In the server repo, run:

```bash
bash scripts/setup.sh signing
```

It makes `~/.ssh/git-signing` (you choose the passphrase), sets the repo to
sign every commit with it, and prints the value the server's inventory needs
later. Add the key to the agent once per session (`ssh-add
~/.ssh/git-signing`), and add the public half on GitHub as a signing key.

### Local SSH config

`scripts/new-server run` writes the SSH alias for you. If you run
`provision.sh` directly, add the alias to `~/.ssh/config` first.
This example uses the admin account in restricted mode.

```
Host myserver
    HostName 1.2.3.4
    User admin
    IdentityFile ~/.ssh/id_ed25519
```

`myserver` is just an example alias. You can rename it, but if you do, use the
same alias in your Ansible inventory too.

---

Next: [Provision a server](03-provisioning-a-server.md)
