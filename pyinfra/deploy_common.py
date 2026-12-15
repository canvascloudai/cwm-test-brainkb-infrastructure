"""Code shared by app.py (the app server) and graph.py (the graph server).

Imported, not run: deploy.py picks app.py or graph.py for each server.
"""

import functools
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from pyinfra import host
from pyinfra.operations import apt, files, server

REPO_ROOT = Path(host.data.repo_root)
SECRETS = REPO_ROOT / "pyinfra" / "secrets"
# Secrets live in SSM Parameter Store under this prefix, one SecureString
# per key: /brainkb/sandbox/backend/<KEY> and /brainkb/sandbox/ui/<KEY>.
# --data secrets_source=local reads pyinfra/secrets/*.env instead.
SSM_PREFIX = host.data.get("ssm_prefix", "/brainkb/sandbox")
SECRETS_SOURCE = host.data.get("secrets_source", "ssm")
AWS_REGION = os.environ.get("AWS_REGION", "us-east-2")

WORKSPACE = "/home/ubuntu/sandbox-workspace"
INFRA_DIR = f"{WORKSPACE}/brainkb-infrastructure"
BACKEND_DIR = f"{WORKSPACE}/BrainKB"
UI_DIR = f"{WORKSPACE}/brainkb-ui"

INFRA_URL = "https://github.com/sensein/brainkb-infrastructure.git"
BACKEND_URL = "https://github.com/sensein/BrainKB.git"
UI_URL = "https://github.com/sensein/brainkb-ui.git"

# The S3 bucket for the nightly graph backups (enable_data_bucket or
# enable_fsx in tofu). How long backups are kept is an S3 lifecycle rule
# (backup_retention_days in tofu), not this script.
BACKUP_PREFIX = "backups"

# Container names, the same on whichever server runs Oxigraph, so the
# scripts below work on both.
OXIGRAPH_CONTAINER = "brainkb-oxigraph-sandbox"
DOCKER_NETWORK = "brainkb-sandbox-network"


@functools.cache
def local_commit():
    """The commit this checkout is on, which the servers then check out too.

    The deploy files and the env templates are read from this checkout, while
    the compose files are used from the server's. Pinning the server to the
    same commit keeps them in step, so the deploy stops if that commit can't
    be reproduced there: uncommitted changes to tracked files, or a commit
    that isn't on GitHub yet. Cached: asked once per run, not once per server.
    """
    def git(*args):
        return subprocess.run(["git", "-C", str(REPO_ROOT), *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    if git("status", "--porcelain", "--untracked-files=no"):
        raise SystemExit(
            "This checkout has uncommitted changes. Commit and push them (or stash them) "
            "first, so the server runs the same files as this deploy."
        )
    commit = git("rev-parse", "HEAD")

    # Ask GitHub directly by URL, not through a remote: people name their
    # remotes differently (origin, upstream, a fork). ls-remote lists the
    # branch tips; fetching them by name brings their commits in without
    # creating or moving any local ref (they land only in FETCH_HEAD).
    tips = {}  # branch name on GitHub -> commit
    for line in git("ls-remote", "--heads", INFRA_URL).splitlines():
        sha, ref = line.split("\t")
        tips[ref.removeprefix("refs/heads/")] = sha
    git("fetch", "--quiet", INFRA_URL, *(f"refs/heads/{name}" for name in tips))

    def contains(tip):
        return subprocess.run(["git", "-C", str(REPO_ROOT), "merge-base", "--is-ancestor", commit, tip],
                              capture_output=True).returncode == 0

    if not any(contains(tip) for tip in tips.values()):
        raise SystemExit(
            f"Commit {commit[:12]} isn't on GitHub yet. Push it first, so the server "
            "can check out the same commit as this deploy."
        )

    # Pushed but out of date: the usual cause is a forgotten `git pull`,
    # which would put the server back on an older version. Ask first.
    branch = git("rev-parse", "--abbrev-ref", "HEAD")  # "HEAD" when detached
    if branch in tips:
        behind = int(git("rev-list", "--count", f"HEAD..{tips[branch]}"))
        if behind:
            print(
                f"Your checkout is {behind} commit{'s' if behind > 1 else ''} behind "
                f"{branch} on GitHub (run `git pull` to update)."
            )
            if not sys.stdin.isatty():
                raise SystemExit("Stopping: can't ask whether to continue without a terminal.")
            if input("Deploy this older version anyway? [y/N] ").strip().lower() not in ("y", "yes"):
                raise SystemExit("Stopped. Nothing was changed on the server.")
    return commit


def read_env(path):
    """KEY=value pairs from an env file; comments and blank lines skipped."""
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key.strip()] = value
    return values


def render_env(template, values):
    """Fill `values` into the template's KEY= lines, keeping its comments and
    order. Keys the template doesn't have are appended at the end."""
    out, used = [], set()
    for line in template.splitlines():
        match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=", line)
        if match and match.group(1) in values:
            key = match.group(1)
            out.append(f"{key}={values[key]}")
            used.add(key)
        else:
            out.append(line)
    extra = [key for key in values if key not in used]
    if extra:
        out += ["", "# ---- Not in the template (from the secrets store) ----"]
        out += [f"{key}={values[key]}" for key in extra]
    return "\n".join(out) + "\n"


@functools.cache
def read_ssm(path):
    """KEY -> value for every parameter under `path`, decrypted. Runs on the
    machine running pyinfra, with its AWS credentials."""
    result = subprocess.run(
        [
            "aws", "ssm", "get-parameters-by-path",
            "--region", AWS_REGION,
            "--path", path,
            "--recursive",
            "--with-decryption",
            "--query", "Parameters[].[Name,Value]",
            "--output", "json",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Reading {path} from SSM failed:\n{result.stderr.strip()}")
    return {name.rsplit("/", 1)[1]: value for name, value in json.loads(result.stdout)}


def load_secrets(kind):
    """Secrets for `kind` ("backend" or "ui") from SSM, or from
    pyinfra/secrets/<kind>.env with --data secrets_source=local."""
    if SECRETS_SOURCE == "local":
        path = SECRETS / f"{kind}.env"
        if not path.exists():
            raise RuntimeError(f"{path} is missing; see pyinfra/README.md, 'Secrets'.")
        return read_env(path)
    path = f"{SSM_PREFIX}/{kind}/"
    values = dict(read_ssm(path))
    if not values:
        raise RuntimeError(
            f"No parameters under {path} in SSM ({AWS_REGION}). Load them with "
            f"pyinfra/push-secrets.py; see pyinfra/README.md, 'Secrets'."
        )
    return values


def graph_credentials():
    """The nginx login in front of Oxigraph: the backend's
    GRAPHDATABASE_USERNAME/PASSWORD, which the graph server's nginx is set
    up with, so the two always match."""
    secrets = load_secrets("backend")
    user, password = secrets.get("GRAPHDATABASE_USERNAME"), secrets.get("GRAPHDATABASE_PASSWORD")
    if not (user and password):
        raise RuntimeError(
            "GRAPHDATABASE_USERNAME and GRAPHDATABASE_PASSWORD must be set in the backend "
            "secrets: they're the login for Oxigraph's nginx."
        )
    return user, password


# ---- Operations both servers run ---------------------------------------------

def host_basics(swap_gb=4):
    server.shell(
        name=f"Create and enable a {swap_gb} GB swap file",
        commands=[
            f"test -f /swapfile || (fallocate -l {swap_gb}G /swapfile && chmod 600 /swapfile && mkswap /swapfile)",
            "swapon --show=NAME --noheadings | grep -qx /swapfile || swapon /swapfile",
        ],
        _sudo=True,
    )
    files.line(
        name="Keep the swap file across reboots",
        path="/etc/fstab",
        line="/swapfile none swap sw 0 0",
        _sudo=True,
    )
    apt.packages(
        name="Install Docker, Compose, git and the AWS CLI",
        packages=["docker.io", "docker-compose-v2", "git", "awscli"],
        update=True,
        cache_time=3600,
        _sudo=True,
    )
    server.user(
        name="Add ubuntu to the docker group",
        user="ubuntu",
        groups=["docker"],
        append=True,
        _sudo=True,
    )
    # Docker commands run under sudo: the docker group change above only
    # takes effect in new login sessions.
    server.shell(
        name=f"Create the {DOCKER_NETWORK} Docker network",
        commands=[
            f"docker network inspect {DOCKER_NETWORK} >/dev/null 2>&1 "
            f"|| docker network create {DOCKER_NETWORK}"
        ],
        _sudo=True,
    )


def check_out(repos):
    """repos: (url, path, ref). The infrastructure repo is checked out at this
    deploy's own commit; the others at a branch, pulled."""
    for url, path, ref in repos:
        commands = [f"test -d {path}/.git || git clone --quiet {url} {path}"]
        if path == UI_DIR:
            # .env.local is tracked in brainkb-ui. Put the committed copy back
            # before pulling so a pull can't conflict with ours; ours is
            # written again afterwards.
            commands.append(f"cd {path} && (git checkout -- .env.local 2>/dev/null || true)")
        if path == INFRA_DIR:
            commands.append(f"cd {path} && git fetch --quiet origin && git checkout --quiet --detach {ref}")
            label = ref[:12]
        else:
            commands.append(
                f"cd {path} && git fetch --quiet origin && git checkout --quiet {ref} "
                f"&& git pull --quiet --ff-only origin {ref}"
            )
            label = ref
        server.shell(name=f"Check out {Path(path).name} at {label}", commands=commands)


# `brainkb-graph-count` prints the store's record count (quads in the
# default and named graphs). The data move and the backup checks use it.
GRAPH_COUNT_SCRIPT = f"""#!/usr/bin/env bash
# Number of records in the sandbox's Oxigraph store. Written by pyinfra.
set -euo pipefail
docker run --rm --network {DOCKER_NETWORK} curlimages/curl:8.10.1 -sSf -X POST \\
  -H 'Content-Type: application/sparql-query' -H 'Accept: application/sparql-results+json' \\
  --data-binary 'SELECT (COUNT(*) AS ?n) WHERE {{ {{ ?s ?p ?o }} UNION {{ GRAPH ?g {{ ?s ?p ?o }} }} }}' \\
  "http://${{1:-{OXIGRAPH_CONTAINER}}}:7878/query" | grep -oE '"value" *: *"[0-9]+"' | grep -oE '[0-9]+'
"""


def install_graph_count():
    files.put(
        name="Install brainkb-graph-count",
        src=io.StringIO(GRAPH_COUNT_SCRIPT),
        dest="/usr/local/bin/brainkb-graph-count",
        mode="755",
        _sudo=True,
    )


# ---- Nightly graph backup ---------------------------------------------------
# A full export of the store (GET /store as gzipped N-Quads), which Oxigraph
# serves from a consistent snapshot without stopping. It's written to a local
# temp file first and uploaded to S3 only once complete, so a failed export
# never replaces a good backup. The instance's IAM role may write and read
# backups/ only. Runs on whichever server holds the graph.

BACKUP_CRON = "/etc/cron.d/brainkb-graph-backup"


def install_backup(bucket):
    script = f"""#!/usr/bin/env bash
# Nightly export of the sandbox's graph store to S3. Written by pyinfra.
set -euo pipefail
export AWS_DEFAULT_REGION={AWS_REGION}
dest="s3://{bucket}/{BACKUP_PREFIX}/graph-$(date -u +%Y-%m-%d).nq.gz"
tmp="$(mktemp /var/tmp/graph-backup.XXXXXX)"
trap 'rm -f "$tmp"' EXIT
docker run --rm --network {DOCKER_NETWORK} curlimages/curl:8.10.1 -sSf \\
  -H 'Accept: application/n-quads' http://{OXIGRAPH_CONTAINER}:7878/store | gzip -1 > "$tmp"
aws s3 cp --only-show-errors "$tmp" "$dest"
echo "$(date -Is) wrote $dest ($(stat -c %s "$tmp") bytes)"
"""
    files.put(
        name="Install the nightly graph backup script",
        src=io.StringIO(script),
        dest="/usr/local/bin/brainkb-graph-backup",
        mode="755",
        _sudo=True,
    )
    files.put(
        name="Run the graph backup nightly (03:17 UTC)",
        src=io.StringIO(
            "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
            "17 3 * * * root /usr/local/bin/brainkb-graph-backup >> /var/log/brainkb-graph-backup.log 2>&1\n"
        ),
        dest=BACKUP_CRON,
        mode="644",
        _sudo=True,
    )
