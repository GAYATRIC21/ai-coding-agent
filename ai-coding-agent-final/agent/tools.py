"""Tool implementations exposed to the coding agent.

Each function operates relative to a repo root and is deliberately simple —
no external dependencies beyond the standard library. Tools are split in
agent.py into READ_ONLY (exploration/planning/summarizing) and WRITE
(implementation only), so the model physically cannot mutate the repo
during the planning phase.
"""
import os
import re
import subprocess
from pathlib import Path

MAX_FILE_BYTES = 40_000       # cap how much of a single file we paste into context
MAX_SEARCH_RESULTS = 60

IGNORE_DIRS = {".git", "node_modules", "dist", "build", ".idea", ".vscode", "target", "__pycache__"}


def _safe_path(repo_root: str, rel_path: str) -> Path:
    """Resolve rel_path under repo_root and refuse to let the model escape it."""
    root = Path(repo_root).resolve()
    p = (root / rel_path).resolve()
    if root != p and root not in p.parents:
        raise ValueError(f"Path '{rel_path}' escapes the repository root.")
    return p


def list_directory(repo_root: str, path: str = ".") -> str:
    target = _safe_path(repo_root, path)
    if not target.exists():
        return f"ERROR: path does not exist: {path}"
    lines = []
    for entry in sorted(target.iterdir()):
        if entry.name in IGNORE_DIRS:
            continue
        marker = "/" if entry.is_dir() else ""
        lines.append(f"{entry.name}{marker}")
    return "\n".join(lines) or "(empty directory)"


def read_file(repo_root: str, path: str, start_line: int = 1, end_line: int | None = None) -> str:
    target = _safe_path(repo_root, path)
    if not target.exists() or not target.is_file():
        return f"ERROR: file does not exist: {path}"
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except Exception as e:
        return f"ERROR reading {path}: {e}"
    lines = text.splitlines()
    end_line = end_line or len(lines)
    snippet = "\n".join(f"{i + 1}\t{l}" for i, l in enumerate(lines[start_line - 1:end_line]))
    if len(snippet.encode("utf-8")) > MAX_FILE_BYTES:
        snippet = snippet[:MAX_FILE_BYTES] + "\n... [truncated — use start_line/end_line to page through] ..."
    return snippet


def search_files(repo_root: str, query: str, path: str = ".", regex: bool = False) -> str:
    root = _safe_path(repo_root, path)
    pattern = re.compile(query) if regex else None
    results = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS]
        for fname in filenames:
            fpath = Path(dirpath) / fname
            try:
                text = fpath.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for i, line in enumerate(text.splitlines(), start=1):
                hit = pattern.search(line) if regex else (query in line)
                if hit:
                    rel = fpath.relative_to(Path(repo_root).resolve())
                    results.append(f"{rel}:{i}: {line.strip()}")
                    if len(results) >= MAX_SEARCH_RESULTS:
                        results.append("... [truncated — refine your query] ...")
                        return "\n".join(results)
    return "\n".join(results) or "No matches found."


def write_file(repo_root: str, path: str, content: str) -> str:
    target = _safe_path(repo_root, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return f"OK: wrote {len(content)} bytes to {path}"


def edit_file(repo_root: str, path: str, old_str: str, new_str: str) -> str:
    target = _safe_path(repo_root, path)
    if not target.exists():
        return f"ERROR: file does not exist: {path}"
    text = target.read_text(encoding="utf-8")
    count = text.count(old_str)
    if count == 0:
        return f"ERROR: old_str not found in {path}. Re-read the file — nothing changed."
    if count > 1:
        return f"ERROR: old_str matches {count} places in {path}. Add more surrounding context to make it unique."
    text = text.replace(old_str, new_str, 1)
    target.write_text(text, encoding="utf-8")
    return f"OK: edited {path}"


def run_command(repo_root: str, command: str, timeout: int = 120) -> str:
    """Run a shell command inside the repo (git, npm install/test/build, node -c, etc.)."""
    try:
        proc = subprocess.run(
            command, shell=True, cwd=repo_root, capture_output=True, text=True, timeout=timeout
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return f"exit={proc.returncode}\n{out[-6000:]}"
    except subprocess.TimeoutExpired:
        return f"ERROR: command timed out after {timeout}s"
