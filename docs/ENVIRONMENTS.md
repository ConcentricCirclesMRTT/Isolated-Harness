# Environments

An **environment** is the single reusable toolset you select for an isolated
session. It owns the execution image and its prepared Python, packages and
browsers. Docker dependency snapshots and imported tool bundles are internal
storage; they do not require a second selection or inventory.

```sh
isolated-harness environment list
isolated-harness codex --workspace /path/to/project --environment drawing-review-v1
```

![Environment management](diagrams/environment-runtime.png)

Harness programs (Codex, Claude Code, or a registered CLI) still update
independently. A program update replaces the executable; an environment update
refreshes the toolset. Both retain existing revisions for running processes.

## List and inspect

```sh
isolated-harness environment list
isolated-harness environment inspect drawing-review-v1
isolated-harness environment list --json
isolated-harness environment inspect drawing-review-v1 --json
```

The normal list is a table of names, revisions, access modes, readiness and tools. `inspect`
shows the selected environment's packages, browsers and execution image.
`--json` exposes the full record for application integration, including
internal storage references. Names of built-in recipes are listed separately:

```sh
isolated-harness environment presets
```

Existing managed runtime imports are automatically adopted as environments.
Their files stay in place, and their first revision is marked unverified until
`environment verify` succeeds. Name collisions preserve the existing
registration and assign the imported toolset another name. Removing an adopted
environment does not cause it to reappear on the next inventory scan.

## Writable and readonly sessions

Environments are **writable by default**. A session starts from the selected
revision and gets its own writable tool directory. Python package installs,
global npm tools and browser downloads under `/workspace/runtime` are saved
as a new verified environment revision when the session closes. A later
session selecting the same environment inherits those dependencies, including
when it uses another project or Harness.

```sh
# Set the environment's default access policy:
isolated-harness environment mode my-tools readonly
isolated-harness environment mode my-tools writable

# Override the policy for one session:
isolated-harness codex --workspace /path/to/project --environment my-tools \
  --environment-mode readonly
isolated-harness harness run claude-code --workspace /path/to/project \
  --environment my-tools --environment-mode writable
```

Inside a writable session, use `python -m pip install <package>`,
`npm install -g <tool>` or `python -m playwright install chromium`.
The launcher sets the virtualenv, npm prefix and browser destination to the
environment. Files installed into another project-local virtualenv or directory
remain project files and are not published as environment dependencies.
System directories remain read-only; change OS libraries through an environment
recipe and `environment update`.

Only one writable session or maintenance operation can hold an environment at
a time. Concurrent readonly sessions are allowed and keep the revision they
opened. Newly saved dependencies become available after the writer closes;
running sessions do not change underneath the agent. A second writer receives
an error with guidance to use `--environment-mode readonly` or wait.

Unchanged sessions do not create revisions. Changed toolsets are checked
offline before activation. If verification fails, the previous revision stays
selected and the error reports where the working copy was retained. A killed
launcher does not publish an unfinished session automatically. Readonly
sessions mount the selected tools read-only and never save tool changes.

## Build an environment

```sh
isolated-harness environment prebuild drawing-review
# Or build all bundled recipes:
isolated-harness environment prebuild
```

| Recipe | Default environment name | Tools |
| --- | --- | --- |
| `python-analysis` | `python-analysis-v1` | Python, jsonschema, NumPy, SymPy |
| `document-review` | `document-review-v1` | Python, Poppler, NSS, Pillow, PyMuPDF |
| `browser-review` | `browser-review-v1` | Python Playwright, Chromium |
| `drawing-review` | `drawing-review-v1` | Document tools, numerical libraries, Playwright, Chromium |

An unchanged build reuses its selected revision. For a custom recipe:

```json
{
  "version": "v1",
  "name": "my-tools",
  "baseImage": "codex-cli:local",
  "pythonVersion": "3.12",
  "pip": ["numpy", "pillow", "playwright"],
  "playwright": ["chromium"]
}
```

```sh
isolated-harness environment build --spec /path/to/environment.json
```

Package names and optional exact Python package constraints are accepted;
Dockerfile fragments and arbitrary shell input are rejected. Python toolsets
default to exposing the compatibility path `/workspace/runtime`.

## Import existing tools

A compatible Linux runtime directory becomes an ordinary named environment:

```sh
isolated-harness environment import --name my-tools \
  --source /path/to/earlier-project/runtime --base drawing-review-v1
isolated-harness codex --workspace /path/to/project --environment my-tools
```

The source must contain `python/`, `venv/` and `browsers/`. Executable helper
entries are preserved and download caches are omitted by default. The import
is copied to managed storage and verified before the name is registered. A
prepared base supplies system libraries; if `--base` is omitted, an available
prepared Python environment is selected, preferring `drawing-review-v1`.
Without one, the fallback is `codex-cli:local`.

The original source directory is not mounted into later projects. Existing
legacy imports are adopted in place instead of being copied again.

## Update an environment

```sh
# Refresh the selected toolset using its recorded recipe:
isolated-harness environment update drawing-review-v1

# Refresh all registered environments:
isolated-harness environment update --all

# Change the declared dependencies or version constraints:
isolated-harness environment update my-tools --spec /path/to/environment.json

# Also refresh the upstream Node/Python image tags:
isolated-harness environment update drawing-review-v1 --pull
```

A prepared environment update bypasses the old completed dependency snapshot,
refreshes Debian packages, resolves the declared Python requirements again, and
installs browsers matching Playwright. Download caches are retained. Exact
package pins stay pinned, and Python's declared major/minor version stays the
same. `--pull` additionally refreshes upstream Node/Python images; normal
updates use their locally cached versions.

An imported environment refreshes its registered prepared base and updates a
new copy of its Python packages, npm tools and browsers. Its original bundle remains
available to existing sessions. A bundled Python interpreter is retained;
replace the bundle to change that interpreter or other opaque helper binaries:

```sh
isolated-harness environment update my-tools --source /path/to/new/runtime
```

For a named batch update, each shared registered base is refreshed once. An
update specification must retain the environment name. A machine-private CA
requires the original specification containing its absolute PEM path.

**Activation is verified and atomic.** The new revision must pass its offline
checks before the registration changes. A failed build, install or probe leaves
the previous environment selected. Running containers keep their original
image/tool bundle; reopen the session to use the updated environment.
Refreshing all dependencies to newer releases is explicit. Saved writable
sessions carry forward their actual installed files without an upgrade on
startup; automatic hourly checks apply to the Harness program separately.

## Verify and remove

```sh
isolated-harness environment verify drawing-review-v1
isolated-harness environment remove my-tools
```

Verification runs without network access. It checks prepared Python modules
and launches declared browsers. Imported environments inventory installed
packages and launch their detected Playwright browsers. A successful explicit
verification records readiness and the verification time.

Remove unregisters the environment and removes its selected Docker image tag
when no other environment shares it. A registered base used by another
environment must be retained until its dependents are removed. Shared
snapshots, download caches, old tool revisions and original imported source
data are retained; removal does not promise to reclaim all disk usage.
`environment reset` remains an alias for removal. Storage garbage collection
is not included in this command.

## Storage and reuse

- Environment registrations: `~/.isolated-harness/environments/`.
- Saved tool revisions and writable working copies: `~/.isolated-harness/environment-data/`.
- One-time exports of prepared image tools: `~/.isolated-harness/environment-seeds/`.
- Shared session/import download caches: `~/.isolated-harness/environment-download-cache/`.
- Adopted legacy data: the existing `~/.isolated-harness/runtimes/` directory.
- Prepared image layers and build caches: Docker storage.
- Harness executable releases: `~/.isolated-harness/harness-programs/`.

`ISOLATED_HARNESS_STATE_ROOT` changes the managed state root. These locations
are implementation details; use environment names to manage/select toolsets.
Python/browser assets must match the Linux CPU platform of the container.

Readonly sessions share the selected revision directly. Writable sessions use
filesystem clones where supported, with a file-copy fallback; they never share
a live writable virtualenv. The first writable use of a prepared image exports
its Python/browser directories into a cached local seed. Later sessions reuse
that seed or the saved revision without downloading the runtime again.
`/workspace/runtime` exposes the selected session's tool directory; a readonly
prepared image may expose temporary links to its image layers instead.
Docker may need an empty host mountpoint while a session runs; the
harness removes it afterward if it created it and it is still empty. Project
files, chat state and credentials remain scoped to the session/project.

The default prepared build keeps dependency layers separate from the fallback
Codex payload. Identical toolsets reuse dependency snapshots. BuildKit pip and
browser caches reuse downloads between refreshed builds; browser caches are
scoped by OS/CPU and serialized while being modified. Writable sessions and
imported updates use a separate platform-scoped pip/npm download cache.
Cache contents can include several
browser revisions, so disk usage is not the sum of distinct environments'
reported image sizes.

For older scripts, `runtime list` and `runtime import` redirect to the unified
environment interface, and `--runtime` is a compatibility override. New scripts
use `environment list --json` and one `--environment` selection.
The legacy `--runtime-write` flag selects a writable session; changes are saved
through verified revisions rather than modifying files used by other sessions.
