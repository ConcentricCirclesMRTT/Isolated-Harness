# Deploying Isolated Harness

Isolated Harness runs beside the service or desktop application that starts
agent work. It is not a remote model gateway: the host retains its existing
provider login, Docker performs the filesystem boundary, and the selected
workspace remains the only project directory mounted into a run.

## Host requirements

- Node.js 20 or later
- Docker Desktop (or a compatible Docker daemon) available to the service user
- A host Codex login for the Codex adapter; generic Harnesses complete their
  own official login in the selected project home
- Read/write access to each workspace that users are allowed to select

Build the immutable base image and any environment presets during deployment,
not when a user starts a chat:

```sh
git clone https://github.com/ConcentricCirclesMRTT/Isolated-Harness.git
cd Isolated-Harness
node bin/contained-harness.mjs image build
node bin/contained-harness.mjs environment prebuild drawing-review
```

The Docker layer cache keeps these system packages, Python libraries and
browser binaries local to the host. A later chat does not reinstall them into
its workspace.
The default build resolves a stable Codex release; use an exact
`--codex-version` only when deliberately pinning the fallback image.

## Service integration

Start the command as the same operating-system user that owns the Codex login
and Docker access. A service can call the checked-out CLI directly; publishing
to npm is not required:

```sh
node /opt/isolated-harness/bin/contained-harness.mjs codex \
  --workspace /srv/engineering/project-a \
  --session project-a-chat-1 \
  --environment drawing-review-v1 \
  --environment-mode readonly \
  -- --model gpt-5.6-luna
```

For a deployment that exposes an app-server over stdio, forward its native
arguments in the same way:

```sh
node /opt/isolated-harness/bin/contained-harness.mjs codex \
  --workspace /srv/engineering/project-a \
  --session cowork-thread-1 \
  --environment drawing-review-v1 \
  --environment-mode readonly \
  -- app-server --stdio
```

The parent service owns the stdio protocol and must terminate the child when
the chat ends. Isolated Harness keeps the chat state inside the mounted
workspace under `.contained-harness/`; the host authorization is projected
only for the lifetime of the container and is removed afterward.

The examples choose readonly tools so several service chats can use the same
environment concurrently. The product default remains writable, with one
writer per environment. A writable chat can add dependencies and publish them
on normal close; later chats then use the new revision.

Assign each Codex service chat a distinct `--session` when it needs a distinct
home. Named homes remain inside the mounted project and are visible as project
files; they do not provide filesystem separation between chats sharing that
project. `--environment-mode readonly` changes tool access, not workspace access.

## Configuration

Set an explicit executable path when the integrating service cannot discover
the command on `PATH`:

```sh
export TOWER_ISOLATED_HARNESS_BIN=/opt/isolated-harness/bin/contained-harness.mjs
```

The Tower Digital Twin integration accepts either that `.mjs` path or a normal
`isolated-harness` executable. Its current source still consumes the older
separate runtime/environment inventory and supplies readonly runtime
instructions. That client needs migration before the unified environment
workflow can be treated as ready in its UI.

Integrating clients should use `environment list --json` and read the
`environments` array, select one `--environment` name, and forward
`--environment-mode` when overriding its access policy. Remove unconditional
readonly runtime instructions from clients that permit writable sessions.
Legacy `runtime list` no longer returns a separate `runtimes` inventory.

Keep the Docker daemon and the host login private to the service account. Do
not bind-mount a shared home directory, another project's workspace, or a
host-wide agent-state directory into a user run.

## Operations

Use these checks before enabling the UI option:

```sh
node bin/contained-harness.mjs environment list
node bin/contained-harness.mjs environment verify drawing-review-v1
node bin/contained-harness.mjs codex --workspace /srv/engineering/project-a \
  --environment drawing-review-v1 --offline -- --version
node bin/contained-harness.mjs environment prune --dry-run
```

To reuse a compatible runtime built by an earlier workspace, import it once:

```sh
node bin/contained-harness.mjs environment import \
  --name drawing-runtime \
  --source /srv/engineering/previous-project/runtime
```

Then select it per run with `--environment drawing-runtime`. Managed tools live
outside the new project workspace. Sessions are writable by default and save
verified revisions on close; set `environment mode drawing-runtime readonly`
for a shared toolset that users should open read-only by default. See
[Custom environments](ENVIRONMENTS.md) for the runtime content contract and
the cache policy.
