# Sandbox environment values. Committed to git — must not contain
# secrets or personal operator IPs.

region = "us-east-2"

# The default VPC in the account, per discovery.md.
vpc_id = "vpc-056bce0f8a2a73bfe"

# All three default-VPC subnets (one per AZ). The EC2 lands in
# subnet_ids[0] — us-east-2a, matching production placement. The ALB
# spans all three for multi-AZ resilience.
subnet_ids = [
  "subnet-04b630da6d9b3674c", # us-east-2a — prod EC2 also here
  "subnet-0d82ab2916c10c979", # us-east-2b
  "subnet-01126225d35c86c11", # us-east-2c
]

# 8 GB (2026-12-15): 4 GB (t3.medium) was too small to judge query speed
# before production. Changing the type is in place: tofu stops the
# instance, changes it and starts it again (a few minutes down, same disk).
# For 16 GB, e.g. "r6i.large", and raise the memory limits in
# sandbox/docker-compose.yml.
instance_type = "t3.large"

# Reuses the existing EC2 key pair in the account (name is a leftover
# from another project per discovery.md; not blocking).
ssh_key_name = "rabbit-mq-server"

# Route 53 hosted zone for brainkb.org, per discovery.md.
hosted_zone_id = "Z06918342ADZVPCW09HXW"

# ssh_allowed_cidrs intentionally not set here — do it locally, via
# sandbox.auto.tfvars (gitignored) or TF_VAR_ssh_allowed_cidrs. See
# README.

# Sandbox ALB routing. Ports are production's own (not the +10000
# shift the co-tenant sandbox uses), since this is a separate instance.
# Hostnames are new test.* names (team decision, 2026-11-02), separate
# from the sandbox.* names the manually-built setup serves, so this
# stack never takes those over. Health check paths are
# "/" for the UI (Next.js will 200 on root) and TBD once each backend
# service confirms its /health endpoint — leaving as "/" (matches all
# non-empty responses of 200-299).
alb_targets = [
  {
    name              = "ui"
    hostname          = "test.brainkb.org"
    port              = 3000
    health_check_path = "/"
  },
  {
    name              = "usermgmt"
    hostname          = "usermanagement.test.brainkb.org"
    port              = 8004
    health_check_path = "/"
  },
  # (mlservice.test.brainkb.org was removed with the ML service, 2026-12-15.)
  # query_service: the co-tenant sandbox (and production) reach it
  # directly on the host's IP and port. Here it goes behind the ALB like
  # the others (decisions.md §7's lean). Keep it last: listener-rule
  # priorities follow list order, so appending leaves the others alone.
  {
    name              = "queryservice"
    hostname          = "queryservice.test.brainkb.org"
    port              = 8010
    health_check_path = "/"
  },
]

# Publish the test.* hostnames as A-ALIAS records pointing at the ALB.
# Turned on 2026-11-02 once the apps were installed on the instance and
# all four hostnames answered through the ALB (UI and usermanagement
# 200, mlservice and queryservice 404 at "/"). Set back to false to
# take the names offline; the rest of the stack stays up.
create_app_dns_records = true

# False: tofu fails rather than replace a Route 53 record that already
# exists. The test.* names are new, so nothing should exist; if one
# does, that's a name clash to sort out by hand, not to overwrite.
# NEVER set true in production — import existing records instead.
dns_allow_overwrite = false

# No FSx (decided 2026-12-14): it held only the nightly backups, which now
# go straight to S3, for about $175/month. Turning it off deletes the file
# system; run the deploy first, so the /fsx mount is gone from the server
# (see pyinfra/README.md). The S3 bucket stays.
enable_fsx = false

# The S3 bucket for nightly graph backups, independent of FSx (2026-12-11:
# backups go straight to S3).
enable_data_bucket = true

# The graph database on a server of its own (decided 2026-12-15): Oxigraph
# now, QLever on another server later, to compare them. The graph is on its
# own EBS volume, which tofu won't delete (prevent_destroy). Rollout order:
# pyinfra/README.md, "Graph server".
enable_graph_server = true

# 16 GB on Graviton (2026-12-16; was t3.medium, 4 GB): Oxigraph is fastest
# when the store fits in memory, and the deploy gives it all but 3 GB.
# r8g.large is about $86/month in us-east-2, r7i.large (Intel) about $97.
# Between two Graviton types, or two Intel types, a change is in place (a few
# minutes down); between Intel and Graviton tofu replaces the server and
# attaches the same data volume to the new one.
graph_instance_type = "r8g.large"

# Room for a restore next to the live store, and for larger test data.
graph_data_volume_size_gb = 100
