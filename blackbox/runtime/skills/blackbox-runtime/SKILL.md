---
name: blackbox-runtime
description: Find the isolated runtime, inspect local HTML, and work with files inside one test.
---

Read inputs from `/input` and write deliverables to `/output`. Additional sources are listed in `/input/_extra_inputs/INDEX.json` when present. Use the selected Skill for task-specific decisions. Keep temporary work in `/tmp`.

Use the container's `codex_app.load_workspace_dependencies` for paths. Run Python with `/opt/pdf/bin/python` and FreeCAD scripts with `/opt/blackbox/freecad_python.py`. Node's CommonJS packages are under `/opt/blackbox/node_modules`. Prefer `require()` with the configured NODE_PATH. Keep output free of symlinks so it can be selected as a later input.

Use `browser_inspect_local_page` for HTML within the input or output tree, or Python Playwright with the system Chromium. For a known public documentation URL use `read_public_document`. It accepts HTTPS references on approved domains only. Report any verification you could not perform. Never include the login file or internal state in a deliverable.
