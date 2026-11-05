# Isolated Harness — Implementation Status

Status: **Active implementation record**  
Last updated: **2026-11-05**

## Implemented

- Unified environment inventory and selection for prepared images and imported
  Linux tool bundles, with metadata-only adoption of existing runtime imports.
- Environment inspect/import/update/remove commands, human-readable listings
  and explicit JSON output. Removal markers prevent adopted imports returning.
- Explicit toolset refresh bypasses completed snapshots while retaining
  download caches and package constraints. Imported updates create new tool
  revisions. Both publish only after offline verification.
- Writable environments by default, persistent readonly/writable policy and
  per-session overrides for Codex and generic Harness launchers. Dependency
  changes publish a verified revision on session close; unchanged sessions
  retain their revision. Readers keep their original snapshot and a write
  lease prevents conflicting installs or maintenance.
- Prepared image tools are exported into reusable cached local seeds. Writable
  sessions use native APFS clones on macOS and filesystem reflinks where available;
  pip/npm download caches are shared independently of published tool revisions.
- Atomic session pins, current/previous revision retention, Docker mount/image
  reference checks, seven-day failed-save recovery and scoped storage pruning.
  Image ownership labels prevent automatic cleanup crossing managed state roots.
- Default cache budgets: 4 GiB image seeds, 1 GiB managed downloads and 4 GiB
  disposable Harness BuildKit records. Namespace-filtered overflow cleanup
  excludes shared image layers and other projects' caches;
  unrelated Docker repositories, volumes and unclassified caches remain.
- First exports use Docker's file-copy operation so root-only Playwright
  metadata becomes readable by the host/session user without privileged agents.


- Automatic Harness program releases are independent of fallback images and
  runtime dependencies. Startup/hourly checks, the in-container `codex update`
  and npm upgrade routes, and generic `harness-update` share a serialized,
  verified release store. Offline sessions reject update requests; exact
  version pins fix the release independently of shared updates.
- Generic npm harness registration/launch is available, including Claude Code
  with its own project home. The specialized JSONL batch adapter remains Codex.
- A private file-based update broker exposes only the selected registered
  package/version operation. Sessions mount program releases read-only and
  never receive the Docker socket or host runner configuration.


- One-command `image update` resolves npm's stable Codex version and rebuilds
  eligible prepared-image registrations while retaining dependency snapshots.
  Saved/imported toolsets use `environment update`. Environment identities
  record the actual base image ID.
- Prepared toolsets share local Docker layers and build-only pip/browser
  download caches. All presets expose `/workspace/runtime`.
- Prepared-image promotion checks offline Python imports, browser launches and
  the fallback Codex version. Saved/imported toolset promotion inventories
  installed packages and checks Python/SSL or Node plus detected browsers.
  These checks do not prove that every installed tool works.
- Imported toolsets use content digests and verified revisions under one
  environment name. Session mounts set Python `PATH`, npm prefix and browser
  destination to the selected toolset.

- Versioned JSON `RunSpec`, preflight, non-mutating Docker plan, image build,
  and streamed `run` lifecycle for the `codex-cli` adapter.
- Direct directory mounts with canonical-path checks, independent `rw`/`ro`
  modes, overlap rejection, runner-state rejection, and protected
  container-path rejection.
- Container hardening: read-only root, non-root process, dropped capabilities,
  no-new-privileges, tmpfs `/tmp`, a selected isolated `CODEX_HOME`, and explicit
  `offline` mode with `--network none`.
- `host-codex` login projection imports only `auth.json`, with no host chat
  history or arbitrary configuration. The usable projection is removed on
  exit. One-shot homes are deleted; selected persistent chat/project homes
  remain for resume.
- Docker Desktop proxy integration on macOS: system HTTP(S) proxy settings are
  mapped to `host.docker.internal` for contained runs. A caller may provide an
  explicit public CA PEM file; the runner copies it into the session home and
  records only that a trust bundle was provided.
- Explicit local Skill snapshots, content digests, and run-local registration.
- Explicit stdio/HTTPS MCP declarations rendered into the batch Codex config.
  HTTPS bearer authentication refers to an environment-variable name; stdio
  environment declarations are supplied explicitly.
- JSONL lifecycle events, stdout/stderr capture, redacted receipts, and unit
  tests for mount, login, capability, proxy, plan, and cleanup behavior.
- `isolated-harness codex`: an interactive direct-mount launcher for the real
  Codex CLI. It forwards Codex arguments without wrapping or limiting the TUI,
  snapshots explicitly selected Skills or a deliberate host Skill inheritance
  into the workspace-owned Codex home, and supports Codex `resume`, MCP, and
  plugin state directly from that workspace. The host auth projection remains
  a private temporary file mount. For older execution images missing `ps`,
  interactive launches can add the installed Codex release's `--no-daemon`
  option; new images include `procps` and verify `ps` before activation.

## Live acceptance evidence

Storage acceptance on 2026-11-05 verified native APFS `clonefile` support and
three successive writable drawing-environment revisions with offline Python
and Chromium verification. A readonly session retained revision 2 while the
writer advanced to revision 4; closing that reader collected revision 2 while
retaining revisions 3 and 4. All 64 automated tests passed, including recovery,
cache limits, active references, foreign-image ownership and legacy migration.

Scoped local cleanup removed 21 old Harness image tags. Docker's reported
image usage fell from 53.37 GB to 45.15 GB and build cache from 21.14 GB to
16.61 GB. Host available space measured immediately before and after this
cleanup rose from about 74.5 GiB to 83.1 GiB. Docker retained about 14.5 GB of
identified cache records after filtered cleanup; the report marks those bytes
as deferred rather than claiming the 4 GiB threshold was enforced. No global
Docker prune was performed. The installed CLI still launched the selected
workspace successfully after cleanup.

Codex startup acceptance on 2026-11-05 exercised the real terminal UI rather
than only `--version`. The selected drawing environment was rebuilt as
revision 2 with `procps`, reusing its existing Python/browser layers. The
original workspace command reached a ready Codex 0.166.0 UI in background-server
mode and exited cleanly. An older image missing `ps` also reached the UI through
the automatic `--no-daemon` fallback. All 69 automated tests passed after this
fix, including image-readiness and launch-compatibility regressions.

On 2026-11-05, a writable session based on the cached analysis environment
installed a local Python wheel and npm CLI with network disabled. Closing the
session verified and published revision 2. A new offline readonly container
imported the Python module and ran the npm CLI, and a write into its tool
directory failed as expected. The test used temporary managed storage and left
the user's registered environments unchanged.
Offline launcher checks also opened Codex CLI and Claude Code with writable
defaults, then Claude with a readonly override. Version-only sessions left the
environment revision unchanged.

Automatic-upgrade acceptance: the container's npm upgrade route upgraded an
existing Codex CLI `0.153.4` installation to `0.165.0`; the new version ran in
the same container, and the previous release still ran afterward. Claude Code
`2.1.312` installed through the generic launcher and reported its version.
These checks exercised program installation/upgrade without model calls.

On 2026-10-29, the base and all four registered environments were upgraded to
Codex CLI `0.165.0`. Offline probes imported their declared Python packages
and launched the browser in both browser presets. The stronger probe found
and repaired a missing browser revision in the drawing environment. Two
temporary project sessions opened the prepared drawing environment offline,
reported the new Codex version, and left no runtime copy in either workspace.
Unchanged prebuilds reused the selected local images.

### Initial model-run evidence (2026-09-18)

Docker Desktop `28.2.2` and an isolated image containing `codex-cli 0.155.0`
were used for an end-to-end run. The agent received a host-login projection,
ran as uid `501:20` with a single temporary `rw` mount, wrote only the requested
`runner-proof.txt` into that mount, exited with code zero, and had its session
home removed. The receipt records the direct mount, fresh-session state, proxy
status, and no secret values.

In that test, the host network intercepted Codex WebSockets with a certificate
chain not accepted by the Linux client. The runner fell back to HTTPS and
completed the run. This degradation was visible in captured events; it is
not reported as a clean WebSocket connection.

## Remaining work

- Install selected plugins from a run-local marketplace snapshot.
- Add a runner-managed capability catalog and controlled inheritance profiles.
- Add a loopback API, durable runner database, cancellation API, and standardized
  application integration.
- Add Claude and DeepSeek adapters against the same RunSpec and receipt contracts.
- Migrate the existing Tower inventory/UI client to `environment list --json`,
  one environment selection and access-mode-aware runtime instructions.
