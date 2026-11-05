# Isolated Harness — Quick Start

Use `isolated-harness` to open the full Codex CLI in a selected project directory. Codex sessions, Skills, configuration, plugins and MCP state remain in the project's `.contained-harness/` directory. The host authorization is mounted privately only while the container is running.

## Requirements

- Node.js 20 or later
- Docker Desktop running
- An active Codex login on the host (`codex login`)

## Run from a checkout — no npm installation

The package has no third-party runtime dependencies. Clone the repository and
run its CLI with Node.js directly:

```sh
git clone https://github.com/ConcentricCirclesMRTT/Isolated-Harness.git
cd Isolated-Harness
node bin/contained-harness.mjs image build
node bin/contained-harness.mjs environment prebuild drawing-review
node bin/contained-harness.mjs codex --workspace /path/to/project --environment drawing-review-v1
```

These commands work without a published npm package or a global installation.
Examples below use `isolated-harness`; from a checkout, substitute
`node /absolute/path/Isolated-Harness/bin/contained-harness.mjs`.

## Optional: install the command from your checkout

```sh
npm install --global .
isolated-harness image build
```

Run the install command in the repository. The installed package contains the
Dockerfile, so subsequent image builds work from any directory. For development,
`npm link` creates a command that follows edits in the checkout; a copied global
installation needs reinstalling after source changes.

## Automatic harness upgrades

Codex and other registered harnesses check for a new stable program version on
startup by default. Checks are shared per harness/CPU platform and cached for
one hour; an open online session also rechecks hourly. Only the program is upgraded; prepared Python/browser dependencies
are reused. A failed automatic update keeps the existing program usable.

Inside the container these commands also work:

```sh
codex update
# Or use the tool-independent entry point:
harness-update
# Codex's npm upgrade prompt uses this route too:
npm install -g @openai/codex@latest
```

The runner installs a new program release in a separate directory, verifies it,
and switches the shared selection atomically. New invocations use the new
version; an already-running process can finish using its previous release.
Program releases are shared read-only, while each chat retains its own state.

To skip automatic checks or run a fixed version:

```sh
isolated-harness codex --workspace /path/to/project --no-auto-update
isolated-harness codex --workspace /path/to/project --harness-version 0.165.0
```

`--no-auto-update` skips this session's automatic checks; it does not freeze
the shared selection against updates made by another session. Use
`--harness-version` for a fixed release; `0.165.0` above is an example pin.
Offline sessions use cached programs or initialize Codex from the existing
image and reject download/update requests. Unpinned invocations can still see
a shared release selected by another online session. Pinned sessions do not
change the shared selection.
Updating the packaged base image is a separate maintenance operation:

```sh
isolated-harness image update
```

This refreshes the fallback image and eligible prepared-image registrations.
To refresh a named environment's dependencies, including a toolset changed
in a writable session, use `environment update <name>`.

## Other harnesses

Claude Code uses the same automatic program updater and its own project home:

```sh
isolated-harness harness run claude-code --workspace /path/to/project
```

Complete that harness's official login in its isolated home. This launcher does
not inherit the host's Claude configuration or credentials.

Register another npm-distributed harness using its package and executable name:

```sh
isolated-harness harness register --id my-agent --package my-agent-cli --command my-agent
isolated-harness harness run my-agent --workspace /path/to/project
isolated-harness harness update my-agent
```

The generic launcher forwards arguments after `--` to the selected CLI. Both
Codex's specialized interactive/batch adapters and generic launchers use the
same update protocol. Non-npm distributions need an installer adapter.

## Reuse a prepared environment

Build a bundled environment once for durable system packages, Python libraries,
and browser binaries. Each later workspace reuses the resulting local Docker
image instead of downloading tools into `.tools/`:

```sh
isolated-harness environment prebuild drawing-review
isolated-harness codex --workspace /path/to/project --environment drawing-review-v1
```

`browser-review` includes Chromium; `python-analysis` and `document-review`
cover smaller analysis and document tasks. See [Custom environments](ENVIRONMENTS.md)
for all presets, custom specifications, TLS certificates, and reset workflow.

## Manage environments

Built and imported toolsets share one inventory and one launch option:

```sh
isolated-harness environment list
isolated-harness environment inspect drawing-review-v1
isolated-harness environment update drawing-review-v1
isolated-harness environment update --all
isolated-harness environment verify drawing-review-v1
isolated-harness environment prune --dry-run
```

Import a compatible Linux runtime from an earlier project once:

```sh
isolated-harness environment import --name my-tools \
  --source /path/to/earlier-project/runtime --base drawing-review-v1
isolated-harness codex --workspace /path/to/new-project --environment my-tools
```

Existing managed imports appear automatically in `environment list`. Updates
are verified before selection; running sessions retain their previous revision.
Environments are writable by default: dependencies installed under the prepared
runtime are saved when the session closes and reused by later sessions.
Use `--environment-mode readonly` to keep the tool revision fixed, or
`environment mode my-tools readonly` to change the environment's default.
One writable session per environment is allowed alongside readonly sessions.
Old revisions are collected automatically after sessions close, retaining the
current and previous revisions plus active readers. macOS/APFS uses native
copy-on-write clones. Cache collection uses budgets with deferral for active
data and Docker-retained references, rather than a hard quota on disk usage.
Use `environment list --json` for scripts. See [environment management](ENVIRONMENTS.md)
for updates from a new specification/source, removal and cache reuse.

## Open Codex in a project

```sh
isolated-harness codex \
  --workspace /path/to/project \
  --environment drawing-review-v1
```

This opens the native Codex terminal UI. The project is mounted as `/workspace`
so edits reach the project directly. State may look like:

```text
<project>/
└── .contained-harness/
    └── codex/
        ├── contained-harness.json
        ├── auth.json              # empty host-login mount placeholder
        └── ...                    # Codex-managed state after real sessions
```

The listing illustrates project-owned state; exact Codex database filenames
depend on the CLI version. Codex creates session, log, Skill, plugin and
configuration files as needed. `auth.json` is an empty placeholder in the
project; the usable host-login projection is removed after the container exits.
Named sessions choose a separate Codex home but keep access to the same mounted
project files. See [session scope](USAGE.md#session-and-workspace-scope).

## Resume a session

Exit, then use the same workspace to open Codex's native picker of prior chats
stored for that workspace:

```sh
isolated-harness codex \
  --workspace /path/to/project \
  --environment drawing-review-v1 \
  -- resume
```

To resume the most recent Codex thread without opening the picker:

```sh
isolated-harness codex \
  --workspace /path/to/project \
  --environment drawing-review-v1 \
  -- resume --last
```

You can also open the normal Codex UI and use its native resume workflow.
Select the environment again on each launch; resuming a chat does not select
the named toolset automatically.

## Common variants

Pass a model and web-search setting through to Codex:

```sh
isolated-harness codex --workspace /path/to/project --skills inherited -- \
  --model gpt-5.6-luna --search
```

Load only named local Skills:

```sh
isolated-harness codex --workspace /path/to/project \
  --skills /path/to/skills/review-skill \
  --skills /path/to/skills/exchange-skill
```

Keep separate state for an audit session in the same project:

```sh
isolated-harness codex --workspace /path/to/project \
  --session audit --skills inherited
```

That state is saved at `<workspace>/.contained-harness/sessions/audit/codex`.

`contained-harness` remains an alias for compatibility.
