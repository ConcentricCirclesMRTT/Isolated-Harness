# Isolated Harness — Requirements

This document describes what an isolated harness run needs and what an adapter
must preserve. It distinguishes the available launchers from the complete
structured adapter contract; see [implementation status](IMPLEMENTATION.md)
for shipped behavior and remaining work.

## Runtime requirements

- A supported OCI-compatible container runtime. The current implementation uses
  Docker Desktop.
- A compatible execution image and a verified Harness program release. The
  image supplies a fallback; shared CLI releases update independently.
  Named environments supply prepared tools and default to writable sessions.
  Their managed dependency changes are saved for later sessions after exit;
  ordinary project files stay in the selected workspace.
- A selected host directory that can be mounted as the workspace. A writable
  mount is intentionally edited in place; it is not copied to a temporary clone.
  The host filesystem root, home directory, and temporary-directory root are
  rejected; a named project directory beneath the temporary directory remains
  valid when explicitly selected.
- For hosted models, bridge-network access to the provider endpoint and any
  required proxy trust configuration. The `offline` profile disables network
  access and therefore needs an offline-compatible harness or task.

## Authorization requirements

Isolated Harness does not create a second account, transfer billing, or replace
provider authorization. The adapter must use one explicit authorization source:

1. **Existing subscription login.** The Codex adapter currently reads the host's
   active Codex authorization, creates a narrow temporary projection for the
   container, and removes that projection after the run. It never mounts the
   host's complete Codex home.
2. **Official provider API.** An adapter can be configured with the official API
   flow and endpoint supported by its harness.
3. **Approved alternative provider.** An organization may choose a managed
   gateway, self-hosted endpoint, or another provider only when its adapter
   declares the endpoint and authorization behavior explicitly.

The authorization source must be sufficient for the selected harness to reach
its model service. A projected host login must not expose the host agent home,
import unrelated chat state, or persist the host-login secret in the project.
Harness-owned logins, such as the generic Claude launcher's official login,
can persist in their selected project home; they are not host-login projections.

## Isolation requirements

Every run must enforce the following rules:

- Only declared workspace/reference directories and narrow runner-managed
  tool, program, control and authorization paths are mounted. The Docker
  socket, whole runner state root, host home and unrelated projects are absent.
- Agent state belongs to the selected workspace and optional named session.
  State from another project or chat is not reused implicitly.
- A named Codex home separates automatically loaded chat state. It does not
  hide files elsewhere in the same mounted workspace. Named environments
  deliberately share saved tool files across projects selecting that name.
- Skills, plugins, MCP servers and configuration are selected explicitly or by
  a declared profile, then materialized into the isolated state.
- Receipts and logs record resolved mounts, selected capabilities, lifecycle and
  authorization outcome, while redacting credential values.
- The container runs without privileged mode, host networking or the host PID
  namespace. It uses a non-root process and a restricted container filesystem.

## Adapter requirements

A new harness adapter must:

1. Declare the harness image, command, supported authorization modes and
   network requirements.
2. Use the common mount planner and reject undeclared host paths.
3. Use the selected isolated home: fresh for a new one-shot/chat identity,
   retained for explicit continuity. Avoid importing host-global history or
   configuration.
4. Register only the resolved Skills, MCP servers, plugins and configuration.
5. Stream normalized lifecycle events and write a redacted run receipt.
6. Document how its subscription login, official API flow, and any approved
   alternative provider are projected into the isolated environment.

## Current support

| Harness | Available behavior | Remaining structured adapter work |
| --- | --- | --- |
| Codex CLI | Interactive launcher and JSONL batch runner | Named environments are currently a launcher feature, not a batch RunSpec feature |
| Claude Code | Generic project launcher and program upgrades | RunSpec, normalized events and durable receipts |
| Other registered npm CLIs | Generic project launcher and program upgrades | Harness-specific structured adapters |
| DeepSeek-specific adapter | Planned | Adapter implementation |

Skills and MCP configuration are supported through the current Codex paths.
Runner-managed plugin installation/activation remains planned; copying plugin
source files into a batch home does not activate the plugin.
