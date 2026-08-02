"""Generic ReAct-style coding agent built on the Groq API (OpenAI-compatible tool calling)."""
import json
import os
import time
from groq import Groq

from . import tools as T

MODEL = "openai/gpt-oss-20b"
MAX_TOKENS = 8192
MAX_TURNS = 40

READ_ONLY_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "list_directory",
            "description": "List files and subdirectories at a path relative to the repo root.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative path, '.' for repo root"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a text file (optionally a line range) relative to the repo root. Lines are 1-indexed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "description": "default 1"},
                    "end_line": {"type": "integer", "description": "default: end of file"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_files",
            "description": "Search for a literal string or regex across the repo, like grep -rn.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "path": {"type": "string", "description": "subdirectory to restrict the search to, default '.'"},
                    "regex": {"type": "boolean", "description": "treat query as a regex, default false"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Run a READ-ONLY shell command in the repo (git log/status/diff, cat, find, ls, npm ls). Do not use this to modify files.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
]

WRITE_TOOL_SCHEMAS = READ_ONLY_TOOL_SCHEMAS + [
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create a new file, or fully overwrite an existing one, with the given content.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Replace an exact, unique substring (old_str) in an existing file with new_str. "
                "Use this for surgical edits instead of write_file whenever the file already exists. "
                "old_str must match exactly once — include enough surrounding lines to make it unique."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_str": {"type": "string"},
                    "new_str": {"type": "string"},
                },
                "required": ["path", "old_str", "new_str"],
            },
        },
    },
]

_DISPATCH = {
    "list_directory": T.list_directory,
    "read_file": T.read_file,
    "search_files": T.search_files,
    "run_command": T.run_command,
    "write_file": T.write_file,
    "edit_file": T.edit_file,
}


class CodingAgent:
    def __init__(self, repo_root: str, api_key: str | None = None):
        self.repo_root = os.path.abspath(repo_root)
        self.client = Groq(api_key=api_key or os.environ.get("GROQ_API_KEY"))

    def _dispatch(self, name: str, args: dict) -> str:
        try:
            return _DISPATCH[name](self.repo_root, **args)
        except Exception as e:
            return f"ERROR: {e}"

    def run_phase(self, system: str, user_message: str, tool_schemas: list, max_turns: int = MAX_TURNS) -> str:
        """Runs a tool-use loop until the model replies with plain text (no more tool calls)."""
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user_message},
        ]
        for _ in range(max_turns):
            # Keep the payload bounded: system + first user message + only the
            # most recent exchanges, so token usage doesn't grow unboundedly.
            trimmed = messages[:2] + messages[-12:] if len(messages) > 14 else messages

            resp = None
            for attempt in range(5):
                try:
                    resp = self.client.chat.completions.create(
                        model=MODEL,
                        max_tokens=MAX_TOKENS,
                        messages=trimmed,
                        tools=tool_schemas,
                        reasoning_effort="low",
                    )
                    break
                except Exception as e:
                    wait = 10 * (attempt + 1)
                    print(f"  [API error, retrying in {wait}s: {e}]")
                    time.sleep(wait)
            if resp is None:
                raise RuntimeError("Groq API failed after 5 retries.")

            msg = resp.choices[0].message
            tool_calls = msg.tool_calls or []

            if not tool_calls:
                if msg.content and msg.content.strip():
                    return msg.content
                print("  [empty response with no tool calls, retrying this turn...]")
                continue

            messages.append({
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                    }
                    for tc in tool_calls
                ],
            })

            seen_this_turn = set()
            for tc in tool_calls:
                name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                key = (name, json.dumps(args, sort_keys=True))
                if key in seen_this_turn:
                    result = "SKIPPED: duplicate call in the same turn, reuse the earlier result instead."
                else:
                    seen_this_turn.add(key)
                    print(f"  [tool] {name}({args})")
                    result = self._dispatch(name, args)
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": result[:1500],
                })
        return "ERROR: max turns reached without a final text answer."