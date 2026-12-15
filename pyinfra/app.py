"""Install and start BrainKB on the sandbox's app server.

The automated version of sandbox/new-server-setup.md, steps 2-6: swap,
Docker, Node/PM2, the three repos, both env files, the backend stack and
the UI. Safe to re-run: each step skips what's already in place, so the
same command also deploys new code. Run through deploy.py, which runs
graph.py on the graph server instead (see pyinfra/README.md).
"""

import io
import sys
from pathlib import Path

from pyinfra import host
from pyinfra.operations import files, server

sys.path.insert(0, str(Path(host.data.repo_root) / "pyinfra"))
from deploy_common import (  # noqa: E402
    BACKEND_DIR, BACKEND_URL, BACKUP_CRON, INFRA_DIR, INFRA_URL, OXIGRAPH_CONTAINER,
    UI_DIR, UI_URL, check_out, host_basics, install_backup, install_graph_count,
    load_secrets, local_commit, render_env, REPO_ROOT,
)

HOSTNAME = host.data.public_hostname  # test.brainkb.org

REPOS = [
    (INFRA_URL, INFRA_DIR, local_commit()),
    (BACKEND_URL, BACKEND_DIR, host.data.get("brainkb_branch", "main")),
    (UI_URL, UI_DIR, host.data.get("ui_branch", "main")),
]

BUILD_UI = str(host.data.get("build_ui", True)).lower() not in ("false", "0", "no")

# FSx is no longer used (decided 2026-12-14): the deploy removes the /fsx
# mount that earlier deploys set up (below), so tofu can then delete the
# file system without leaving a mount behind that hangs whatever touches it.
FSX_MOUNT_POINT = "/fsx"

DATA_BUCKET = host.data.get("data_bucket_name")

# Oxigraph's data on this server's own disk, from before the graph server.
# Kept after the switch (not deleted), so going back is only a deploy.
OXIGRAPH_DATA_DIR = "/home/ubuntu/oxigraph-db"

# The graph server (enable_graph_server in tofu), or None: then Oxigraph
# runs here, as before. The backend reaches the graph server's nginx under
# the name oxigraph-nginx (a hosts entry, docker-compose.graph-server.yml):
# the backend only sends the nginx login when the address contains
# "nginx", and it ignores GRAPHDATABASE_PORT when the address is a URL.
GRAPH = host.data.get("graph")
# --data use_graph_server=false: back to Oxigraph on this server, with its
# data in OXIGRAPH_DATA_DIR (as it was before the switch).
if str(host.data.get("use_graph_server", True)).lower() in ("false", "0", "no"):
    GRAPH = None
GRAPH_SETTINGS = (
    {
        "COMPOSE_FILE": "docker-compose.yml:docker-compose.graph-server.yml",
        "COMPOSE_PROFILES": "",
        "GRAPH_SERVER_IP": GRAPH["private_ip"],
        "GRAPHDATABASE_HOSTNAME": "oxigraph-nginx",
        "GRAPHDATABASE_PORT": str(GRAPH["port"]),
    }
    if GRAPH
    else {
        "COMPOSE_FILE": "docker-compose.yml",
        "COMPOSE_PROFILES": "local-graph",
    }
)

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
    **GRAPH_SETTINGS,
}
UI_SETTINGS = {
    "NEXTAUTH_URL": f"https://{HOSTNAME}",
    "PM2_APP_NAME": "brainkb-ui-sandbox",
    "PORT": "3000",
}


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

host_basics()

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

check_out(REPOS)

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

install_graph_count()
server.shell(
    name=f"Keep Oxigraph's data in {OXIGRAPH_DATA_DIR}",
    commands=[f"mkdir -p {OXIGRAPH_DATA_DIR}"],
    _sudo=True,
)

if GRAPH:
    # Before the backend is pointed at the graph server: it answers, with
    # the login in .env, and holds a graph. Stops here otherwise, leaving
    # everything as it was. The login stays inside the containers (read
    # from .env there), out of the command line and the deploy's output.
    graph_url = f"http://{GRAPH['private_ip']}:{GRAPH['port']}/query"
    server.shell(
        name="Check the graph server answers and has data",
        commands=[
            f"n=$(docker run --rm --env-file {INFRA_DIR}/sandbox/.env curlimages/curl:8.10.1 sh -c "
            "'curl -sSf --max-time 60 -u \"$GRAPHDATABASE_USERNAME:$GRAPHDATABASE_PASSWORD\" -X POST "
            "-H \"Content-Type: application/sparql-query\" -H \"Accept: application/sparql-results+json\" "
            "--data-binary \"SELECT (COUNT(*) AS ?n) WHERE { { ?s ?p ?o } UNION { GRAPH ?g { ?s ?p ?o } } }\" "
            f"{graph_url}' | grep -oE '\"value\" *: *\"[0-9]+\"' | grep -oE '[0-9]+'); "
            '[ "${n:-0}" -gt 0 ] || { echo "The graph server is empty or not answering; backend not switched." >&2; exit 1; }; '
            'echo "Graph server: $n records"'
        ],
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

if GRAPH:
    # Oxigraph and its nginx are in the local-graph profile, which `up`
    # leaves alone when it's off, so they're removed by name. Their data
    # in OXIGRAPH_DATA_DIR stays.
    server.shell(
        name="Remove the local Oxigraph and its nginx (the graph server has them now)",
        commands=[f"cd {INFRA_DIR}/sandbox && docker compose --profile local-graph rm -sf oxigraph oxigraph-nginx"],
        _sudo=True,
    )
    # The backups come from the graph server now.
    files.file(
        name="Remove the nightly graph backup here (the graph server runs it)",
        path=BACKUP_CRON,
        present=False,
        _sudo=True,
    )
elif DATA_BUCKET:
    install_backup(DATA_BUCKET)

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
