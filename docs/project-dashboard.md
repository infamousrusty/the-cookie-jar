# Project dashboard

A page for whoever maintains this repository: what is next, what is stuck, what the
software depends on, and who has to do what. It is not part of the app. No image, bundle
or release holds it.

It only shows what a source says or what a rule on this page concludes from it. What could
not be read is shown as "not known", and never as good.

## The pages

| Page | Answers |
| --- | --- |
| Overview | What is the next step? Is anything wrong? |
| In progress | What is being worked on, and is that seen or only written somewhere? |
| To do: me | What needs the owner: decisions, approvals, settings, sign-offs, tests on a device |
| To do: Claude | Everything else |
| Pull requests, Issues, Branches and activity | Each one by what has to happen next |
| CI and quality | Every workflow, its last 100 runs, failures that came back, gates that are missing |
| Dependencies | Every package, action, image, tool and service, and what brings it in |
| Security and maintenance | Findings with evidence, GitHub's protections, the risk register |
| Roadmap | What is agreed, deferred or only proposed; where the roadmap is behind |
| Sources | What was read, when, how, and what was not |

The address holds the filters and the open record, so Back returns to them and a view can
be bookmarked.

## Run it

It needs Python 3.12 or later, git, and a clone with its history.

```bash
pip install -r dashboard/requirements.txt
cd dashboard && python -m project_dashboard serve
```

`collect`, `export` and `sbom` are described in `dashboard/README.md`. An exported file
holds the whole snapshot: for a private repository it is as private as the repository.

### Settings

| Where | What |
| --- | --- |
| `dashboard/project.toml` | What is true of the project and no source says: branches, documents, thresholds, services, failures by design, corrections to tasks. Reviewed like code |
| A file given with `--config` | How this copy runs. `dashboard/config.example.toml` has every setting |
| `DASHBOARD_GITHUB_TOKEN`, or `GH_TOKEN` | A token, when the settings name none |
| `XDG_STATE_HOME` | Where the state goes without a settings file |
| `HTTPS_PROXY`, `SSL_CERT_FILE` | Honoured, as by other programs |

An unknown setting is an error, so a spelling mistake cannot pass as a default. Settings
that cannot hold end the program with one line and exit code 78.

### GitHub access

Use a GitHub App of your own, installed on this repository only. It asks GitHub for a token
with these permissions, all of them read-only, for one repository and one hour:

| Permission | For | Without it |
| --- | --- | --- |
| Metadata, Contents, Issues, Pull requests, Actions, Checks | Everything on the pages above | Needed |
| Dependabot alerts | Open alerts | "not known" |
| Code scanning alerts | Open alerts | "not known" |
| Secret scanning alerts | How many are open. The secret itself is never asked for, and the answer is never written to disk | "not known" |
| Administration | Who may go around the branch rules | That finding is not made |

If the App lacks one of the last four, the token is asked for without all four. A
fine-grained personal token, read-only and for this repository, works as well
(`token_file`). With no credential the dashboard shows public data, at 60 requests an hour,
which is less than one full collection needs.

### Run it as a service

There is no container for it. It is one process with three packages, for one person, and
it reads a git clone; a container would add an image to build, scan and update and take
nothing away. The unit follows `bridge/systemd/`:

```bash
sudo install -d -m 0755 /opt/cookie-jar-dashboard
sudo git clone --branch dev https://github.com/infamousrusty/the-cookie-jar /opt/cookie-jar-dashboard/repo
sudo python3 -m venv /opt/cookie-jar-dashboard/venv
sudo /opt/cookie-jar-dashboard/venv/bin/pip install -r /opt/cookie-jar-dashboard/repo/dashboard/requirements.txt
sudo install -d -m 0755 /etc/cookie-jar-dashboard
sudo install -m 0644 /opt/cookie-jar-dashboard/repo/dashboard/config.example.toml /etc/cookie-jar-dashboard/config.toml
sudo install -m 0600 -o root the-app-key.pem /etc/cookie-jar-dashboard/github-app.pem
sudoedit /etc/cookie-jar-dashboard/config.toml   # app_id, installation_id, private_key_file
sudo cp /opt/cookie-jar-dashboard/repo/dashboard/systemd/cookie-jar-dashboard.service /etc/systemd/system/
sudo systemctl enable --now cookie-jar-dashboard
curl http://127.0.0.1:8765/healthz
```

Dependencies, workflows and documents are read from the clone. Keep it at the newest `dev`
(`git pull --ff-only`, from a timer if you like); the Sources page says when it is behind.

### Reach it from another machine

The least exposed way is a tunnel: `ssh -L 8765:127.0.0.1:8765 host`, or Tailscale Serve.
Otherwise put a reverse proxy with HTTPS in front of it, on the same host. The proxy
connects to loopback, so `host` stays as it is; set `password_file` and name the proxy's
host in `allowed_hosts`. An address other than loopback is refused without
`password_file`, `behind_https_proxy = true` and `allowed_hosts`. The proxy should add
`Strict-Transport-Security`.

## How it is built

```text
collect/     http         three hosts, cache, limits, retries      credentials  App or token
             github       what GitHub says                         git          the clone
             manifests    what the files declare                   registries   PyPI, OSV
             documents    roadmap, backlog, risks, order of work
normalise    GitHub's answers → the records of model.py
rules/       records, findings, health, tasks: pure functions
build        runs it all → one snapshot (JSON)
server       read-only HTTP            export  one HTML file        sbom  CycloneDX
static/      the interface: plain modules, no build step, no package
```

The interface knows the records and nothing of GitHub. Another source needs a collector and
a normaliser. The reasons are in
[ADR-0090](architecture/decisions/0090-a-read-only-dashboard-over-the-projects-own-sources.md).

Every record carries its source, address, time of change, and whether the source says it
("verified") or a rule concludes it ("inferred"). The source carries when and how it was
read: live, cached or local.

## The rules

**Checks.** "Passing" needs every check that the branch's rules require to have reported
success on that commit. If one is missing the state is "incomplete". A run that waits for
approval is not a pass.

**Health checks.** Ten, each with its rule and evidence. They are counted and not added up.

**Who does it.** A task is the owner's when it needs a person's authority, hands or
account; a source that names the owner decides. Everything else is Claude's. An issue that
somebody outside the project opened is first the owner's to accept.

**Where tasks come from.** The order of work in issue #89, open pull requests, issues, the
roadmap's open rows and decisions, findings, and the list for a real Biscuit. Only what the
owner's side wrote in issue #89 is read, because anybody can comment there. Most sources
state no acceptance criteria. The dashboard then gives its own and says so.

**Done.** A task leaves the list when its source says that it is finished. The dashboard
marks nothing as done.

**Stale.** The thresholds are in `project.toml` and on the Sources page.

### Dependencies

Read from the requirement files and locks, Dockerfiles, workflows and local actions, scripts
that name an image by digest, the integration's and the app's manifests, the ESPHome
configurations, and the services in `project.toml`. A lock from pip-compile gives the
transitive packages and what brings them. A file without a lock gives only what it names.

| Shown as | Means |
| --- | --- |
| none known | An advisory source was asked about this exact version and named nothing. It is dated |
| known vulnerabilities | It named some |
| not scanned | No exact version, or no source for this kind |
| could not be scanned | The source did not answer |
| answer is old | The last answer is older than a day |

[OSV](https://osv.dev) is asked first and gives CVSS. If it does not answer, PyPI's own
advisory data is used for Python packages; it has no severity. The blocking gate stays the
one in CI ([quality gates](security/quality-gates.md)).

The SBOM describes the repository. For an installed app use the one attached to its release.

## Security

| Threat | Control |
| --- | --- |
| Text from an issue or pull request runs in the page | Elements are made from text only; no HTML sink in the source (tested); Content Security Policy without `unsafe-*`; Trusted Types |
| A page on another site reads the dashboard | Unknown `Host` names are refused; no CORS; `frame-ancestors 'none'` |
| A page on another site starts collections | That one route needs a header such a page cannot send, and a minute's pause |
| Somebody on the network opens it | Loopback only, unless a password and HTTPS are in place; ten wrong passwords lock for five minutes |
| The credential leaks | Read-only and short-lived; sent to `api.github.com` only; redirects are not followed; not in logs, errors, cache, snapshot or page |
| Content from GitHub gives orders | The order of work is read from trusted authors only, as data; nothing is ever executed |
| A malicious or broken answer | Size, time and page limits; a record of the wrong form is dropped and counted |
| The dashboard is taken over | It can write nothing at GitHub; the unit runs it without privileges on a read-only system |

What leaves the machine: requests to `api.github.com`; package names to `pypi.org`; package
names and versions to `api.osv.dev`. The browser talks to the dashboard only.

There are no accounts and no roles: whoever has the password sees everything. For more than
one reader put a proxy with sign-in in front.

## Operation

- **Cache and state.** `cache/` holds GitHub's answers, for a private repository its content
  too. Files are readable by their owner only and are deleted 30 days after they were last
  read afresh. `snapshot.json` is the last result. Nothing needs a backup: delete the folder
  and it is collected again.
- **Refresh.** Every 30 minutes, or with "Read again". Unchanged answers cost nothing
  against GitHub's limit.
- **Health.** `/healthz` answers 200 when there is something to show.
- **Log.** Standard error: starts, failed collections, answers taken from the cache, refused
  sign-ins. No content of an answer.
- **Update.** `git pull`, `pip install -r dashboard/requirements.txt`, restart. Dependabot
  watches the requirements.

| Seen | Reason and cure |
| --- | --- |
| "This credential has no access to it" | The App or token lacks that permission. See the table above |
| "The rate limit was reached" | No credential. Give it one |
| "The clone does not hold the newest commit" | `git pull` |
| `unknown_host` | Open it as `localhost` or `127.0.0.1`, or add the name to `allowed_hosts` |
| A service "is no longer in" its file | The line moved. Correct `project.toml` |
| A task has the wrong owner | Add an `[[override]]` with its reason |

## Tests

`pytest dashboard/tests` needs no network and runs in `ci.yml`. It covers collection,
outages, limits, broken answers, the rules, the server and the interface's source.
`dashboard/tests/browser/check.py` runs the real page in Chromium: axe-core at the
WCAG 2.2 AA rules, layout from 320 to 1920 pixels and with text at 200 %, the keyboard, and
hostile text. It is run by hand, as for the app's own interface.

## Known limits

- Automated checks find a part of what WCAG asks. Nobody has gone through it with a screen
  reader yet.
- Images and downloaded tools have no advisory source here, and container tags are not
  compared with newer ones.
- Licences are what the publishers state.
- The unused-package rule looks for a mention and can be wrong either way.
- GitHub gives the last 100 runs of a workflow and the jobs of the last 40 failed ones; a
  failure that recurs more rarely is not seen.
- The planning backlog has no column for what is done. The dashboard does not guess.
