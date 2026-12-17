"""Read local Codex token counters without exporting conversation content.

These counters describe the current chat request, not an individual manuscript
or Python invocation. Outside Codex, or without a local counter log, usage is
unavailable. A snapshot cannot include the reply generated after that snapshot.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path


def _events(path: Path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (ValueError, TypeError):
                continue
            if isinstance(event, dict):
                yield event


def _usage_window(path: Path, *, whole_session: bool = False) -> dict:
    previous = {}
    baseline = {}
    request_at = None
    sampled_until = None
    for event in _events(path):
        payload = event.get("payload") or {}
        if (
            not whole_session
            and event.get("type") == "response_item"
            and payload.get("type") == "message"
            and payload.get("role") == "user"
        ):
            baseline = dict(previous)
            request_at = event.get("timestamp")
        if event.get("type") == "event_msg" and payload.get("type") == "token_count":
            usage = (payload.get("info") or {}).get("total_token_usage")
            if isinstance(usage, dict):
                previous = usage
                sampled_until = event.get("timestamp")
    if not previous:
        return {}
    delta = {
        key: value - baseline.get(key, 0)
        for key, value in previous.items()
        if isinstance(value, int)
    }
    if any(value < 0 for value in delta.values()):
        return {}
    return {
        "request_started_at": request_at,
        "sampled_until": sampled_until,
        "usage": delta,
        "source_file": path.name,
    }


def read_codex_token_usage() -> dict:
    """Return a snapshot for the active request plus its newly spawned agents."""
    unavailable = {
        "status": "unavailable",
        "reason": "No local Codex token counter for the active request is available.",
    }
    thread_id = os.environ.get("CODEX_THREAD_ID", "")
    sessions = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    if not thread_id or not sessions.is_dir():
        return unavailable
    try:
        candidates = list(sessions.rglob(f"*{thread_id}*.jsonl"))
        if not candidates:
            return unavailable
        root_path = max(candidates, key=lambda path: path.stat().st_mtime)
        root = _usage_window(root_path)
        if not root or not root["request_started_at"]:
            return unavailable
        request_at = datetime.fromisoformat(
            root["request_started_at"].replace("Z", "+00:00")
        )
        components = [{"kind": "main_conversation", **root}]
        # Limit discovery to dates spanned by this request, including the
        # adjacent day because session directories may use local dates.
        today = datetime.now(timezone.utc).date()
        day = request_at.date() - timedelta(days=1)
        while day <= today + timedelta(days=1):
            directory = sessions / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
            for path in directory.glob("*.jsonl"):
                if path == root_path:
                    continue
                with path.open(encoding="utf-8") as stream:
                    first = stream.readline()
                try:
                    metadata = json.loads(first).get("payload") or {}
                except (ValueError, TypeError):
                    continue
                source = metadata.get("source")
                if not isinstance(source, dict):
                    continue
                spawn = (source.get("subagent") or {}).get("thread_spawn") or {}
                if spawn.get("parent_thread_id") != thread_id:
                    continue
                created_at = datetime.fromisoformat(
                    str(metadata.get("timestamp") or "").replace("Z", "+00:00")
                )
                if created_at < request_at:
                    continue
                child = _usage_window(path, whole_session=True)
                if child:
                    components.append({
                        "kind": "subagent",
                        "agent": spawn.get("agent_path"),
                        **child,
                    })
            day += timedelta(days=1)
        totals = {}
        for component in components:
            for key, value in component["usage"].items():
                totals[key] = totals.get(key, 0) + value
        return {
            "status": "snapshot",
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "request_started_at": root["request_started_at"],
            "sampled_until": root["sampled_until"],
            "scope": "Current main conversation request and direct subagents created during it.",
            "usage": totals,
            "components": components,
            "notes": [
                "Input tokens include repeated context; cached input is a subset of input.",
                "Counters use the local runtime's definitions, including its total_tokens field.",
                "Snapshots from the same request overlap and must not be added together.",
                "The snapshot excludes the reply and any tool/model work generated afterwards.",
                "These are token counters, not a monetary charge or a measurement of GPU time.",
            ],
        }
    except (OSError, ValueError, TypeError, AttributeError):
        return unavailable


if __name__ == "__main__":
    print(json.dumps(read_codex_token_usage(), ensure_ascii=False, indent=2))
