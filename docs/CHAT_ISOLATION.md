# Chat-scoped isolation

For structured batch runs, `chat.id` selects the runner-owned conversation
home. Interactive Codex uses the selected project/`--session` home instead.

- Repeated `run` calls with the **same** `chat.id` resume that chat's private
  Codex thread and retain its conversation context.
- A different `chat.id` receives a different runner-owned `CODEX_HOME` and a
  different Codex thread. Another runner-owned chat home is not mounted or
  loaded automatically.
- The host's full `CODEX_HOME` and unrelated runner-owned chat homes are not
  mounted. Files already present in declared workspace/reference mounts remain
  visible, including any chat-state files placed there.

Example:

```json
{
  "chat": { "id": "tower-review-42" },
  "task": "Continue the current review."
}
```

Omit `chat` for a one-shot ephemeral task. A product UI should assign a stable,
project-scoped chat ID for each user-visible conversation.
The runner keys homes by `chat.id` within its state root; changing the workspace
does not create a new namespace for an existing ID.

This separates conversation loading and runner-owned homes. It does not make
two chats with the same writable project mount unable to read each other's
project files. Shared named environments also reuse tool files independently
of conversation state; see [session scope](USAGE.md#session-and-workspace-scope).

## Live acceptance

On 2026-09-18, a real three-turn test used two IDs:

1. `chat-a` stored `cedar-lantern-482`.
2. A second `chat-a` turn resumed the exact same Codex thread and returned
   `cedar-lantern-482`.
3. `chat-b` started a distinct thread and returned `no prior chat context.`

The two thread IDs were distinct: chat-a
`01a0b2f2-f092-7662-8f13-53f320a7ddf6`; chat-b
`01a0b2f4-c215-7050-9f3d-5b5595b1c6dc`.
