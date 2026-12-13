# Prerequisites

Everything you need on your local machine, and outside it, before
provisioning a server. `bash scripts/setup.sh` in a server repo checks this
list and gives the next action ([03-provisioning-a-server.md](03-provisioning-a-server.md)).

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

## 1. SSH key pair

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

### Adding your key to ssh-agent (so you're not asked for the passphrase repeatedly)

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

## 2. Python 3

Ansible requires Python 3 on your local machine (the "control node").

```bash
# Check if installed
python3 --version

# Install via Homebrew if not present
brew install python3
```

## 3. Ansible

```bash
pip3 install --user ansible

# Verify
ansible --version
```

> **Note:** If `ansible` is not found after install, your user bin directory
> may not be on your PATH. Add it:
> ```bash
> echo 'export PATH="$HOME/Library/Python/$(python3 -c "import sys; print(f\"{sys.version_info.major}.{sys.version_info.minor}\")")/bin:$PATH"' >> ~/.zshrc
> source ~/.zshrc
> ```

## 4. Install Ansible Galaxy dependencies

From the root of this repo:

```bash
ansible-galaxy collection install -r ansible/requirements.yml
```

In a server repo the file is at `scaffold/ansible/requirements.yml`. It
installs the `devsec.hardening`, `community.general`, `community.docker` and
`ansible.posix` collections that the roles depend on.

## 5. Docker Desktop (for local testing)

Required to run the Molecule test suite. Download from:
https://www.docker.com/products/docker-desktop/

After install, ensure Docker is running:

```bash
docker info
```

## 6. Molecule (for local testing)

```bash
pip3 install --user -r requirements.txt   # the pinned molecule, plugins and ansible-lint CI uses

# Verify
molecule --version
```

## 7. SOPS, age and the AWS client library

The server's secrets are encrypted with SOPS and age
([13-secrets.md](13-secrets.md)), and the AWS setup scripts use boto3:

```bash
brew install sops age
pip3 install --user boto3
```

New owner and recovery keys are hybrid post-quantum age keys, which need age
1.3.0 or later and sops 3.12.0 or later; `setup.sh` checks both versions.

The GitHub CLI (`brew install gh`) is optional; `provision.sh` suggests a
`gh` command that registers the server's deploy key.

## 8. A signing key for commits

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

## 9. Set up your local SSH config

Add an entry to `~/.ssh/config` for each server so you can `ssh myserver`
instead of `ssh deploy@1.2.3.4`. `provision.sh` refuses to run without one:

```
Host myserver
    HostName 1.2.3.4
    User deploy
    IdentityFile ~/.ssh/id_ed25519
```

`myserver` is just an example alias. You can rename it, but if you do, use the
same alias in your Ansible inventory too.

---

Next: [02-local-testing.md](02-local-testing.md)
