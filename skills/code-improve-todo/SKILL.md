---
name: code-improve-todo
description: Post-PR codebase architecture deepening
---

# Improve Codebase Architecture (`/code-improve-todo`)

Surface architectural friction on recently modified hotspots and ingest **deepening refactors** (turning shallow modules into deep ones) into Todo Issues.

Use the architecture vocabulary strictly in every candidate (**module**, **interface**, **depth**, **seam**, **adapter**, **leverage**, **locality**) and apply the **deletion test** (keep only refactors that concentrate complexity rather than moving it). Respect `CONTEXT.md` and `docs/adr/`.

## 1. 1-Turn Scope & Dedupe Digest (Never Run Unfiltered `curl /issues`)

Run **one** command to enforce `sidecar/config.json` master switches (if it exits `2`, stop immediately without retrying) and load the merge diff, 25-commit hotspots, and `<6 KB` projected issue digest:

```bash
python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_context.py post-pr \
  --project "<PROJECT_PATH>" \
  --gate code-improve \
  [--sha "<MERGE_SHA>"] [--pr <PR_NUMBER>]
```

## 2. Targeted Seam Inspection (2–4 Turns Max)

- Read `CONTEXT.md` and only ADRs directly touching the changed/hotspot domains.
- If `graphify-out/graph.json` exists, batch symbol/caller checks into 1 shell turn (`graphify explain "<Symbol>"`, never loading the `graphify` `SKILL.md`), followed by line-bounded `read_file`.
- If 5+ hops of cross-module tracing are needed, delegate to `invoke_subagent(TypeName="self", Model="flash_lite")` with a `<300`-token summary cap.
- Check where understanding one concept bounces across shallow wrappers, where interfaces are as complex as implementations, or where poor **locality** hides bugs in call-site orchestration.

## 3. 1-Turn Validated Ingest via `ti_ingest.py`

Write `/tmp/code_improve_batch.json` and submit in **one** command (`ti_ingest.py` validates acyclic `client_ref` edges and automatically enforces `status: "backlog"` whenever `depends_on` is non-empty):

- `source_type`: `"code-improve"`
- `source_ref`: `"PR #<n> (<sha-short>)"` or `"commit <sha-short>"`
- `dedupe_key`: `"code-improve:<sorted-comma-joined-target-files>:<short-kebab-topic>"`
- `priority` / `status`: `Strong` → `"high"` / `"ready"` (unless `depends_on` is non-empty → `"backlog"`); `Worth exploring` → `"medium"` / `"backlog"`; `Speculative` → `"low"` / `"backlog"`.
- `labels`: `["code-improve", "architecture", "<category>", "<strength-lowercase>"]`
- `description`: Concise **Problem**, **Solution**, **Locality & Leverage Wins**, and **ADR Callout**.

```bash
python3 ${TODO_ISSUES_PLUGIN_DIR:-$HOME/.gemini/config/plugins/todo-issues}/scripts/ti_ingest.py \
  --project "<PROJECT_PATH>" --file /tmp/code_improve_batch.json
rm -f /tmp/code_improve_batch.json
```

Report candidates evaluated, `ISS-xxx` IDs created, and duplicates suppressed. Never invoke `archify` unless explicitly asked.
