#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Token-aware Codex thread/session recovery helper.

Reads local Codex Desktop metadata and rollout JSONL files, then prints a
compact handoff summary suitable for continuing a stuck conversation without
loading the full old transcript into the current model context.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable


__version__ = "0.1.0"

THREAD_ID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
THREAD_ID_ANYWHERE_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)


def current_platform_name() -> str:
    system = platform.system().lower()
    if system == "windows":
        return "windows"
    if system == "darwin":
        return "macos"
    if system == "linux":
        return "linux"
    return system or "unknown"


def default_codex_home() -> Path:
    env = os.environ.get("CODEX_HOME")
    if env:
        return Path(env).expanduser()

    # Keep the defaults explicit for documentation and portability:
    # - Windows: %USERPROFILE%\.codex
    # - macOS:   ~/.codex
    # - Linux:   ~/.codex
    # Path.home() resolves to the current user's default home on all three.
    if current_platform_name() == "windows":
        userprofile = os.environ.get("USERPROFILE")
        if userprofile:
            return Path(userprofile) / ".codex"
    return Path.home() / ".codex"


def strip_extended_prefix(value: str | None) -> str:
    if not value:
        return ""
    if value.startswith("\\\\?\\"):
        return value[4:]
    return value


def safe_text(value: Any, limit: int = 800) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            value = json.dumps(value, ensure_ascii=False)
        except Exception:
            value = str(value)
    value = value.replace("\r\n", "\n").replace("\r", "\n")
    value = re.sub(r"\n{4,}", "\n\n\n", value)
    if len(value) > limit:
        return value[:limit] + f"…[truncated {len(value) - limit} chars]"
    return value


def one_line(value: Any, limit: int = 160) -> str:
    return safe_text(value, limit=limit).replace("\n", " ⏎ ")


def epoch_to_iso(value: Any) -> str:
    if value is None:
        return ""
    try:
        number = float(value)
    except Exception:
        return str(value)
    if number > 10_000_000_000:
        number = number / 1000
    return datetime.fromtimestamp(number, tz=timezone.utc).astimezone().isoformat(timespec="seconds")


def parse_iso_ts(value: str | None) -> str:
    if not value:
        return ""
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).astimezone().isoformat(timespec="seconds")
    except Exception:
        return str(value)


def estimate_tokens(text: str) -> int:
    """Rough conservative token estimate for mixed Chinese/English text."""
    if not text:
        return 0
    non_space = len(re.sub(r"\s+", "", text))
    # ASCII-heavy text is often ~4 chars/token; CJK-heavy text is closer to 1-2 chars/token.
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    ascii_chars = sum(1 for ch in text if ord(ch) < 128 and not ch.isspace())
    estimate = cjk * 0.9 + ascii_chars / 4.0 + max(non_space - cjk - ascii_chars, 0) / 2.0
    return int(math.ceil(max(estimate, non_space / 4.0)))


def warning_level(tokens: int) -> str:
    if tokens >= 220_000:
        return "critical"
    if tokens >= 120_000:
        return "high"
    if tokens >= 60_000:
        return "medium"
    return "low"


def sqlite_connect_ro(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    uri_path = path.resolve().as_posix()
    try:
        con = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        return con
    except sqlite3.Error:
        return None


def table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row["name"] for row in con.execute(f"pragma table_info({table})")}
    except Exception:
        return set()


def load_thread_from_db(codex_home: Path, thread_id: str) -> dict[str, Any] | None:
    con = sqlite_connect_ro(codex_home / "state_5.sqlite")
    if con is None:
        return None
    try:
        row = con.execute("select * from threads where id = ?", (thread_id,)).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def iter_threads_from_db(codex_home: Path) -> Iterable[dict[str, Any]]:
    con = sqlite_connect_ro(codex_home / "state_5.sqlite")
    if con is None:
        return []
    try:
        cols = table_columns(con, "threads")
        wanted = [
            "id",
            "title",
            "preview",
            "first_user_message",
            "cwd",
            "created_at",
            "updated_at",
            "tokens_used",
            "rollout_path",
            "archived",
            "git_branch",
            "git_sha",
            "model",
            "reasoning_effort",
        ]
        select_cols = [c for c in wanted if c in cols]
        rows = con.execute(
            f"select {', '.join(select_cols)} from threads order by updated_at desc"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()


def load_session_index(codex_home: Path) -> list[dict[str, Any]]:
    path = codex_home / "session_index.jsonl"
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def find_rollout_by_scan(codex_home: Path, thread_id: str) -> Path | None:
    candidates: list[Path] = []
    for base in [codex_home / "sessions", codex_home / "archived_sessions"]:
        if not base.exists():
            continue
        pattern = f"*{thread_id}*.jsonl"
        candidates.extend(base.rglob(pattern))
    if candidates:
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0]
    return None


def normalize_rollout_path(codex_home: Path, value: str | None, thread_id: str | None = None) -> Path | None:
    if value:
        path = Path(strip_extended_prefix(value))
        if path.exists():
            return path
    if thread_id:
        return find_rollout_by_scan(codex_home, thread_id)
    return None


@dataclass
class TurnSummary:
    id: str
    started_at: str = ""
    completed_at: str = ""
    status: str = "unknown"
    user_messages: list[str] = field(default_factory=list)
    assistant_messages: list[str] = field(default_factory=list)
    agent_messages: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)
    tool_outputs: list[str] = field(default_factory=list)
    file_changes: list[str] = field(default_factory=list)
    token_counts: list[str] = field(default_factory=list)


@dataclass
class MessageRecord:
    index: int
    turn_id: str
    role: str
    text: str
    phase: str = ""
    source: str = ""


@dataclass
class ParsedRollout:
    meta: dict[str, Any] = field(default_factory=dict)
    turns: list[TurnSummary] = field(default_factory=list)
    messages: list[MessageRecord] = field(default_factory=list)
    line_count: int = 0
    visible_chars: int = 0
    estimated_visible_tokens: int = 0
    last_token_usage: dict[str, Any] = field(default_factory=dict)
    max_total_tokens_seen: int = 0
    raw_bytes: int = 0


def message_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text") or item.get("input_text") or item.get("output_text")
                if text:
                    parts.append(str(text))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    if isinstance(content, dict):
        return str(content.get("text") or content.get("input_text") or content.get("output_text") or "")
    return ""


def get_turn(turns: dict[str, TurnSummary], turn_id: str | None) -> TurnSummary:
    tid = turn_id or "unknown"
    if tid not in turns:
        turns[tid] = TurnSummary(id=tid)
    return turns[tid]


def normalized_message_key(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def dedupe_messages(messages: list[MessageRecord]) -> list[MessageRecord]:
    seen: set[tuple[str, str, str, str]] = set()
    result: list[MessageRecord] = []
    for message in messages:
        key = (
            message.turn_id,
            message.role,
            message.phase,
            normalized_message_key(message.text),
        )
        if key in seen:
            continue
        seen.add(key)
        message.index = len(result)
        result.append(message)
    return result


def low_signal_user_message(text: str) -> bool:
    text = THREAD_ID_ANYWHERE_RE.sub("", text or "")
    folded = text.lower()
    folded = re.sub(
        r"[`~!@#$%^&*()_\-+=\[\]{}\\|;:'\",.<>/?，。！？、；：‘’“”（）【】《》\s]+",
        "",
        folded,
    )
    low_signal_values = {
        "",
        "继续",
        "继续吧",
        "继续执行",
        "接着",
        "接着来",
        "往下",
        "往下做",
        "读取记忆",
        "读取记忆继续",
        "读记忆",
        "读记忆继续",
        "恢复记忆",
        "恢复记忆继续",
        "resume",
        "continue",
        "goon",
    }
    return folded in low_signal_values


def select_recovery_messages(
    messages: list[MessageRecord],
    meaningful_user_messages: int = 2,
    max_messages: int = 80,
) -> tuple[list[MessageRecord], dict[str, Any]]:
    if not messages:
        return [], {"reason": "no_messages"}

    selected_user_indices: list[int] = []
    skipped_low_signal_after_last_meaningful = 0
    seen_meaningful_tail = False
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.role != "user":
            continue
        if low_signal_user_message(message.text):
            if not seen_meaningful_tail:
                skipped_low_signal_after_last_meaningful += 1
            continue
        seen_meaningful_tail = True
        selected_user_indices.append(index)
        if len(selected_user_indices) >= max(1, meaningful_user_messages):
            break

    selected_user_indices.reverse()
    if selected_user_indices:
        first_user_index = selected_user_indices[0]
        reason = "last_meaningful_user_messages"
    else:
        user_indices = [i for i, message in enumerate(messages) if message.role == "user"]
        selected_user_indices = user_indices[-max(1, meaningful_user_messages) :]
        first_user_index = selected_user_indices[0] if selected_user_indices else max(0, len(messages) - 1)
        reason = "fallback_last_user_messages"

    start_index = first_user_index
    for index in range(first_user_index - 1, -1, -1):
        if messages[index].role == "assistant":
            start_index = index
            break

    window = messages[start_index:]
    omitted_middle = 0
    display_window = window
    if max_messages > 0 and len(window) > max_messages:
        # Keep the anchor assistant/user context and the newest tail without loading a huge transcript.
        head_keep = min(4, max_messages)
        tail_keep = max(0, max_messages - head_keep)
        display_window = window[:head_keep] + window[-tail_keep:] if tail_keep else window[:head_keep]
        omitted_middle = len(window) - len(display_window)

    meta = {
        "reason": reason,
        "requested_meaningful_user_messages": meaningful_user_messages,
        "selected_meaningful_user_indices": selected_user_indices,
        "skipped_low_signal_tail_user_messages": skipped_low_signal_after_last_meaningful,
        "start_message_index": start_index,
        "start_turn_id": messages[start_index].turn_id if messages else "",
        "full_window_message_count": len(window),
        "displayed_message_count": len(display_window),
        "omitted_middle_message_count": omitted_middle,
    }
    return display_window, meta


def parse_rollout(path: Path, max_message_chars: int = 1000, include_outputs: bool = False) -> ParsedRollout:
    parsed = ParsedRollout(raw_bytes=path.stat().st_size if path.exists() else 0)
    turns_by_id: dict[str, TurnSummary] = {}
    current_turn_id: str | None = None
    visible_fragments: list[str] = []

    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parsed.line_count += 1
            line = line.rstrip("\n")
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            row_type = row.get("type")
            payload = row.get("payload") or {}

            if row_type == "session_meta":
                parsed.meta.update(payload)
                if payload.get("id") and not current_turn_id:
                    current_turn_id = None
                continue

            if row_type == "turn_context":
                current_turn_id = payload.get("turn_id") or current_turn_id
                turn = get_turn(turns_by_id, current_turn_id)
                if payload.get("cwd"):
                    parsed.meta.setdefault("cwd", payload.get("cwd"))
                if payload.get("model"):
                    parsed.meta.setdefault("model", payload.get("model"))
                continue

            if row_type == "event_msg":
                event_type = payload.get("type")
                if event_type == "task_started":
                    current_turn_id = payload.get("turn_id") or current_turn_id
                    turn = get_turn(turns_by_id, current_turn_id)
                    turn.started_at = epoch_to_iso(payload.get("started_at")) or parse_iso_ts(row.get("timestamp"))
                    turn.status = "started"
                elif event_type in {"turn_aborted", "task_completed", "turn_completed"}:
                    tid = payload.get("turn_id") or current_turn_id
                    turn = get_turn(turns_by_id, tid)
                    turn.completed_at = epoch_to_iso(payload.get("completed_at")) or parse_iso_ts(row.get("timestamp"))
                    turn.status = str(payload.get("reason") or event_type).replace("turn_", "")
                elif event_type in {"user_message", "agent_message"}:
                    turn = get_turn(turns_by_id, current_turn_id)
                    text = safe_text(payload.get("message"), max_message_chars)
                    if text:
                        visible_fragments.append(text)
                        if event_type == "user_message":
                            turn.user_messages.append(text)
                            parsed.messages.append(
                                MessageRecord(
                                    index=len(parsed.messages),
                                    turn_id=turn.id,
                                    role="user",
                                    text=text,
                                    source="event_msg",
                                )
                            )
                        else:
                            phase = payload.get("phase")
                            prefix = f"[{phase}] " if phase else ""
                            turn.agent_messages.append(prefix + text)
                            parsed.messages.append(
                                MessageRecord(
                                    index=len(parsed.messages),
                                    turn_id=turn.id,
                                    role="assistant",
                                    text=text,
                                    phase=str(phase or ""),
                                    source="event_msg",
                                )
                            )
                elif event_type == "token_count":
                    info = payload.get("info") or {}
                    usage = info.get("total_token_usage") or {}
                    if usage:
                        parsed.last_token_usage = usage
                        total = int(usage.get("total_tokens") or 0)
                        parsed.max_total_tokens_seen = max(parsed.max_total_tokens_seen, total)
                        get_turn(turns_by_id, current_turn_id).token_counts.append(
                            f"total={total}, input={usage.get('input_tokens')}, output={usage.get('output_tokens')}"
                        )
                elif event_type in {"patch_apply_end", "file_change"}:
                    turn = get_turn(turns_by_id, payload.get("turn_id") or current_turn_id)
                    changes = payload.get("changes") or {}
                    if isinstance(changes, dict):
                        for file_path, detail in changes.items():
                            kind = "change"
                            if isinstance(detail, dict):
                                kind = str((detail.get("type") or detail.get("kind") or "change"))
                            turn.file_changes.append(f"{kind}: {strip_extended_prefix(str(file_path))}")
                    stdout = payload.get("stdout")
                    if stdout:
                        turn.tool_outputs.append(one_line(stdout, 240))
                continue

            if row_type == "response_item":
                item_type = payload.get("type")
                turn = get_turn(turns_by_id, current_turn_id)
                if item_type == "message":
                    role = payload.get("role")
                    text = message_content_text(payload.get("content"))
                    if text:
                        text = safe_text(text, max_message_chars)
                        visible_fragments.append(text)
                        if role == "user":
                            turn.user_messages.append(text)
                            parsed.messages.append(
                                MessageRecord(
                                    index=len(parsed.messages),
                                    turn_id=turn.id,
                                    role="user",
                                    text=text,
                                    source="response_item",
                                )
                            )
                        elif role == "assistant":
                            phase = payload.get("phase")
                            prefix = f"[{phase}] " if phase else ""
                            turn.assistant_messages.append(prefix + text)
                            parsed.messages.append(
                                MessageRecord(
                                    index=len(parsed.messages),
                                    turn_id=turn.id,
                                    role="assistant",
                                    text=text,
                                    phase=str(phase or ""),
                                    source="response_item",
                                )
                            )
                elif item_type in {"function_call", "custom_tool_call"}:
                    name = payload.get("name") or "tool"
                    args = payload.get("arguments") or payload.get("input") or ""
                    turn.tool_calls.append(f"{name}: {one_line(args, 220)}")
                elif item_type in {"function_call_output", "custom_tool_call_output"}:
                    if include_outputs:
                        turn.tool_outputs.append(one_line(payload.get("output"), 500))
                continue

    parsed.turns = list(turns_by_id.values())
    parsed.messages = dedupe_messages(parsed.messages)
    parsed.visible_chars = sum(len(x) for x in visible_fragments)
    parsed.estimated_visible_tokens = estimate_tokens("\n".join(visible_fragments))
    return parsed


def compact_title(row: dict[str, Any], limit: int = 120) -> str:
    return one_line(row.get("title") or row.get("thread_name") or row.get("preview") or row.get("first_user_message") or "", limit)


def search_threads(codex_home: Path, query: str, limit: int) -> list[dict[str, Any]]:
    rows = list(iter_threads_from_db(codex_home))
    q = query.strip().lower()
    terms = [t for t in re.split(r"\s+", q) if t]
    scored: list[tuple[int, dict[str, Any]]] = []
    for row in rows:
        hay = "\n".join(
            str(row.get(k) or "")
            for k in ["id", "title", "preview", "first_user_message", "cwd", "rollout_path"]
        ).lower()
        if not terms:
            score = 1
        else:
            score = sum(10 if t in hay else 0 for t in terms)
            if q and q in hay:
                score += 25
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda item: (item[0], item[1].get("updated_at") or 0), reverse=True)
    return [row for _, row in scored[:limit]]


def recent_threads(codex_home: Path, limit: int) -> list[dict[str, Any]]:
    return list(iter_threads_from_db(codex_home))[:limit]


def print_thread_table(rows: list[dict[str, Any]]) -> str:
    lines = []
    for row in rows:
        lines.append(
            "\n".join(
                [
                    f"- id: `{row.get('id')}`",
                    f"  title: {compact_title(row)}",
                    f"  cwd: `{strip_extended_prefix(str(row.get('cwd') or ''))}`",
                    f"  updated: {epoch_to_iso(row.get('updated_at'))}",
                    f"  tokens_used: {row.get('tokens_used', '')}",
                    f"  archived: {row.get('archived', '')}",
                ]
            )
        )
    return "\n".join(lines) if lines else "未找到候选会话。"


def build_show_summary(
    codex_home: Path,
    thread_id: str,
    tail_turns: int,
    max_message_chars: int,
    include_outputs: bool,
    include_message_window: bool,
    window_meaningful_user_messages: int,
    window_max_messages: int,
) -> tuple[str, dict[str, Any]]:
    db_row = load_thread_from_db(codex_home, thread_id)
    rollout_path = normalize_rollout_path(
        codex_home,
        str(db_row.get("rollout_path")) if db_row else None,
        thread_id,
    )
    if not db_row and not rollout_path:
        raise SystemExit(f"找不到会话：{thread_id}")

    parsed = parse_rollout(rollout_path, max_message_chars=max_message_chars, include_outputs=include_outputs) if rollout_path else ParsedRollout()
    meta = dict(parsed.meta)
    if db_row:
        meta = {**meta, **db_row}

    stored_tokens = int(meta.get("tokens_used") or parsed.max_total_tokens_seen or 0)
    estimated_transcript_tokens = parsed.estimated_visible_tokens
    risk_tokens = max(estimated_transcript_tokens, min(stored_tokens, 1_000_000) if stored_tokens else 0)
    risk = warning_level(risk_tokens)

    title = meta.get("title") or meta.get("preview") or meta.get("first_user_message") or parsed.meta.get("id") or thread_id
    lines: list[str] = []
    lines.append(f"# Codex 旧会话交接摘要")
    lines.append("")
    lines.append("## 会话定位")
    lines.append("")
    lines.append(f"- thread_id: `{thread_id}`")
    lines.append(f"- title: {one_line(title, 300)}")
    lines.append(f"- cwd: `{strip_extended_prefix(str(meta.get('cwd') or ''))}`")
    lines.append(f"- rollout_path: `{strip_extended_prefix(str(rollout_path or ''))}`")
    lines.append(f"- created_at: {epoch_to_iso(meta.get('created_at')) or parse_iso_ts(parsed.meta.get('timestamp'))}")
    lines.append(f"- updated_at: {epoch_to_iso(meta.get('updated_at'))}")
    lines.append(f"- status_hint: archived={meta.get('archived', '')}, model={meta.get('model', '')}, effort={meta.get('reasoning_effort', '')}")
    if meta.get("git_branch") or meta.get("git_sha"):
        lines.append(f"- git: branch=`{meta.get('git_branch') or ''}`, sha=`{meta.get('git_sha') or ''}`")
    lines.append("")
    lines.append("## 上下文体量评估")
    lines.append("")
    lines.append(f"- token_budget_warning: `{risk}`")
    lines.append(f"- stored_tokens_used: {stored_tokens}")
    lines.append(f"- rollout_bytes: {parsed.raw_bytes}")
    lines.append(f"- rollout_lines: {parsed.line_count}")
    lines.append(f"- visible_chars_extracted: {parsed.visible_chars}")
    lines.append(f"- estimated_transcript_tokens: {estimated_transcript_tokens}")
    if parsed.last_token_usage:
        lines.append(f"- last_token_usage: `{json.dumps(parsed.last_token_usage, ensure_ascii=False)}`")
    if risk in {"high", "critical"}:
        lines.append("- 建议：不要读取完整 JSONL；只用本摘要、tail turns 和项目当前 diff 续接。")
    lines.append("")

    message_window: list[MessageRecord] = []
    message_window_meta: dict[str, Any] = {}
    if include_message_window:
        message_window, message_window_meta = select_recovery_messages(
            parsed.messages,
            meaningful_user_messages=window_meaningful_user_messages,
            max_messages=window_max_messages,
        )
        lines.append("## 定向末尾交接窗口")
        lines.append("")
        lines.append(
            "从最后若干条有意义的用户消息向前扩到其前一条 assistant 消息，"
            "再一直读取到会话末尾；`继续`/仅 thread id 等低信息量用户消息会被跳过并继续向前扩。"
        )
        lines.append("")
        lines.append(f"- reason: `{message_window_meta.get('reason', '')}`")
        lines.append(f"- selected_meaningful_user_indices: `{message_window_meta.get('selected_meaningful_user_indices', [])}`")
        lines.append(f"- skipped_low_signal_tail_user_messages: {message_window_meta.get('skipped_low_signal_tail_user_messages', 0)}")
        lines.append(f"- start_message_index: {message_window_meta.get('start_message_index', '')}")
        lines.append(f"- full_window_message_count: {message_window_meta.get('full_window_message_count', 0)}")
        if message_window_meta.get("omitted_middle_message_count", 0):
            lines.append(
                f"- omitted_middle_message_count: {message_window_meta.get('omitted_middle_message_count')} "
                f"（为保护上下文，只展示窗口开头和最新尾部）"
            )
        lines.append("")
        for message in message_window:
            phase = f" {message.phase}" if message.phase else ""
            lines.append(f"### message {message.index} · {message.role}{phase} · turn `{message.turn_id}`")
            lines.append("")
            lines.append(safe_text(message.text, max_message_chars))
            lines.append("")

    turns = parsed.turns[-tail_turns:] if tail_turns > 0 else parsed.turns
    lines.append(f"## 最近 {len(turns)} 个 turn")
    lines.append("")
    for turn in turns:
        lines.append(f"### turn `{turn.id}`")
        lines.append("")
        lines.append(f"- status: {turn.status}")
        if turn.started_at:
            lines.append(f"- started_at: {turn.started_at}")
        if turn.completed_at:
            lines.append(f"- completed_at: {turn.completed_at}")
        for text in turn.user_messages[-3:]:
            lines.append(f"- user: {safe_text(text, max_message_chars)}")
        for text in (turn.agent_messages + turn.assistant_messages)[-5:]:
            lines.append(f"- assistant: {safe_text(text, max_message_chars)}")
        if turn.file_changes:
            lines.append("- file_changes:")
            for change in turn.file_changes[-20:]:
                lines.append(f"  - `{change}`")
        if turn.tool_calls:
            lines.append("- tool_calls:")
            for call in turn.tool_calls[-12:]:
                lines.append(f"  - {call}")
        if turn.tool_outputs:
            lines.append("- tool_outputs:")
            for out in turn.tool_outputs[-8:]:
                lines.append(f"  - {out}")
        if turn.token_counts:
            lines.append("- token_counts:")
            for count in turn.token_counts[-5:]:
                lines.append(f"  - {count}")
        lines.append("")

    safe_meta_keys = [
        "id",
        "title",
        "preview",
        "first_user_message",
        "cwd",
        "created_at",
        "updated_at",
        "created_at_ms",
        "updated_at_ms",
        "rollout_path",
        "archived",
        "git_branch",
        "git_sha",
        "model",
        "reasoning_effort",
        "source",
        "thread_source",
        "cli_version",
    ]
    safe_meta = {key: meta.get(key) for key in safe_meta_keys if key in meta}
    data = {
        "thread_id": thread_id,
        "meta": safe_meta,
        "rollout_path": str(rollout_path) if rollout_path else None,
        "token_budget_warning": risk,
        "stored_tokens_used": stored_tokens,
        "estimated_transcript_tokens": estimated_transcript_tokens,
        "raw_bytes": parsed.raw_bytes,
        "line_count": parsed.line_count,
        "tail_turn_count": len(turns),
        "message_window": message_window_meta,
    }
    return "\n".join(lines), data


def command_show(args: argparse.Namespace) -> None:
    codex_home = Path(args.codex_home).expanduser()
    summary, data = build_show_summary(
        codex_home=codex_home,
        thread_id=args.thread_id,
        tail_turns=args.tail_turns,
        max_message_chars=args.max_message_chars,
        include_outputs=args.include_outputs,
        include_message_window=args.message_window,
        window_meaningful_user_messages=args.window_meaningful_users,
        window_max_messages=args.window_max_messages,
    )
    if args.write_summary:
        out = Path(args.write_summary).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(summary, encoding="utf-8")
    if args.json:
        if args.write_summary:
            data["write_summary"] = str(Path(args.write_summary).expanduser())
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(summary)
        if args.write_summary:
            print(f"\n已写入摘要：`{Path(args.write_summary).expanduser()}`")


def command_search(args: argparse.Namespace) -> None:
    codex_home = Path(args.codex_home).expanduser()
    rows = search_threads(codex_home, args.query, args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"# 搜索结果：{args.query}\n")
        print(print_thread_table(rows))


def command_recent(args: argparse.Namespace) -> None:
    codex_home = Path(args.codex_home).expanduser()
    rows = recent_threads(codex_home, args.limit)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
    else:
        print("# 最近 Codex 会话\n")
        print(print_thread_table(rows))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Read and summarize local Codex thread history.")
    parser.add_argument(
        "--codex-home",
        default=str(default_codex_home()),
        help=(
            "Codex home directory. Defaults to CODEX_HOME when set; otherwise "
            "%%USERPROFILE%%\\.codex on Windows and ~/.codex on macOS/Linux."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_show = sub.add_parser("show", help="Show one thread by exact id")
    p_show.add_argument("--thread-id", required=True)
    p_show.add_argument("--tail-turns", type=int, default=8)
    p_show.add_argument("--max-message-chars", type=int, default=1200)
    p_show.add_argument("--include-outputs", action="store_true", help="Include truncated tool outputs")
    p_show.add_argument(
        "--message-window",
        dest="message_window",
        action="store_true",
        default=True,
        help="Print a targeted end-window: previous assistant before the last meaningful user messages through the end. Enabled by default.",
    )
    p_show.add_argument(
        "--no-message-window",
        dest="message_window",
        action="store_false",
        help="Disable targeted end-window output.",
    )
    p_show.add_argument(
        "--window-meaningful-users",
        type=int,
        default=2,
        help="How many meaningful non-trivial tail user messages to anchor the targeted end-window.",
    )
    p_show.add_argument(
        "--window-max-messages",
        type=int,
        default=80,
        help="Maximum messages to display from the targeted end-window; keeps anchor and newest tail if exceeded.",
    )
    p_show.add_argument("--write-summary", help="Write markdown summary to a file")
    p_show.add_argument("--json", action="store_true")
    p_show.set_defaults(func=command_show)

    p_search = sub.add_parser("search", help="Search threads by title/preview/cwd/id")
    p_search.add_argument("--query", required=True)
    p_search.add_argument("--limit", type=int, default=10)
    p_search.add_argument("--json", action="store_true")
    p_search.set_defaults(func=command_search)

    p_recent = sub.add_parser("recent", help="List recent threads")
    p_recent.add_argument("--limit", type=int, default=12)
    p_recent.add_argument("--json", action="store_true")
    p_recent.set_defaults(func=command_recent)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
