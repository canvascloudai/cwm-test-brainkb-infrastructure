# PyInfra: set up the sandbox servers

`deploy.py` does steps 2–6 of `../sandbox/new-server-setup.md` on the
OpenTofu-managed sandbox instance in one command: swap, Docker,
Node/PM2, the three repos, both env files, the backend stack and the UI.
With a graph server (`enable_graph_server` in tofu), it also sets up
Oxigraph and its nginx there (see "Graph server").
OpenTofu builds the server (`../tofu/environments/sandbox/`); PyInfra
sets up what runs on it.

It's safe to re-run. Each step skips what's already in place, so the same
command deploys new code, and also rebuilds a fresh instance from nothing.

| File | What it is |
|---|---|
| `inventory.py` | Finds the instance from `tofu output` |
| `deploy.py` | Runs `app.py` on the app server and `graph.py` on the graph server |
| `app.py` | The app server's setup steps |
| `graph.py` | The graph server's setup steps (see "Graph server") |
| `deploy_common.py` | Code both use: secrets, checkouts, the backup script |
| `ssh-via-ssm.sh` | Connects without port 22 (see "How it connects") |
| `push-secrets.py` | Stores secrets in SSM Parameter Store (see "Secrets") |
| `fetch-secrets.sh` | One-time copy of the env files already on the server |
| `copy-old-graph.sh` | One-time copy of the old sandbox's graph data (see "Copying the old sandbox's graph data") |
| `secrets/` | Optional local secrets, only for the one-time move or `secrets_source=local`. Gitignored; never commit it. |

## One-time setup on your laptop

1. Python and PyInfra:

       python3 -m venv .venv && source .venv/bin/activate
       pip install -r pyinfra/requirements.txt

2. AWS access: the AWS CLI (`brew install awscli`), the Session Manager
   plugin (`brew install --cask session-manager-plugin`), and an SSO
   login for account 164409279158.

   `sensein-sso` in the commands here is the name of an AWS CLI
   **profile**, an entry in your own `~/.aws/config`. It isn't an
   account or a shared setting, so create it once:

       aws configure sso

   When asked, give:
   - SSO start URL: `https://mit.awsapps.com/start`
   - the region it asks for
   - account: `164409279158`
   - role: `AdministratorAccess` (or whichever your login offers for that account)
   - default region: `us-east-2`
   - profile name: `sensein-sso`. Any name works; this one matches the commands here.

   Then, in each new terminal:

       aws sso login --profile sensein-sso
       export AWS_PROFILE=sensein-sso

   Check it with `aws sts get-caller-identity`: it should show account
   164409279158 and an `AWSReservedSSO_...` role. If it shows an IAM user
   (`user/<name>`) instead, the profile isn't in use, and connecting fails
   with `not authorized to perform: ec2-instance-connect:SendSSHPublicKey`.

3. OpenTofu initialised for the sandbox, so `tofu output` works:

       (cd tofu/environments/sandbox && tofu init -backend-config=backend.hcl)

4. An SSH key pair. Any key works; it's only used for the session (see
   below). If you don't have `~/.ssh/id_ed25519`:

       ssh-keygen -t ed25519

   To use a different key: `export BRAINKB_SSH_KEY=~/.ssh/other_key`.

## Secrets

Secrets live in **AWS SSM Parameter Store**, one encrypted `SecureString`
parameter per key, so nobody needs a secrets file:

- `/brainkb/sandbox/backend/<KEY>` for the backend `.env` (passwords, JWT
  secrets, API keys, OAuth client IDs and secrets)
- `/brainkb/sandbox/ui/<KEY>` for the UI `.env.local` (only
  `NEXTAUTH_SECRET` is required)

`deploy.py` reads them with your AWS credentials when you run it, merges
them into `sandbox/backend.env.template` and `sandbox/ui.env.template`, and
writes the result to the server. Ports, the `test.*` URLs,
`CORS_ALLOWED_ORIGINS` and the Oxigraph paths are always set by
`deploy.py`, so stored values for those don't matter.

Day to day, use `push-secrets.py`:

    pyinfra/push-secrets.py backend --list                     # key names (never values)
    pyinfra/push-secrets.py backend --set GLOBUS_CLIENT_SECRET # prompts for the value
    pyinfra/push-secrets.py backend --delete SOME_KEY          # asks first

Then re-run the deploy (`--data build_ui=false` if only backend values
changed). A key that's in SSM but not in the template is still written to
the server (at the end of the file), so delete keys that are no longer
used rather than leaving them. Avoid `aws ssm put-parameter --value ...` for secrets: it leaves
the value in your shell history.

**One-time move from local files.** For a server that was set up by hand,
or if you already have `pyinfra/secrets/*.env`:

    pyinfra/fetch-secrets.sh                                   # copies the server's env files down
    pyinfra/push-secrets.py backend pyinfra/secrets/backend.env
    pyinfra/push-secrets.py ui pyinfra/secrets/ui.env
    rm -r pyinfra/secrets                                      # no longer needed

Empty values are skipped (SSM doesn't store empty strings; they render as
the template's blank default). For a brand-new setup, store each key with
`--set`. Generate the session key with `openssl rand -base64 32`.

To deploy from local files instead (offline, or before the parameters
exist), add `--data secrets_source=local`; it reads
`pyinfra/secrets/backend.env` and `ui.env`.

Who can read them: anyone whose AWS role allows `ssm:GetParameter*` on
`/brainkb/sandbox/*` and `kms:Decrypt` on the default `aws/ssm` key. The
SSO AdministratorAccess role can. Standard parameters with the AWS-managed
key are free.

## Run it

From anywhere in the repo:

    pyinfra pyinfra/inventory.py pyinfra/deploy.py

PyInfra first lists what would change on the server and asks before
doing it. Add `-y` to skip the question.

The server runs this repo at the **same commit as your checkout**:
`deploy.py` writes the env files from your local templates, and the
server's copy supplies `docker-compose.yml`, so the two have to match.
The deploy stops before doing anything if your checkout has uncommitted
changes to tracked files, or if its commit isn't pushed to GitHub. To
deploy a different version of this repo, check it out locally first.
If your branch is behind its copy on GitHub (usually a forgotten
`git pull`), it says by how many commits and asks before deploying the
older version.

Reading that list: plain shell steps (installs, checkouts, builds,
checks) always count as a change, because PyInfra can't predict them;
each one skips itself when there's nothing to do. "Write the backend
.env" showing `-` means the stored secrets match what's on the server.
"Write the UI .env.local" can show `-` in the preview but still report a
change: the brainkb-ui checkout step restores the repo's committed copy
of that tracked file before pulling, and the write step then puts ours
back. The content ends up the same.

**Don't print secrets.** Run the deploy without `--diff`: with it,
PyInfra prints the changes to the env files, secret values included. On
the server, `docker compose config`, `docker inspect` and `cat .env`
also show them. Don't paste their output into chat, issues or Slack
when debugging; share key names instead.

Options (`--data key=value`, repeatable):

| Option | Default | Use |
|---|---|---|
| `brainkb_branch` | `main` | Deploy a BrainKB branch |
| `ui_branch` | `main` | Deploy a brainkb-ui branch |
| `build_ui` | `true` | `false` skips the UI rebuild, which takes ~10 minutes |
| `use_graph_server` | `true` | `false` runs Oxigraph on the app server again (see "Graph server") |
| `load_backup` | — | Graph server only: `latest` or a file name in `backups/`, loaded into an empty store |

For example:

    pyinfra pyinfra/inventory.py pyinfra/deploy.py --data brainkb_branch=my-feature --data build_ui=false

With a graph server, one run deploys both servers. `--limit sandbox`
deploys only the app server, `--limit graph` only the graph server.

The run ends by checking that the backend services are `RUNNING` (all but
`ml_service`, which is turned off) and
that the UI answers 200 on port 3000. It fails if they don't.

## FSx: removed

The sandbox no longer uses FSx (decided 2026-12-14): the graph is on the
server's own disk (`/home/ubuntu/oxigraph-db`) and the nightly backups go
straight to S3. Earlier deploys mounted FSx at `/fsx`; the deploy now
removes that mount and its `/etc/fstab` line. It stops instead if
`/home/ubuntu/oxigraph-db` holds no Oxigraph store, so a graph still on
FSx is never cut off.

**Order matters when turning FSx off.** A Lustre mount whose file system
is gone hangs whatever touches it (Docker, on 2026-11-09). So:

1. deploy (this removes the mount from the server),
2. then `tofu apply` with `enable_fsx = false`, which deletes the file
   system. The S3 bucket and everything in it stay.
3. then deploy again. The deploy reads the backup bucket from tofu's
   outputs, which only update on apply, so the first deploy skips the
   S3 backup script and leaves the old FSx one in place.

`copy-old-graph.sh` (below) reads its files through `/fsx`, so it no
longer works as it is. It was a one-time copy (#20); the new setup starts
with a fresh graph.

## Graph server

The graph database runs on a server of its own (decided 2026-12-15):
Oxigraph now, QLever on another server later, so the two can be
compared. `enable_graph_server = true` in `sandbox.tfvars` creates it
(`tofu/modules/brainkb/graph.tf`):

- a server with no public hostname, in the app server's network
  (`graph_instance_type`; r8g.large, 16 GB, since 2026-12-16);
- an EBS volume of its own for the graph, mounted at `/data/oxigraph`
  (the store is in `/data/oxigraph/store`). Tofu won't delete it
  (`prevent_destroy`), so replacing the server keeps the data;
- a security group that opens only port 7878, Oxigraph's nginx, and only
  to the app server. nginx asks for the backend's
  `GRAPHDATABASE_USERNAME`/`GRAPHDATABASE_PASSWORD`; Oxigraph itself has
  no login and isn't published;
- its own IAM role: SSM, and the nightly backups (they move here from
  the app server).

The backend reaches it as `oxigraph-nginx`, the name nginx had on the
app server, through a hosts entry (`sandbox/docker-compose.graph-server.yml`):
the backend only sends the nginx login when the address contains
"nginx". On the app server, Oxigraph and its nginx are then off (the
`local-graph` compose profile), and their old data in
`/home/ubuntu/oxigraph-db` stays, so going back is a deploy.

**First rollout, in this order:**

1. Take a fresh backup on the app server, which still holds the live
   graph (writes after it aren't moved):

       sudo /usr/local/bin/brainkb-graph-backup

2. `tofu apply` in `tofu/environments/sandbox`: creates the server, its
   volume and role, and moves the backup permission from the app server
   to the graph server.
3. Set up the graph server and load the backup:

       pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit graph --data load_backup=latest

   It formats the new volume, starts Oxigraph and nginx, loads the
   newest backup in S3 (about 6 minutes for 23 million records), and
   installs the nightly backup. `load_backup` only loads into an empty
   store; it stops otherwise.
4. Switch the app server:

       pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit sandbox

   It checks first that the graph server answers with the login and has
   records, and stops without changing anything if not. Then it points
   the backend at it, removes the local Oxigraph and nginx containers,
   and removes the app server's backup schedule.
5. Compare the record count on the graph server (`brainkb-graph-count`
   there) with the backup's, and click through test.brainkb.org.

**Going back** to Oxigraph on the app server, with its old data:

    pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit sandbox --data use_graph_server=false

The old store in `/home/ubuntu/oxigraph-db` is untouched by the switch.
It holds the graph as it was at the switch, not writes made on the graph
server since. The nightly backup doesn't run there in that case (the
permission is on the graph server's role).

**Changing its size** (`graph_instance_type`, `graph_data_volume_size_gb`
in `sandbox.tfvars`):

- A bigger data volume is an in-place change. AWS allows one change per
  volume every 6 hours, and no shrinking. The next deploy
  (`--limit graph`) grows the filesystem while it's mounted.
- Another type of the same kind (Graviton to Graviton, Intel to Intel)
  is also in place: tofu stops the server, changes it and starts it
  again (a few minutes down). Then deploy `--limit graph`, which sets
  Oxigraph's memory limit to the server's memory less 3 GB.
- Between Intel and Graviton (`t3.medium` to `r8g.large`, say), tofu
  replaces the server: a new one with the Ubuntu image for its
  architecture, and the same data volume attached. The new server has a
  new private IP, so:

  1. Take a backup first, on the graph server:
     `sudo /usr/local/bin/brainkb-graph-backup`.
  2. `tofu apply`; the plan shows the graph server replaced and the
     data volume unchanged (stop if it shows the volume replaced).
  3. `pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit graph`
     (no `load_backup`: the store is already on the volume). Check that
     the record count it prints matches the one before.
  4. `pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit sandbox`,
     to point the backend at the new IP.

## Graph backups

When the sandbox has its S3 data bucket (`enable_data_bucket = true`), `/usr/local/bin/brainkb-graph-backup` runs every
night at 03:17 UTC (`/etc/cron.d/brainkb-graph-backup`), on the server
that holds the graph: the graph server when there is one, otherwise the
app server. It:

- exports the whole store (`GET /store`, gzipped N-Quads), which Oxigraph
  serves from a consistent snapshot without stopping;
- writes it to a local temp file, and uploads it to
  `s3://sensein-brainkb-sandbox-data/backups/graph-<date>.nq.gz` only
  once complete, so a failed export never replaces a good backup.

S3 deletes backups after `backup_retention_days` (30 by default; an S3
lifecycle rule set by tofu). The instance's IAM role may write and read
`backups/` only. The AWS CLI on the server uses that role; no keys are
stored. Its log is `/var/log/brainkb-graph-backup.log`.

To run it by hand: `sudo /usr/local/bin/brainkb-graph-backup`.

**After the first deploy with backups, check them once,** on the server:

1. Run the backup by hand, then confirm the file is in S3:

       sudo /usr/local/bin/brainkb-graph-backup
       aws s3 ls s3://sensein-brainkb-sandbox-data/backups/

2. Restore it into a spare Oxigraph and compare counts. This leaves the
   live store alone:

       f=/var/tmp/restore-test.nq.gz
       aws s3 cp s3://sensein-brainkb-sandbox-data/backups/graph-<date>.nq.gz "$f"
       img=$(cd ~/sandbox-workspace/brainkb-infrastructure/sandbox && sudo docker compose config --images | grep oxigraph/oxigraph)
       sudo mkdir -p /var/tmp/restore-test
       zcat "$f" | sudo docker run --rm -i -v /var/tmp/restore-test:/data "$img" load --location /data --format nq --non-atomic
       sudo docker run -d --name oxigraph-restore-test --network brainkb-sandbox-network -v /var/tmp/restore-test:/data "$img" serve --location /data --bind 0.0.0.0:7878
       sleep 10; brainkb-graph-count oxigraph-restore-test; brainkb-graph-count
       sudo docker rm -f oxigraph-restore-test && sudo rm -r /var/tmp/restore-test "$f"

   `$img` is the Oxigraph image pinned in `sandbox/docker-compose.yml`,
   the version the live store runs; it works even if the container is gone,
   and Docker pulls the image if it isn't on the server. `--non-atomic`
   keeps the load from holding the whole file in memory, which a 4 GB
   server may not have.

   The two counts should match (23,472,446 at the 2026-11-06 copy, plus
   anything added since).

To restore for real, load a file the same way into the live store's
directory with Oxigraph stopped, as `copy-old-graph.sh import` does (#20).

Backups written to `/fsx/backups/` by earlier deploys reached
`s3://sensein-brainkb-sandbox-data/backups/` through the FSx link, so
they are in the same place, and expire under the same rule.

## Copying the old sandbox's graph data (needed FSx)

The old sandbox (sandbox.brainkb.org, sharing the production host) keeps
its graph data on that host's disk. `copy-old-graph.sh` copies it into
the tofu sandbox's Oxigraph, in two steps:

    pyinfra/copy-old-graph.sh export
    pyinfra/copy-old-graph.sh import old-sandbox-<date>.nq.gz   # the name export prints

`export` counts the old sandbox's records and streams the whole store, as
gzipped N-Quads, to `s3://<data bucket>/migrations/`. It only reads: the
old sandbox keeps running, and nothing is written on the production host.
The file then shows up on FSx at `/fsx/migrations/`, and stays in S3 as a
backup.

`import` checks the new Oxigraph is empty, loads the file with Oxigraph's
bulk loader (`oxigraph load`), compacts the store for faster reads
(`oxigraph optimize`), and checks the record counts match. The
bulk loader needs the database to itself, so the sandbox's Oxigraph is
stopped while it runs and started again afterwards. Loading through the
HTTP API instead holds the whole load in memory, which a 4 GB instance
can't do for the old sandbox's ~23 million records. It refuses to load into a non-empty store, because
a second import would duplicate blank nodes; `FORCE=1` overrides that
(fine when the only records are the few the backend writes at startup).

The graphs also have to be registered in the app's Postgres database
(spaces, which graphs belong to them, members and permissions); without
that the UI says "graph is not part of any space". Copy the old
sandbox's whole app database with:

    pyinfra/copy-old-graph.sh postgres

It shows the space counts on both sides and asks for `yes`, because it
**replaces** the new sandbox's database (users, spaces, permissions,
jobs). It dumps the old database (`pg_dump`, read only) to the same S3
folder, stops the new sandbox's backend, restores the dump
(`pg_restore --clean --single-transaction`, so a failure changes
nothing), starts the backend again and compares the counts.

**Delete the Postgres dump once the migrated sandbox is confirmed.** It
holds users' emails, roles, PAT records and stored OAuth tokens, and
nothing removes it on its own: the bucket's 30-day rule only expires
*old* versions. Remove it from FSx (on the server; the S3 link doesn't
export deletes) and every version of it from S3 (from a laptop):

    sudo rm /fsx/migrations/old-sandbox-postgres-*.dump
    b=sensein-brainkb-sandbox-data; p=migrations/old-sandbox-postgres-
    aws s3api delete-objects --bucket $b --delete "$(aws s3api list-object-versions --bucket $b --prefix $p --query '{Objects: Versions[].{Key: Key, VersionId: VersionId}}' --output json)"
    aws s3api list-object-versions --bucket $b --prefix $p    # should list nothing

The graph export (`old-sandbox-*.nq.gz`) can stay, as a snapshot of the
old sandbox.

The export and the record counts reach Oxigraph directly on each host's
`brainkb-sandbox-network` with a throwaway `curlimages/curl` container,
so no Oxigraph password is involved. The production host is reached over
SSH on its public IP (it has port 22 open and no SSM role), with a
60-second key from EC2 Instance Connect, the same as `ssh-via-ssm.sh`
does for the sandbox.

If port 22 on the production host is closed later (SSM only), the
script's `prod()` step has to switch to an SSM tunnel too.

## How it connects

The sandbox instance has no inbound SSH port (by design; see the tofu
sandbox README). `ssh-via-ssm.sh` is used as the SSH `ProxyCommand`. It:

1. pushes your public key to the instance with **EC2 Instance Connect**
   (valid for 60 seconds, so no permanent key is installed on the
   server), then
2. opens an **SSM Session Manager** tunnel to the instance's sshd and
   carries the SSH connection over it.

`inventory.py` writes `pyinfra/.ssh_config` (gitignored) with this set up,
so it exists only after one `pyinfra pyinfra/inventory.py ...` run. Plain
`ssh` to the instance (without that file) can't connect: there's no
port 22. With the file, and `AWS_PROFILE` set, you can use it for a
normal shell too:

    ssh -F pyinfra/.ssh_config "$(cd tofu/environments/sandbox && tofu output -raw instance_id)"

Without the repo set up, a shell needs only the AWS CLI, the plugin and
the profile:

    aws ssm start-session --profile sensein-sso --region us-east-2 --target "$(cd tofu/environments/sandbox && tofu output -raw instance_id)"

(or the instance ID, `i-008a0c667a85dd0f4` today), then `sudo su - ubuntu`.
The console's **Session Manager** tab works too; its **EC2 Instance
Connect** tab doesn't, because it needs port 22.

This is option 2 ("SSM-based execution") of `decisions.md` §5.

## Not covered

- Creating the server itself: that's `tofu apply`.
- OAuth callback URLs at GitHub/ORCID/Globus.
- Loading data into Oxigraph, MCP, Ollama, and production.
