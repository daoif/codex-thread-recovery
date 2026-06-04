#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Check that a release tree does not contain local Codex data or private paths."""

from __future__ import annotations

import re
import sys
import os
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

SKIP_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".vscode",
    ".idea",
}

FORBIDDEN_FILE_PATTERNS = [
    re.compile(r".*\.pyc$", re.IGNORECASE),
    re.compile(r".*\.pyo$", re.IGNORECASE),
    re.compile(r"state_.*\.sqlite(?:-.+)?$", re.IGNORECASE),
    re.compile(r"session_index\.jsonl$", re.IGNORECASE),
    re.compile(r"rollout-.*\.jsonl$", re.IGNORECASE),
    re.compile(r"thread-handoff.*\.md$", re.IGNORECASE),
    re.compile(r".*\.log$", re.IGNORECASE),
    re.compile(r".*\.tmp$", re.IGNORECASE),
]

FORBIDDEN_PATH_PARTS = {
    ".codex",
    "sessions",
    "archived_sessions",
}

FORBIDDEN_TEXT_PATTERNS = [
    re.compile(r"[A-Za-z]:[\\/]+Users[\\/]+[^\\/\s`\"'<>]+[\\/]+", re.IGNORECASE),
    re.compile("/" + "Users" + r"/[^/\s`\"'<>]+/"),
    re.compile("/" + "home" + r"/[^/\s`\"'<>]+/"),
]

LOCAL_TEXT_VALUES = {
    value
    for value in {
        os.environ.get("USERNAME"),
        os.environ.get("USER"),
        Path.home().name,
        str(Path.home()),
        Path.home().as_posix(),
    }
    if value and len(value) >= 4
}

TEXT_EXTENSIONS = {
    ".md",
    ".py",
    ".yaml",
    ".yml",
    ".txt",
    ".json",
    ".toml",
    ".ini",
    ".cfg",
    ".gitignore",
    ".gitattributes",
}


def is_text_file(path: Path) -> bool:
    return path.suffix.lower() in TEXT_EXTENSIONS or path.name in {".gitignore", ".gitattributes"}


def iter_files(root: Path):
    for path in root.rglob("*"):
        rel_parts = set(path.relative_to(root).parts)
        if rel_parts & SKIP_DIRS:
            continue
        if path.is_file():
            yield path


def main() -> int:
    findings: list[str] = []

    for path in iter_files(ROOT):
        rel = path.relative_to(ROOT).as_posix()
        parts = set(path.relative_to(ROOT).parts)

        if parts & FORBIDDEN_PATH_PARTS:
            findings.append(f"forbidden path: {rel}")
            continue

        for pattern in FORBIDDEN_FILE_PATTERNS:
            if pattern.fullmatch(path.name):
                findings.append(f"forbidden file: {rel}")
                break

        if not is_text_file(path):
            continue

        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            findings.append(f"cannot read: {rel}: {exc}")
            continue

        for line_no, line in enumerate(lines, start=1):
            for pattern in FORBIDDEN_TEXT_PATTERNS:
                if pattern.search(line):
                    findings.append(f"private path text: {rel}:{line_no}: {line.strip()}")
            for value in LOCAL_TEXT_VALUES:
                if value in line:
                    findings.append(f"local identity text: {rel}:{line_no}")

    if findings:
        print("Release clean check failed:")
        for finding in findings:
            print(f"- {finding}")
        return 1

    print("Release clean check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
