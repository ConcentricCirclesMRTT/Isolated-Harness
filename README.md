# Isolated Harness

> **A mounted-workspace isolation layer for agent CLIs.**

Isolated Harness starts a real agent harness inside a container, with only the workspace you selected mounted into it. It keeps the agent effective on the real project while isolating unrelated host directories, chat memory, Skills, configuration and tool state.

**Keywords:** agent isolation · mounted workspace · memory isolation · context isolation · authorization projection · Codex CLI · Claude Code · DeepSeek · Skills evaluation · agent pipelines · reproducible experiments

<p align="center">
  <img src="assets/isolated-harness-architecture.png" alt="Isolated Harness: an agent harness operates on one mounted workspace; other projects and host history are not mounted; authorization is projected only while it is needed." width="100%" />
</p>

## What it isolates

- **Mounted workspace.** The selected directory is bind-mounted directly, so the harness can edit the actual project. Other projects and the host home are not mounted.
- **Reusable environment.** Select a named environment such as `drawing-review-v1` for Python, document tools and Chromium through `/workspace/runtime`. Writable sessions save dependency changes for later sessions; use `--environment-mode readonly` to keep tools fixed.
- **Offline runtime proof.** Run `isolated-harness environment verify <name>` before a session to prove its declared Python packages and browser runtime are available without network access or an installation step.
- **Memory and state.** Each project and named session has its own agent state. One chat or project does not silently inherit another chat's history, logs, Skills, plugins or configuration.
- **Capabilities.** Skills, MCP servers and plugins are selected deliberately. Their selected versions and sources can be recorded for an evaluation or an engineering run.
- **Authorization.** An adapter may project the minimum authorization material required for a run, then removes that projection when the run ends. Usable credentials are not written into the mounted workspace.

## Daily use

An environment is the one named toolset you manage. Imported runtimes and
prepared dependency snapshots are managed as part of that environment.

```sh
# Prepare the base and toolset once.
isolated-harness image build
isolated-harness environment prebuild drawing-review

# Reuse the prepared toolset in any project.
isolated-harness codex --workspace /path/to/project --environment drawing-review-v1

# List or refresh your toolsets.
isolated-harness environment list
isolated-harness environment update drawing-review-v1
```

Harness programs automatically check for stable updates on startup. Inside
the container, `codex update` and `harness-update` also work without rebuilding
Python or browsers. Use `--no-auto-update` to skip automatic checks or
`--harness-version <version>` for a fixed release.

An **environment** supplies a fallback Codex plus a prepared **runtime** (Python,
packages, and browsers). Runtime images and Docker build caches are shared locally;
containers, project data and chat state have separate lifetimes. Use `--environment` for both built and imported toolsets.
`environment update` refreshes a verified revision without interrupting running
sessions.
Environments default to writable. Dependencies installed in the prepared tool
directory are verified and saved when the session closes; later sessions inherit
the new revision. Set a persistent policy with
`environment mode <name> readonly|writable`, or override one session with
`--environment-mode`. One writer and concurrent readonly sessions are supported.
See the [relationship and sharing guide](docs/ENVIRONMENTS.md).

## Authorization and model access

Isolated Harness is an isolation layer; it does not replace your agent account, subscription, model provider or billing relationship.

- **Subscription login:** retain a harness's existing official login. The current Codex adapter uses the host's active Codex authorization through a temporary private mount, without importing the host's chat history or agent home.
- **Official APIs:** an adapter may use the provider's official API authorization and endpoint when that is how the harness is configured.
- **Other approved providers:** adapters may support an organization-approved gateway, self-hosted endpoint or another provider's authorization model, subject to the same explicit mount, state and capability rules.

Authorization is adapter-specific. The boundary stays the same: authorization enables the selected harness to reach its model service; it does not grant access to unmounted host files or another session's memory.

## Harnesses

| Harness | Status | Authorization model |
| --- | --- | --- |
| Codex CLI | Available | Existing host Codex login is projected privately for the run. |
| Claude Code | Available through the generic launcher | Official login in its own isolated project home; automatic npm program upgrades. |
| DeepSeek harness | Planned | Will support its configured official or approved-provider API flow inside the same isolation contract. |
| Additional npm harnesses | Register package + executable | Generic project launcher and the same automatic update protocol; provider login stays project-scoped. |

## Requirements

An isolated run requires:

1. A supported container runtime, currently Docker Desktop.
2. An explicit host directory to mount as the workspace. Direct write access to that directory is intentional.
3. A selected harness image and a valid authorization source for that harness: an existing subscription login, an official API configuration, or an approved provider configuration.
4. Explicitly selected Skills, configuration, MCP servers or plugins when the task needs them. They are not inherited from unrelated host sessions by default.
5. Network egress for a hosted model in the standard contained profile, or an offline-compatible harness for the offline profile.

The [requirements document](docs/REQUIREMENTS.md) describes the runtime, authorization, isolation and adapter requirements in detail.

## Documentation

- [Quick Start](docs/QUICKSTART.md) — prepare a workspace, launch an agent and resume it.
- [Deployment](docs/DEPLOYMENT.md) — run Isolated Harness on a workstation or a self-hosted engineering service.
- [Usage](docs/USAGE.md) — Skills, configuration, sessions and JSONL application integration.
- [Requirements](docs/REQUIREMENTS.md) — environment, authorization and adapter requirements.
- [Prepared environments](docs/ENVIRONMENTS.md) — reusable Python, document, browser/Chromium, and drawing-review images outside the workspace.
- [Environment imports and updates](docs/ENVIRONMENTS.md#import-existing-tools) — manage existing Linux tool bundles through the same environment commands.
- [Product requirements](docs/PRD.md) — product model, threat model and adapter contract.
- [Implementation status](docs/IMPLEMENTATION.md) — implemented behavior and remaining work.
- [Chat isolation demo](docs/CHAT_ISOLATION_DEMO.md) — evidence for continuity within one chat and isolation between chats.
