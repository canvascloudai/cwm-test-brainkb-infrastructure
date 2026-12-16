"""Set up the sandbox's graph server: Oxigraph and its nginx.

Run through deploy.py, which picks this file for the server in the
inventory's `graph` group (enable_graph_server in tofu). Safe to re-run.

    # The first time: load the graph from a backup in S3.
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit graph --data load_backup=latest
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit graph --data load_backup=graph-2026-12-15.nq.gz

load_backup only loads into an empty store, and stops otherwise. See
pyinfra/README.md, "Graph server".
"""

import io
import sys
from pathlib import Path

from pyinfra import host
from pyinfra.facts.hardware import Memory
from pyinfra.operations import files, server

sys.path.insert(0, str(Path(host.data.repo_root) / "pyinfra"))
from deploy_common import (  # noqa: E402
    BACKEND_DIR, BACKEND_URL, BACKUP_PREFIX, INFRA_DIR, INFRA_URL, OXIGRAPH_CONTAINER,
    check_out, graph_credentials, host_basics, install_backup, install_graph_count,
    local_commit,
)

DATA_BUCKET = host.data.get("data_bucket_name")
VOLUME_ID = host.data.data_volume_id  # vol-0123...
GRAPH_PORT = host.data.graph_port
LOAD_BACKUP = host.data.get("load_backup")  # "latest", a file name in backups/, or None

# The data volume is mounted here; the store is a directory inside it, so
# the filesystem's own lost+found isn't in Oxigraph's way.
MOUNT_POINT = "/data/oxigraph"
STORE_DIR = f"{MOUNT_POINT}/store"
# On Nitro instances an EBS volume is an NVMe device; its stable name
# carries the volume ID without the dash.
DEVICE = f"/dev/disk/by-id/nvme-Amazon_Elastic_Block_Store_{VOLUME_ID.replace('-', '')}"

COMPOSE_DIR = f"{INFRA_DIR}/sandbox/graph"

# Oxigraph gets the server's memory less 3 GB for the OS, nginx and the page
# cache's minimum (at least 3 GB): 12g on a 16 GB server, 3g on 4 GB.
OXIGRAPH_MEM_LIMIT = f"{max(3, int(host.get_fact(Memory) / 1024) - 3)}g"

graph_user, graph_password = graph_credentials()
graph_env = "\n".join([
    "# Written by pyinfra/graph.py.",
    f"OXIGRAPH_DATA_PATH={STORE_DIR}",
    f"GRAPH_PORT={GRAPH_PORT}",
    f"OXIGRAPH_USER={graph_user}",
    f"OXIGRAPH_PASSWORD={graph_password}",
    f"BACKEND_REPO_PATH={BACKEND_DIR}",
    f"OXIGRAPH_MEM_LIMIT={OXIGRAPH_MEM_LIMIT}",
]) + "\n"


# ---- Host basics -----------------------------------------------------------

host_basics(swap_gb=2)

# ---- Data volume -----------------------------------------------------------
# Formatted only if it has no filesystem yet (a new volume), so a re-run, or
# a new server attached to the old volume, keeps the data. Mounted by UUID
# with nofail, so a missing volume doesn't stop the server from booting.

server.shell(
    name=f"Format the data volume if it's new, and mount it at {MOUNT_POINT}",
    commands=[
        f"for i in $(seq 1 30); do [ -e {DEVICE} ] && break; sleep 2; done; "
        f"[ -e {DEVICE} ] || {{ echo 'Data volume {VOLUME_ID} is not attached ({DEVICE} missing).' >&2; exit 1; }}",
        f"blkid {DEVICE} >/dev/null || mkfs.ext4 -q -L oxigraph-data {DEVICE}",
        f"mkdir -p {MOUNT_POINT}",
        f"uuid=$(blkid -s UUID -o value {DEVICE}); "
        f"grep -q \"UUID=$uuid \" /etc/fstab || echo \"UUID=$uuid {MOUNT_POINT} ext4 defaults,nofail 0 2\" >> /etc/fstab",
        f"findmnt -n {MOUNT_POINT} >/dev/null || mount {MOUNT_POINT}",
        # After graph_data_volume_size_gb grows: ext4 grows while mounted,
        # and this does nothing when the filesystem already fills the volume.
        f"resize2fs {DEVICE}",
        f"mkdir -p {STORE_DIR}",
    ],
    _sudo=True,
)

# ---- Code and settings -----------------------------------------------------
# The infrastructure repo for the compose file, BrainKB for nginx.conf.

check_out([
    (INFRA_URL, INFRA_DIR, local_commit()),
    (BACKEND_URL, BACKEND_DIR, host.data.get("brainkb_branch", "main")),
])

files.put(
    name="Write the graph server's .env",
    src=io.StringIO(graph_env),
    dest=f"{COMPOSE_DIR}/.env",
    mode="600",
)

install_graph_count()

# ---- Load a backup (first time only) ---------------------------------------
# Only into an empty store: if Oxigraph is running and has records, or the
# store directory has files while Oxigraph isn't running, it stops without
# changing anything.

if LOAD_BACKUP:
    if not DATA_BUCKET:
        raise SystemExit("load_backup needs the data bucket (enable_data_bucket in tofu).")
    if LOAD_BACKUP == "latest":
        pick = (
            f"name=$(aws s3 ls s3://{DATA_BUCKET}/{BACKUP_PREFIX}/ | awk '{{print $4}}' "
            "| grep -E '^graph-[0-9-]+\\.nq\\.gz$' | sort | tail -1); "
            '[ -n "$name" ] || { echo "No backups found." >&2; exit 1; }'
        )
    else:
        pick = f"name={LOAD_BACKUP}"
    server.shell(
        name=f"Load the graph from S3 backup ({LOAD_BACKUP})",
        commands=[
            "export AWS_DEFAULT_REGION=us-east-2; set -e; "
            f"if docker ps -q -f name=^{OXIGRAPH_CONTAINER}$ | grep -q .; then "
            "n=$(brainkb-graph-count); "
            '[ "$n" = 0 ] || { echo "The store already has $n records; not loading a backup." >&2; exit 1; }; '
            f"(cd {COMPOSE_DIR} && docker compose stop); "
            f"find {STORE_DIR} -mindepth 1 -delete; "
            f"elif [ -n \"$(ls -A {STORE_DIR})\" ]; then "
            f"echo '{STORE_DIR} has files but Oxigraph is not running; check it by hand.' >&2; exit 1; fi; "
            f"{pick}; "
            "f=/var/tmp/graph-load.nq.gz; "
            f"aws s3 cp --only-show-errors s3://{DATA_BUCKET}/{BACKUP_PREFIX}/$name $f; "
            f"img=$(cd {COMPOSE_DIR} && docker compose config --images | grep oxigraph/oxigraph); "
            f"zcat $f | docker run --rm -i --memory {OXIGRAPH_MEM_LIMIT} -v {STORE_DIR}:/data $img "
            "load --location /data --format nq --non-atomic; "
            'rm -f $f; echo "Loaded $name"'
        ],
        _sudo=True,
    )

# ---- Oxigraph and nginx ----------------------------------------------------

server.shell(
    name="Start Oxigraph and its nginx",
    commands=[f"cd {COMPOSE_DIR} && docker compose up -d"],
    _sudo=True,
)
server.shell(
    name="Check Oxigraph answers, and nginx asks for the login",
    commands=[
        "for i in $(seq 1 30); do n=$(brainkb-graph-count 2>/dev/null) && break; sleep 5; done; "
        '[ -n "$n" ] || { echo "Oxigraph is not answering." >&2; exit 1; }; '
        'echo "Oxigraph: $n records"; '
        '[ "$n" -gt 0 ] || echo "The store is empty: load a backup with --data load_backup=latest."',
        # Without the login, nginx should refuse (401): it's up, and protected.
        f"code=$(curl -s -o /dev/null -w %{{http_code}} http://localhost:{GRAPH_PORT}/query); "
        '[ "$code" = 401 ] || { echo "nginx answered $code without a login (expected 401)." >&2; exit 1; }',
    ],
    _sudo=True,
)

# ---- Nightly backup --------------------------------------------------------

if DATA_BUCKET:
    install_backup(DATA_BUCKET)
