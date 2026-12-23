#!/usr/bin/env python3
"""Regression tests for Codex paginated/forked rollout history."""
import json, os, pathlib, subprocess, sys, tempfile

PKG = pathlib.Path(__file__).resolve().parents[1]
MANAGER = PKG / "manager_v2.py"

def line(kind, payload, ordinal):
    return json.dumps({
        "timestamp": "2026-12-18T01:00:00Z",
        "ordinal": ordinal,
        "type": kind,
        "payload": payload,
    }, ensure_ascii=False, separators=(",", ":"))

def main():
    with tempfile.TemporaryDirectory(prefix="codex-paginated-history-") as tmp:
        home = pathlib.Path(tmp)
        sessions = home / ".codex" / "sessions"
        sessions.mkdir(parents=True)
        parent_id = "parent-session-test"
        child_id = "fork-session-test"

        parent = (
            line("session_meta", {"id": parent_id}, 0) + "\n" +
            line("event_msg", {"type": "user_message", "message": "父会话用户消息"}, 1) + "\n" +
            line("response_item", {"type": "message", "role": "assistant",
                                   "content": [{"type": "output_text", "text": "父会话助手回复"}]}, 2) + "\n"
        ).encode("utf-8")
        (sessions / f"rollout-{parent_id}.jsonl").write_bytes(parent)

        child = [
            line("session_meta", {
                "id": child_id,
                "history_mode": "paginated",
                "history_base": {
                    "thread_id": parent_id,
                    "end_ordinal_exclusive": 3,
                    "end_byte_offset": len(parent),
                },
            }, 0),
            line("event_msg", {"type": "thread_settings_applied"}, 1),
            line("event_msg", {"type": "user_message", "message": "分支后的新消息"}, 2),
        ]
        (sessions / f"rollout-{child_id}.jsonl").write_text("\n".join(child) + "\n", encoding="utf-8")

        env = os.environ.copy()
        env["HOME"] = tmp
        result = subprocess.run(
            [sys.executable, str(MANAGER), "thread-detail", "--ids-json", json.dumps([child_id])],
            env=env, capture_output=True, text=True, check=True,
        )
        event = json.loads(result.stdout.strip().splitlines()[-1])
        texts = [item["text"] for item in event["messages"]]
        assert texts == ["父会话用户消息", "父会话助手回复", "分支后的新消息"], texts
        assert event["inherited_history"] is True
        print("PASS paginated fork history inheritance")

if __name__ == "__main__":
    main()
