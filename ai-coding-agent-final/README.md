# AI Coding Agent

A small, general-purpose coding agent that takes a **repo path** + a **plain-English
product request** and:

1. explores the repo,
2. writes a short execution plan,
3. implements it,
4. summarizes the diff.

It is intentionally *not* hardcoded to "notes apps" or "tags" — all task-specific
reasoning lives in the LLM's exploration, not in the agent's Python code. That's what
lets it take on a brand-new request against the same repo (or a different repo entirely)
without any code changes.

## Setup

```bash
git clone https://github.com/callicoder/node-easy-notes-app.git target-repo
cd ai-coding-agent
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...

python main.py ../target-repo \
  --request "Improve the application so users can better organise and search their notes."
```

Add `--auto-approve` to skip the manual pause between the plan and implementation phases
(useful for a hands-off demo; leave it off if you want to review the plan first).

Output: the agent prints its progress live (including every tool call it makes) and
writes `AGENT_PLAN.md` and `AGENT_SUMMARY.md` into the target repo. The actual code
changes are ordinary file writes/edits inside the repo — `git diff` shows exactly what
happened.

## Architecture

```
main.py            CLI + three system prompts (one per phase) + orchestration
agent/agent.py      CodingAgent: a generic tool-use loop over the Anthropic Messages API
agent/tools.py      The actual tool implementations (list/read/search/write/edit/run)
```

There is one reusable loop (`CodingAgent.run_phase`): give it a system prompt, a user
message, and a set of tool schemas, and it repeatedly calls the model, executes whatever
tools the model asks for, feeds the results back, and returns the model's final plain-text
answer once it stops calling tools. All three phases below are just three calls to this
same loop with different prompts and different tool sets — there's no separate "planner"
vs "coder" module.

### Tools

| Tool | Phase | Purpose |
|---|---|---|
| `list_directory` | all | `ls`-style listing, skips `node_modules`/`.git`/etc. |
| `read_file` | all | Read a file, optionally a line range, with line numbers |
| `search_files` | all | grep-like literal/regex search across the repo |
| `run_command` | all | Shell out for things tools don't cover (`git diff`, `cat package.json`, `node -c file.js`) |
| `write_file` | implement only | Create a file / full overwrite |
| `edit_file` | implement only | Exact-match, unique-substring replacement (like `str_replace`) — the preferred way to touch existing files, since it forces the model to prove it has correctly read the surrounding code rather than guessing at a full rewrite |

Read-only tools are the only ones available during planning — this isn't just a prompt
instruction, the model is physically not given `write_file`/`edit_file` in that phase, so
it cannot jump ahead and start editing before a plan exists.

## Agent workflow (three phases)

**Phase 1 — Explore & Plan.** Read-only tools only. The model is told to read the
README/package.json, map out the backend (routes/models) and frontend (components/services)
layers, and specifically **find one existing, similar feature already in the codebase**
(e.g. an existing CRUD route + its UI) so the plan follows the codebase's own conventions
rather than inventing a new pattern. It ends by writing a plan in a fixed markdown format
(Understanding / Chosen Approach / Files to touch / Out of scope), which is saved as
`AGENT_PLAN.md` and (optionally) shown to a human for approval before any code is touched.

**Phase 2 — Implement.** The plan from phase 1 is fed back in as context, along with
read+write tools. The model is instructed to prefer `edit_file` over `write_file` for
existing files (safer, smaller diffs, preserves everything it doesn't touch), to re-read
a file before editing it if unsure of its exact contents, and to run sanity checks
(`node -c`, `git diff --stat`) as it goes.

**Phase 3 — Summarize.** Read-only again. The model runs `git status`/`git diff` itself
and summarizes the *actual* diff — not its memory of the plan — into `AGENT_SUMMARY.md`,
in a What changed / Why / Notes-and-trade-offs format.

Separating these into distinct phases (rather than one open-ended loop) does two things:
it gives a natural human checkpoint before any files are touched, and it keeps each LLM
call focused on one job, which in practice makes the tool-use trajectories much shorter
and more reliable than asking for "explore, plan, and implement" all at once.

## How the repository is explored

There's no hardcoded knowledge of this repo's structure anywhere in the agent. Exploration
is entirely tool-driven and steered by the phase-1 system prompt: start broad
(`list_directory` at root, read `README.md`/`package.json`), then narrow into whichever
directories look backend- vs frontend-related, then `search_files` for terms related to
the request (e.g. "note", "search", "tag") to find every file that touches the relevant
domain concept, and finally `read_file` the specific files that will need to change.
Because `run_command` is available, the model can also lean on `git ls-files`,
`find . -name "*.js"`, etc. when a plain directory listing isn't enough context (e.g. deeply
nested `src/` trees).

## For this specific request

Given "help users organise and search their notes" against `node-easy-notes-app`
(an Express + MongoDB API with a separate React frontend consuming REST endpoints), the
agent is expected to land on something like: add a `tags: [String]` field to the Note
model, extend the create/update routes to accept tags, add a `GET /api/notes/search?q=`
endpoint that matches against title/content/tags, and surface a tag input + search box in
the React UI. It decides and implements this itself at run time — the plan above is a
prediction of a reasonable outcome, not something the code forces.

## Assumptions & trade-offs

- **Repo must be cloned locally already.** The agent doesn't fetch/clone git repos itself;
  this keeps its permissions minimal and matches how a human would hand it a working
  directory. `node-easy-notes-app`'s frontend actually lives in a separate repo
  (`node-easy-notes-app-react-frontend` in the original tutorial series) — if both need
  updating, clone both under one parent directory and point `--request` at that parent so
  the agent can see and modify both sides of the API contract.
- **No sandboxed execution / test harness.** The agent can run `npm install`/`npm test` via
  `run_command`, but this repo doesn't ship a real test suite, so verification leans on
  `git diff` review and simple syntax checks rather than a green test run. In a repo with
  tests, phase 2's prompt already tells the model to run them and react to failures.
  Anthropic's API tool-use loop retries/self-corrects at the LLM level, but there's no
  Python-level "if tests fail, roll back" logic — that would be a natural next addition.
  Because implementation happens directly on the filesystem, running this against a git
  repo (so `git diff`/`git checkout` are available as an undo path) is strongly recommended.
- **Single edit_file match required.** `edit_file` intentionally refuses ambiguous matches
  rather than guessing which occurrence to replace; this trades a bit of agent autonomy
  (it sometimes needs an extra turn to add context) for making edits deterministic and
  reviewable in a diff.
- **No context-window management beyond truncation.** Large files/tool outputs are capped
  (`MAX_FILE_BYTES`, tool-result truncation to 8000 chars) rather than chunked/summarized.
  Fine for a repo this size; wouldn't scale to a large monorepo as-is.
- **Model choice.** Uses `claude-sonnet-4-6` via the standard Messages API tool-use loop;
  swapping models/providers only touches `agent/agent.py`.
