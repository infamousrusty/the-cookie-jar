# Project dashboard

Where this repository stands: releases, pull requests, checks, dependencies, findings,
and two work queues, one for Claude and one for the owner. It reads GitHub, the package
registries and this clone, and changes nothing. It is a tool for whoever maintains the
project. It is in no image and no release.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r dashboard/requirements.txt
cd dashboard
export DASHBOARD_GITHUB_TOKEN=…     # optional, read-only; without it: public data, 60 requests an hour
python -m project_dashboard serve   # http://127.0.0.1:8765/
```

| Command | Does |
| --- | --- |
| `serve` | Serves the dashboard on this machine and reads again every 30 minutes |
| `collect` | Reads once, keeps the snapshot and lists what could not be read |
| `export page.html` | Writes the last snapshot as one file that needs no server |
| `sbom bill.json` | Writes the dependency inventory as CycloneDX 1.6 |

Everything else is in [docs/project-dashboard.md](../docs/project-dashboard.md).
