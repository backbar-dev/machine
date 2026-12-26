# The operator's computer: Ubuntu with what step 1 of SETTING-UP.md tells a
# person to install, and nothing else. Whatever the scripts need beyond that
# must come from the commands that they print.
FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
# A person's Ubuntu has sudo, certificates and wget; a container does not.
# git brings the SSH client, which Ubuntu recommends with it.
# gh comes from its own archive, as its installation page describes.
RUN apt-get update -qq \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq sudo ca-certificates wget git python3 >/dev/null \
 && install -d -m 0755 /etc/apt/keyrings \
 && wget -nv -O /etc/apt/keyrings/githubcli-archive-keyring.gpg https://cli.github.com/packages/githubcli-archive-keyring.gpg \
 && chmod 0644 /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends gh >/dev/null \
 && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/bash person && echo 'person ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/person
USER person
WORKDIR /home/person
CMD ["sleep", "infinity"]
