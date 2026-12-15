"""Deploy the sandbox: app.py on the app server, graph.py on the graph server.

    pyinfra pyinfra/inventory.py pyinfra/deploy.py                   # both servers
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit sandbox   # app server only
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --limit graph     # graph server only
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --data brainkb_branch=my-branch
    pyinfra pyinfra/inventory.py pyinfra/deploy.py --data build_ui=false

The graph server exists only with enable_graph_server in tofu. See
pyinfra/README.md.
"""

from pathlib import Path

from pyinfra import host, local

HERE = Path(host.data.repo_root) / "pyinfra"
local.include(str(HERE / ("graph.py" if "graph" in host.groups else "app.py")))
