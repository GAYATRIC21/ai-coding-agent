
"""CLI entrypoint: run the coding agent end-to-end on a target repository."""
import argparse
import os
import sys

from agent.agent import CodingAgent, READ_ONLY_TOOL_SCHEMAS, WRITE_TOOL_SCHEMAS

PLAN_SYSTEM = """You are a senior software engineer exploring an unfamiliar codebase.
You have READ-ONLY tools: list_directory, read_file, search_files, run_command.

IMPORTANT: This environment is Windows. Prefer list_directory and read_file over
run_command for browsing files — shell commands like `find`, `ls -R`, or Unix flags
may not work reliably here. Use run_command sparingly, mainly for `git ls-files` or
`git log`. Never call the same tool with the exact same arguments more than once —
if a command's output looks empty or wrong, try a different tool instead of repeating it.

You have a strict budget: after at most 15 tool calls total, you MUST stop exploring
and output your final plan in the format below, even if you feel exploration is incomplete.

Your ONLY job in this phase is to explore and produce a plan — do not write any code yet,
and you have no write tools available anyway.

Explore thoroughly but efficiently:
- Read top-level docs (README, package.json) to learn the stack and how it's structured.
- Identify the backend (routes/controllers/models) and frontend (components/pages/services)
  layers relevant to the request, and how they talk to each other (REST routes, DB schema).
- Look at how an existing, similar feature is implemented end-to-end (model -> route ->
  service -> UI) so your plan follows the codebase's existing conventions instead of
  inventing a new pattern.

When you are done exploring, respond with plain text (no further tool calls) containing a
concise execution plan in exactly this format:

## Understanding
(2-4 sentences on the current architecture relevant to this request)

## Chosen Approach
(what you will build and why — pick ONE concrete, scoped approach, not a menu of options)

## Files to touch
- path/to/file — one line on what changes and why

## Out of scope
(what you are intentionally not doing, to keep the change bounded)
"""

IMPLEMENT_SYSTEM = """You are a senior software engineer implementing an approved plan against
a real repository. Tools available: list_directory, read_file, search_files, run_command,
write_file, edit_file.

IMPORTANT: The approved plan below already lists the exact file paths to touch, verified
during exploration. Use those paths directly with read_file — do NOT re-explore the repo
structure from scratch or guess at different paths (e.g. "src/...") unless a path from the
plan genuinely returns a "does not exist" error. This environment is Windows; never repeat
an identical tool call.

Rules:
- Preserve all existing functionality — do not remove or break existing routes, models,
  components, or tests. This is an additive change.
- Prefer edit_file (exact, unique-match replacement) over write_file for files that already
  exist; only use write_file for brand-new files or a deliberate full rewrite.
- edit_file requires old_str to match exactly once. If unsure of a file's exact current
  contents, read_file it again immediately before editing.
- Follow the existing code style/conventions you saw during exploration rather than
  introducing a new pattern or library.
- After making changes, use run_command to sanity-check where reasonable, e.g.
  `node -c path/to/file.js` for syntax, or `git diff --stat` to see the shape of your change.
- Keep the change scoped to what the plan describes.
- You have a budget of at most 35 tool calls. Stop and summarize once implementation is done.

When you are fully done, respond with plain text (no further tool calls) giving a short,
high-level summary of what you changed. Do not just restate the plan.
"""

SUMMARY_SYSTEM = """You are writing a short changelog entry for a pull request.
READ-ONLY tools are available; use run_command with `git status` and `git diff` to see
exactly what was changed, then summarize the ACTUAL diff (not your memory of the plan).
Do not repeat the same tool call with identical arguments more than once.

Respond in exactly this format:

## What changed
(bullet list, user-facing framing)

## Why
(1-3 sentences tying it back to the product request)

## Notes / trade-offs
(assumptions made, anything a reviewer should double-check, follow-ups not done)
"""


def main():
    parser = argparse.ArgumentParser(description="AI coding agent for a target repo")
    parser.add_argument("repo", help="Path to the target repository (already cloned locally)")
    parser.add_argument("--request", required=True, help="Product request, in plain English")
    parser.add_argument("--auto-approve", action="store_true",
                         help="Skip the manual pause between the plan and implementation phases")
    parser.add_argument("--plan-file", default=None,
                         help="Path to an existing plan file to reuse instead of running Phase 1")
    args = parser.parse_args()

    repo = os.path.abspath(args.repo)
    if not os.path.isdir(os.path.join(repo, ".git")):
        print("Warning: target does not look like a git repo (no .git/). "
              "Diff-based summaries in phase 3 will be limited.\n")

    agent = CodingAgent(repo)

    if args.plan_file:
        print("=" * 70)
        print(f"PHASE 1/3 — SKIPPED (reusing plan from {args.plan_file})")
        print("=" * 70)
        with open(args.plan_file, "r", encoding="utf-8") as f:
            plan = f.read()
        print("\n" + plan + "\n")
    else:
        print("=" * 70)
        print("PHASE 1/3 — Explore & Plan")
        print("=" * 70)
        plan = agent.run_phase(
            system=PLAN_SYSTEM,
            user_message=f"Product request: {args.request}",
            tool_schemas=READ_ONLY_TOOL_SCHEMAS,
        )
        if not plan or plan.strip().startswith("ERROR"):

            print("ERROR: Phase 1 returned no plan (likely hit max turns or an API failure). Try rerunning.")
            sys.exit(1)
        print("\n" + plan + "\n")
        with open(os.path.join(repo, "AGENT_PLAN.md"), "w", encoding="utf-8") as f:
            f.write(plan)

    if not args.auto_approve:
        resp = input("Proceed with implementation? [y/N]: ").strip().lower()
        if resp != "y":
            print("Stopped after planning phase. Plan saved to AGENT_PLAN.md.")
            sys.exit(0)

    print("=" * 70)
    print("PHASE 2/3 — Implement")
    print("=" * 70)
    impl_notes = agent.run_phase(
        system=IMPLEMENT_SYSTEM,
        user_message=(
            f"Product request: {args.request}\n\n"
            f"Approved plan:\n{plan}\n\n"
            "Implement this plan now."
        ),
        tool_schemas=WRITE_TOOL_SCHEMAS,
    )
    if not impl_notes or impl_notes.strip().startswith("ERROR"):
        print("ERROR: Phase 2 returned no summary (likely hit max turns or an API failure). "
              "Check the repo with `git diff` to see what was changed so far.")
        sys.exit(1)
    print("\n" + impl_notes + "\n")

    print("=" * 70)
    print("PHASE 3/3 — Summarize")
    print("=" * 70)
    summary = agent.run_phase(
        system=SUMMARY_SYSTEM,
        user_message=f"Original product request: {args.request}\n\nSummarize the actual changes made.",
        tool_schemas=READ_ONLY_TOOL_SCHEMAS,
    )
    if not summary or summary.strip().startswith("ERROR"):
        print("ERROR: Phase 3 returned no summary. The implementation may have still succeeded — "
              "check `git diff` in the repo manually.")
        sys.exit(1)
    print("\n" + summary + "\n")
    with open(os.path.join(repo, "AGENT_SUMMARY.md"), "w", encoding="utf-8") as f:
        f.write(summary)

    print("Done. AGENT_PLAN.md and AGENT_SUMMARY.md were written into the repo.")


if __name__ == "__main__":
    main()