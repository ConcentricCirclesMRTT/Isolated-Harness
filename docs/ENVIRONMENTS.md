# Environments

A minimal environment spec is `{"name":"browser-review","playwright":["chromium"]}`.
The builder defaults to schema v1 and the local Codex image. Browser declarations
add the Python Playwright package automatically. Python packages or browsers enable
the workspace runtime by default. Explicit v1 settings remain supported.


An **environment** is the single reusable toolset you select for an isolated
session. It owns the execution image and its prepared Python, packages and
browsers. Docker dependency snapshots and imported tool bundles are internal
storage; they do not require a second selection or inventory.
Named environments are supported by `isolated-harness codex` and `harness run`.
The current structured batch RunSpec uses an image directly and does not
publish named-environment changes.

```sh
isolated-harness environment list
isolated-harness codex --workspace /path/to/project --environment drawing-review-v1
```

![Environment management](diagrams/environment-runtime.png)

Harness programs (Codex, Claude Code, or a registered CLI) still update
independently. A program update replaces the executable; an environment update
refreshes the toolset. Both retain existing revisions for running processes.

| What | How it is shared |
| --- | --- |
| Environment tools | Later sessions using the same name receive the saved revision |
| Harness program | Shared program releases update independently; exact version pins stay fixed |
| Project files | Direct workspace writes appear immediately on the host |
| Chat state | Loaded from the selected project/session home or explicit batch chat ID |

Environment readonly mode applies to tools. It does not make project files
read-only or pin the Harness program version.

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
as a new checked environment revision after the container exits and the
launcher completes its save step. A nonzero CLI exit does not itself discard
tool changes. A later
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

Inside a writable session with pip available, use `python -m pip install <package>`,
`npm install -g <tool>` or `python -m playwright install chromium`.
The launcher sets the virtualenv, npm prefix and browser destination to the
environment. Files installed into another project-local virtualenv or directory
remain project files and are not published as environment dependencies.
The saved artifact includes all changed files in the managed tool directory,
not just package-manager records. Keep project/chat data and credentials in
their intended homes rather than the shared tool directory. Imported bundles
use their supplied installers; import verification does not bootstrap pip.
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

A toolset saved from a prepared image also refreshes its system image, using
the recorded base recipe, before updating a copy of the saved tools.
For imported bundles, `--spec` controls requested Python packages and browsers;
change OS libraries through the prepared base's recipe. Updates install or
upgrade requested packages; they do not uninstall every undeclared package
from an existing saved/imported toolset.

During `environment update --all`, each shared registered base is refreshed once. An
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

Verification runs without network access. Prepared images import declared
Python modules and launch declared browsers. Saved/imported toolsets inventory
Python packages and npm package metadata, check basic Python/SSL operation
(or Node when no Python is present), and launch detected Playwright browsers.
They do not import every installed package or execute every npm tool.
A successful explicit verification records readiness and the verification time.

Remove unregisters the environment and collects managed revisions and image
tags no longer needed by another registration or session. A registered base
used by another environment must remain until its dependents are removed.
Original imported source directories and adopted legacy data are retained.
`environment reset` remains an alias for removal.

## Storage and reuse

- Environment registrations: `~/.isolated-harness/environments/`.
- Saved tool revisions and writable working copies: `~/.isolated-harness/environment-data/`.
- Cached exports of prepared image tools: `~/.isolated-harness/environment-seeds/`.
- Shared session/import download caches: `~/.isolated-harness/environment-download-cache/`.
- Adopted legacy data: the existing `~/.isolated-harness/runtimes/` directory.
- Prepared image layers and build caches: Docker storage.
- Harness executable releases: `~/.isolated-harness/harness-programs/`.

`ISOLATED_HARNESS_STATE_ROOT` changes the managed state root. These locations
are implementation details; use environment names to manage/select toolsets.
Python/browser assets must match the Linux CPU platform of the container.

Readonly sessions share the selected revision directly. Writable sessions use
native `/bin/cp -c` clones on macOS/APFS and filesystem reflinks where supported
on Linux, with a file-copy fallback on other filesystems; they never share
a live writable virtualenv. The first writable use of a prepared image exports
its Python/browser directories into a cached local seed. That export is an
additional host copy, separate from Docker's image storage; subsequent APFS
session clones share its blocks until changed. Later sessions reuse the seed
or saved revision. An evicted seed is re-exported from the local image without
downloading it. Unsupported filesystems can fall back to full copies.
`/workspace/runtime` exposes the selected session's tool directory; a readonly
prepared image may expose temporary links to its image layers instead.
During the session that mount covers any existing project `runtime/` directory.
Its original host contents remain in place; write ordinary project outputs
elsewhere in the workspace.
Docker may need an empty host mountpoint while a session runs; the
harness removes it afterward if it created it and it is still empty. Project
files, chat state and credentials remain scoped to the session/project.

The default prepared build keeps dependency layers separate from the fallback
Codex payload. Identical toolsets reuse dependency snapshots. BuildKit pip and
browser caches reuse downloads between refreshed builds; browser caches are
scoped by OS/CPU and serialized while being modified. Writable sessions and
imported updates use a separate platform-scoped pip/npm download cache.
Cache contents can include several browser revisions, so disk usage is not
the sum of distinct environments'
reported image sizes.

For older scripts, `runtime list` and `runtime import` redirect to the unified
environment interface, and `--runtime` is a compatibility override. New scripts
use `environment list --json` and one `--environment` selection.
The legacy `--runtime-write` flag selects a writable session; changes are saved
through verified revisions rather than modifying files used by other sessions.

## Automatic retention and cleanup budgets

These are retention and cleanup policies, not a guarantee that the whole
installation stays below a fixed size. The initial host export consumes space
in addition to Docker images; installed dependencies, retained revisions,
active sessions and Docker-kept references also occupy disk.

| Storage | Default policy |
| --- | --- |
| Environment revisions | Current and previous revision, plus revisions pinned by active sessions |
| Harness program releases | Current and previous release, plus releases needed by active sessions |
| Exported image seeds | 4 GiB total; evict unused seeds by last use |
| pip/npm and imported-update downloads | 1 GiB total across managed download caches |
| Disposable Harness BuildKit records | 4 GiB threshold; on overflow clear reclaimable Harness records; shared image layers are excluded |
| Failed saves and interrupted session data | Retain for recovery for seven days; live working copies remain protected |

Sessions pin their selected revision before mounting it. The collector also
checks Docker containers, including stopped containers, for image and bind
mount references. Closing an unchanged session deletes its working copy;
closing a changed session publishes the new revision and collects older,
unreferenced managed file data. Docker image and BuildKit collection runs after
environment builds, updates and removal, or an explicit `environment prune`.
There is no separate background garbage-collection daemon.
Pins for dead launchers are retired; Docker mounts continue to protect tools
used by surviving containers.

Cache caps are applied when the relevant cache is idle. Active writers,
installers and mounted caches defer collection until a later close/update.
If Docker is unavailable, destructive collection is deferred rather than
guessing which tools are in use. Current dependencies and active sessions can
require more space than the cache limits; these limits are not a quota on
everything installed in an environment.

Inspect or run collection explicitly:

```sh
isolated-harness environment prune --dry-run
isolated-harness environment prune

# Include old Harness image tags from before storage ownership labels:
isolated-harness environment prune --legacy-images --dry-run
isolated-harness environment prune --legacy-images
```

New images carry a managed-storage owner label. Automatic image cleanup
respects that label and retained revision/container references.
Older registrations without recorded revision history may keep an additional
fallback image. The collector does not infer a verified rollback revision
from an arbitrary old tag.
`--legacy-images` additionally considers old Harness tags; unlabelled final
images are considered only for names in the current environment registry.
An explicit legacy collection records the accepted tag/image-ID pairs so
later automatic collections can retire those old images when they fall out
of retention. A tag retargeted to another image is not silently adopted.
The collector never invokes a global Docker system/builder prune. Unrelated
repositories, volumes and unidentified build-cache records are outside its
scope.

BuildKit deletion uses its [description selector](https://docs.docker.com/reference/cli/docker/buildx/prune/#provide-filter-values---filter).
The threshold counts only private Harness records identified from the builder's
inventory. Overflow collection can
empty that disposable cache rather than preserving exactly 4 GiB; prepared
images and saved tool revisions remain available for sessions.
Docker may retain additional cache records through its own image/container
references even after scoped pruning. The report lists `retainedBytes` and a
deferred reason in that case; the collector does not override those references
or run a global prune to force the threshold.

The report's `logicalBytes` is the size of removed files, not a promise of
physical disk space reclaimed. APFS clones share blocks, so adding the `du`
sizes of several revisions overstates their physical footprint. Docker
Desktop's VM disk can also reclaim host space later than Docker's own storage
accounting.
