"""Install and start BrainKB on the OpenTofu-managed sandbox instance.

The automated version of sandbox/new-server-setup.md, steps 2-6: swap,
Docker, Node/PM2, the three repos, both env files, the backend stack and
the UI. Safe to re-run: each step skips what's already in place, so the
same command also deploys new code.

Usage (from anywhere in the repo; see pyinfra/README.md):

    pyinfra pyinfra/inventory.py pyinfra/deploy.py
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --data brainkb_branch=my-branch
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --data build_ui=false
"""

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
HOSTNAME = host.data.public_hostname  # test.brainkb.org

WORKSPACE = "/home/ubuntu/sandbox-workspace"
INFRA_DIR = f"{WORKSPACE}/brainkb-infrastructure"
BACKEND_DIR = f"{WORKSPACE}/BrainKB"
UI_DIR = f"{WORKSPACE}/brainkb-ui"

INFRA_URL = "https://github.com/sensein/brainkb-infrastructure.git"


def local_commit():
    """The commit this checkout is on, which the server then checks out too.

    deploy.py and the env templates are read from this checkout, while the
    compose file is used from the server's. Pinning the server to the same
    commit keeps them in step, so the deploy stops if that commit can't be
    reproduced there: uncommitted changes to tracked files, or a commit
    that isn't on GitHub yet.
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


INFRA_COMMIT = local_commit()

REPOS = [
    (INFRA_URL, INFRA_DIR, INFRA_COMMIT),
    ("https://github.com/sensein/BrainKB.git", BACKEND_DIR, host.data.get("brainkb_branch", "main")),
    ("https://github.com/sensein/brainkb-ui.git", UI_DIR, host.data.get("ui_branch", "main")),
]

BUILD_UI = str(host.data.get("build_ui", True)).lower() not in ("false", "0", "no")

# FSx is no longer used (decided 2026-12-14): the deploy removes the /fsx
# mount that earlier deploys set up (below), so tofu can then delete the
# file system without leaving a mount behind that hangs whatever touches it.
FSX_MOUNT_POINT = "/fsx"

# The S3 bucket for the nightly graph backups (enable_data_bucket or
# enable_fsx in tofu). How long backups are kept is an S3 lifecycle rule
# (backup_retention_days in tofu), not this script.
DATA_BUCKET = host.data.get("data_bucket_name")
BACKUP_PREFIX = "backups"

# Oxigraph's live data stays on the server's own disk, as in production.
OXIGRAPH_DATA_DIR = "/home/ubuntu/oxigraph-db"

# Values that differ from the co-tenant sandbox the templates were written
# for. They're applied last, so they win over anything in the secrets files
# (which may be copies of the co-tenant .env files).
BACKEND_SETTINGS = {
    "API_TOKEN_PORT": "8000",
    "QUERY_SERVICE_PORT": "8010",
    "USERMANAGEMENT_SERVICE_PORT": "8004",
    "UI_PORT": "3000",
    "USERMANAGEMENT_PUBLIC_BASE_URL": f"https://usermanagement.{HOSTNAME}",
    "USERMANAGEMENT_FRONTEND_CALLBACK_URL": f"https://{HOSTNAME}/auth/callback",
    "CORS_ALLOWED_ORIGINS": f"https://{HOSTNAME}",
    # Data in a directory on the server's disk; temp files on a local named
    # volume. The co-tenant .env points these at directories that don't
    # exist here.
    "OXIGRAPH_DATA_PATH": OXIGRAPH_DATA_DIR,
    "OXIGRAPH_TMP_PATH": "",
}
UI_SETTINGS = {
    "NEXTAUTH_URL": f"https://{HOSTNAME}",
    "PM2_APP_NAME": "brainkb-ui-sandbox",
    "PORT": "3000",
}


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
    values = read_ssm(path)
    if not values:
        raise RuntimeError(
            f"No parameters under {path} in SSM ({AWS_REGION}). Load them with "
            f"pyinfra/push-secrets.py; see pyinfra/README.md, 'Secrets'."
        )
    return values


backend_values = {**load_secrets("backend"), **BACKEND_SETTINGS}
backend_env = render_env((REPO_ROOT / "sandbox" / "backend.env.template").read_text(), backend_values)

ui_secrets = load_secrets("ui")
if not ui_secrets.get("NEXTAUTH_SECRET"):
    raise RuntimeError(
        "NEXTAUTH_SECRET is missing from the UI secrets. Set one with: "
        "pyinfra/push-secrets.py ui --set NEXTAUTH_SECRET  (generate it with: openssl rand -base64 32)"
    )
ui_template = (
    (REPO_ROOT / "sandbox" / "ui.env.template")
    .read_text()
    .replace("http://<host>:18010", f"https://queryservice.{HOSTNAME}")
    .replace("sandbox.brainkb.org", HOSTNAME)
)
ui_env = render_env(ui_template, {**ui_secrets, **UI_SETTINGS})


# ---- Host basics -----------------------------------------------------------

server.shell(
    name="Create and enable a 4 GB swap file",
    commands=[
        "test -f /swapfile || (fallocate -l 4G /swapfile && chmod 600 /swapfile && mkswap /swapfile)",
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

server.shell(
    name="Install nvm, Node 20 and PM2",
    commands=[
        "test -s $HOME/.nvm/nvm.sh || curl -fsSo- https://raw.githubusercontent.com/nvm-sh/nvm/v0.40.1/install.sh | bash",
        "bash -c '. $HOME/.nvm/nvm.sh && nvm install 20 >/dev/null && (command -v pm2 >/dev/null || npm install -g pm2)'",
    ],
)

# ---- Remove the FSx mount ---------------------------------------------------
# Earlier deploys mounted FSx at /fsx (an fstab automount line). Before tofu
# deletes the file system, the mount and its fstab line have to go: a Lustre
# mount whose server is gone hangs whatever touches it (Docker, on
# 2026-11-09). Stops first if Oxigraph's store isn't on the local disk yet,
# so a graph still living on FSx is never cut off.

server.shell(
    name=f"Remove the FSx mount at {FSX_MOUNT_POINT}",
    commands=[
        f"if grep -qE '[[:space:]]{FSX_MOUNT_POINT}[[:space:]]+lustre' /etc/fstab || findmnt -n {FSX_MOUNT_POINT} >/dev/null; then "
        f"[ -e {OXIGRAPH_DATA_DIR}/CURRENT ] || "
        f"{{ echo 'No Oxigraph store in {OXIGRAPH_DATA_DIR}; it may still be on {FSX_MOUNT_POINT}. Not removing the mount.' >&2; exit 1; }}; "
        f"sed -i -E '\\|[[:space:]]{FSX_MOUNT_POINT}[[:space:]]+lustre|d' /etc/fstab; "
        "systemctl daemon-reload; "
        f"systemctl stop fsx.automount fsx.mount 2>/dev/null || true; "
        f"umount -l {FSX_MOUNT_POINT} 2>/dev/null || true; "
        f"echo 'Removed the {FSX_MOUNT_POINT} mount'; fi",
        # The Lustre client: kernel modules from AWS's repo, removed with it.
        "! dpkg-query -W 'lustre-client-modules-*' >/dev/null 2>&1 || "
        "DEBIAN_FRONTEND=noninteractive apt-get purge -y -qq 'lustre-client-modules-*' 'lustre-client-utils'",
        "rm -f /etc/apt/sources.list.d/fsxlustreclientrepo.list",
    ],
    _sudo=True,
)

# ---- Code ------------------------------------------------------------------

for url, path, branch in REPOS:
    commands = [f"test -d {path}/.git || git clone --quiet {url} {path}"]
    if path == UI_DIR:
        # .env.local is tracked in brainkb-ui. Put the committed copy back
        # before pulling so a pull can't conflict with ours; ours is
        # written again below.
        commands.append(f"cd {path} && (git checkout -- .env.local 2>/dev/null || true)")
    if path == INFRA_DIR:
        # A commit, not a branch: the one this deploy is running from.
        commands.append(f"cd {path} && git fetch --quiet origin && git checkout --quiet --detach {branch}")
        label = branch[:12]
    else:
        commands.append(
            f"cd {path} && git fetch --quiet origin && git checkout --quiet {branch} "
            f"&& git pull --quiet --ff-only origin {branch}"
        )
        label = branch
    server.shell(name=f"Check out {Path(path).name} at {label}", commands=commands)

# ---- Settings --------------------------------------------------------------

files.put(
    name="Write the backend .env",
    src=io.StringIO(backend_env),
    dest=f"{INFRA_DIR}/sandbox/.env",
    mode="600",
)
files.put(
    name="Write the UI .env.local",
    src=io.StringIO(ui_env),
    dest=f"{UI_DIR}/.env.local",
    mode="600",
)

# ---- Backend ---------------------------------------------------------------
# Docker commands run under sudo: the docker group change above only takes
# effect in new login sessions.

server.shell(
    name="Create the brainkb-sandbox-network Docker network",
    commands=[
        "docker network inspect brainkb-sandbox-network >/dev/null 2>&1 "
        "|| docker network create brainkb-sandbox-network"
    ],
    _sudo=True,
)
# `brainkb-graph-count` prints the store's record count (quads in the
# default and named graphs). The move below and the backup checks use it.
GRAPH_COUNT_SCRIPT = """#!/usr/bin/env bash
# Number of records in the sandbox's Oxigraph store. Written by pyinfra/deploy.py.
set -euo pipefail
docker run --rm --network brainkb-sandbox-network curlimages/curl:8.10.1 -sSf -X POST \\
  -H 'Content-Type: application/sparql-query' -H 'Accept: application/sparql-results+json' \\
  --data-binary 'SELECT (COUNT(*) AS ?n) WHERE { { ?s ?p ?o } UNION { GRAPH ?g { ?s ?p ?o } } }' \\
  "http://${1:-brainkb-oxigraph-sandbox}:7878/query" | grep -oE '"value" *: *"[0-9]+"' | grep -oE '[0-9]+'
"""
files.put(
    name="Install brainkb-graph-count",
    src=io.StringIO(GRAPH_COUNT_SCRIPT),
    dest="/usr/local/bin/brainkb-graph-count",
    mode="755",
    _sudo=True,
)

server.shell(
    name=f"Keep Oxigraph's data in {OXIGRAPH_DATA_DIR}",
    commands=[f"mkdir -p {OXIGRAPH_DATA_DIR}"],
    _sudo=True,
)
server.shell(
    name="Build and start the backend stack",
    commands=[f"cd {INFRA_DIR}/sandbox && docker compose up -d --build"],
    _sudo=True,
)
server.shell(
    name="Wait for all backend services to be RUNNING",
    # Not expected to run: supervisord's own oxigraph program (the compose
    # stack runs Oxigraph in its own container) and ml_service (turned off
    # in sandbox/docker-compose.yml, decided 2026-12-15).
    commands=[
        "for i in $(seq 1 30); do "
        "out=$(docker exec brainkb-unified-sandbox supervisorctl status 2>/dev/null || true); "
        'if [ -n "$out" ] && ! echo "$out" | grep -vE "^(oxigraph|ml_service) " | grep -qv RUNNING; '
        'then echo "$out"; exit 0; fi; '
        "sleep 10; done; "
        'echo "$out"; exit 1'
    ],
    _sudo=True,
)
# ---- Nightly graph backup ---------------------------------------------------
# A full export of the store (GET /store as gzipped N-Quads, the same
# export copy-old-graph.sh uses), which Oxigraph serves from a consistent
# snapshot without stopping. It's written to a local temp file first and
# uploaded to S3 only once complete, so a failed export never replaces a
# good backup. The instance's IAM role may write and read backups/ only.

BACKUP_SCRIPT = f"""#!/usr/bin/env bash
# Nightly export of the sandbox's graph store to S3. Written by pyinfra/deploy.py.
set -euo pipefail
export AWS_DEFAULT_REGION={AWS_REGION}
dest="s3://{DATA_BUCKET}/{BACKUP_PREFIX}/graph-$(date -u +%Y-%m-%d).nq.gz"
tmp="$(mktemp /var/tmp/graph-backup.XXXXXX)"
trap 'rm -f "$tmp"' EXIT
docker run --rm --network brainkb-sandbox-network curlimages/curl:8.10.1 -sSf \\
  -H 'Accept: application/n-quads' http://brainkb-oxigraph-sandbox:7878/store | gzip -1 > "$tmp"
aws s3 cp --only-show-errors "$tmp" "$dest"
echo "$(date -Is) wrote $dest ($(stat -c %s "$tmp") bytes)"
"""

if DATA_BUCKET:
    files.put(
        name="Install the nightly graph backup script",
        src=io.StringIO(BACKUP_SCRIPT),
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
        dest="/etc/cron.d/brainkb-graph-backup",
        mode="644",
        _sudo=True,
    )

# ---- UI --------------------------------------------------------------------

if BUILD_UI:
    server.shell(
        name="Build and (re)start the UI under PM2",
        commands=[
            f"bash -c '. $HOME/.nvm/nvm.sh && cd {UI_DIR} && "
            f"PM2_APP_NAME=brainkb-ui-sandbox PORT=3000 bash bin/up-node.sh'"
        ],
    )

server.shell(
    name="Restart PM2 processes on reboot",
    commands=[
        "bash -c '. $HOME/.nvm/nvm.sh && "
        "sudo env PATH=$PATH pm2 startup systemd -u ubuntu --hp /home/ubuntu >/dev/null && pm2 save'"
    ],
)
server.shell(
    name="Check the UI answers on port 3000",
    commands=[
        "for i in $(seq 1 30); do "
        '[ "$(curl -s -o /dev/null -w %{http_code} http://localhost:3000/)" = 200 ] && exit 0; '
        "sleep 5; done; exit 1"
    ],
)
