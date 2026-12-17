---
name: new-issue
description: Interactively refine a rough issue, insert into todo-issues
---

# New Issue (Grill & Create — `/new-issue`)

Turn a rough feature, bug, or task description into one well-scoped issue (or a linked multi-issue DAG) in Todo Issues via structured `grill-me` rounds. Do **not** read `todo-issues/SKILL.md` separately—use `ti_context.py` and `ti_ingest.py` below.

## 1. Capture Description & 1-Turn Preflight

- If no description accompanied `/new-issue`, ask the user what they want to build, fix, or change first.
- Run **one** preflight lookup for open issues + codebase symbols (exits `2` if `issue_creation_enabled` is `false`—stop immediately if blocked):
  ```bash
  python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_context.py grill \
    --project "$(pwd)" --query "<key domain terms>"
  ```
- **Proper subagent delegation**: Never use the `research` subagent for CLI (`graphify`/`sigmap`) or localhost Todo Issues lookups (`research` has no shell or localhost access). Only if 5+ hops of codebase tracing are needed, call `invoke_subagent(TypeName="self", Model="flash_lite")` with a `<350`-token return budget (`file:L###` facts + open `ISS-xxx` blockers).

## 2. Grill Until the User Says Stop

Treat the item as a **design tree** and ask every settled-prerequisite frontier question per round:

```markdown
❓ **Q1** - **<title>**: <question with concrete options>

➡️ <recommended answer — worded so "yes" accepts it>
```

- Remind the user on Round 1 they can say **"stop"** / **"create it"** / **"done"** anytime.
- Never ask the user for facts discoverable in `CONTEXT.md`, `docs/`, code, or open issues.
- Keep iterating rounds until the user explicitly says to stop (or confirms when the frontier is empty). Do **not** create issues mid-interview.

## 3. Single Issue vs. Multi-Issue DAG Judgement

- **Single issue**: One cohesive, reviewable PR.
- **Split into 2+ linked issues**: Distinct, independently testable/mergeable slices (e.g. schema/storage → API/sidecar → UI).
  - Assign a shared concise `feature` slug across all slices.
  - Add `"depends_on"` edges (`"c1"` intra-batch `client_ref` or existing `"ISS-xxx"`) **only** for real hard prerequisites (never chain independent slices). Root issues get `"status": "ready"`; dependent slices automatically normalize to `"backlog"` and auto-promote when unblocked.

## 4. Create in 1 Turn via `ti_ingest.py`

Write `/tmp/new_issue_payload.json` and submit all slices topologically in **one** command (do **not** auto-start `/new` unless asked):

```bash
cat <<'EOF' > /tmp/new_issue_payload.json
{
  "mode": "create",
  "source_type": "manual",
  "feature": "optional-shared-feature-slug",
  "items": [
    {
      "client_ref": "c1",
      "title": "Concise imperative summary (<= 240 chars)",
      "description": "Context, settled decisions, constraints, and non-goals for /new",
      "acceptance_criteria": ["Concrete verifiable check 1", "Targeted test command passes"],
      "priority": "medium",
      "status": "ready",
      "labels": ["feature", "size:S"],
      "target_files": ["src/example.py"],
      "depends_on": []
    }
  ]
}
EOF
python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_ingest.py \
  --project "$(pwd)" --file /tmp/new_issue_payload.json
rm -f /tmp/new_issue_payload.json
```

Report the created `ISS-xxx` ID(s), split rationale (if split), dependency order, and dashboard link (`http://127.0.0.1:54124/plugins/todo-issues/`). Never invoke `archify` unless explicitly requested.
