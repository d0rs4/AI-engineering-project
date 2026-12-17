"""Per-run agent conversation log.

* logs/<run_id>.jsonl          one JSON object per event: the complete record
* logs/<run_id>.log            the same events as readable lines, written live
                               (logs/latest.log points to the newest run)
* logs/<run_id>.requests.jsonl only with debug_requests: every request sent to
                               the model, in full

Event types written by the pipeline / tools / runners:
  run_start, round_start, agent_input, llm_request, llm_response, llm_error,
  tool_call, tool_result, llm_message, llm_usage, agent_output, agent_error,
  round_end, selection, run_end, warning
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .conversation_log import ConversationLog, format_event


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(3)


class RunLogger:
    def __init__(self, log_dir: Path, run_id: str, debug_requests: bool = False):
        self.run_id = run_id
        log_dir.mkdir(parents=True, exist_ok=True)
        self.path = log_dir / f"{run_id}.jsonl"
        self._fh = self.path.open("a", encoding="utf-8")
        self.conversation = ConversationLog(log_dir / f"{run_id}.log",
                                            latest_link=log_dir / "latest.log")
        self.requests_path = log_dir / f"{run_id}.requests.jsonl" if debug_requests else None
        self._requests_fh = self.requests_path.open("a", encoding="utf-8") if self.requests_path else None

    def event(self, event: str, agent: str | None = None, **data: Any) -> None:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": self.run_id,
            "event": event,
            "agent": agent,
            **data,
        }
        self._fh.write(json.dumps(record, ensure_ascii=False, default=_default) + "\n")
        self._fh.flush()
        try:
            self.conversation.write(format_event(json.loads(json.dumps(record, default=_default))))
        except Exception as e:  # noqa: BLE001  - the readable log must never break a run
            self.conversation.write([f"(could not format {event} event: {e!r})"])

    def request_dump(self, agent: str, **data: Any) -> None:
        """Full model request/response (debug_requests only)."""
        if self._requests_fh is None:
            return
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                  "agent": agent, **data}
        try:
            line = json.dumps(record, ensure_ascii=False, default=_default)
        except Exception as e:  # noqa: BLE001  - debugging output must never break a run
            line = json.dumps({"agent": agent, "error": f"could not serialise request: {e!r}"})
        self._requests_fh.write(line + "\n")
        self._requests_fh.flush()

    def close(self) -> None:
        self._fh.close()
        self.conversation.close()
        if self._requests_fh:
            self._requests_fh.close()

    def __enter__(self) -> "RunLogger":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()


def _default(obj: Any) -> Any:
    if isinstance(obj, type):                 # e.g. a pydantic class used as response_format
        return obj.__name__
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if isinstance(obj, Path):
        return str(obj)
    return repr(obj)
