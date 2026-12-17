"""What each agent is: name, system prompt, output model, plus the runner
interface used to invoke an agent and a tolerant JSON parser.

Framework-independent. The Microsoft Agent Framework objects are built from
these specs in agents.py.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cached_property
from typing import Any, Callable, Protocol

from pydantic import BaseModel, ValidationError

from .config import PROMPTS_DIR
from .models import AnalystOutput, CollectorOutput, ReporterOutput
from .run_log import RunLogger


@dataclass(frozen=True)
class AgentSpec:
    name: str
    description: str
    prompt_file: str
    output_model: type[BaseModel]
    #: name of the tool whose call IS the agent's answer (its arguments = output_model);
    #: calling it successfully ends the agent's turn. None: the answer is the final text.
    submit_tool: str | None = None

    @cached_property
    def instructions(self) -> str:
        text = (PROMPTS_DIR / self.prompt_file).read_text(encoding="utf-8").strip()
        if not text:
            raise ValueError(f"Prompt file {self.prompt_file} is empty")
        return text

    def output_schema_json(self) -> str:
        return json.dumps(self.output_model.model_json_schema(), indent=2)


COLLECTOR = AgentSpec(
    name="collector",
    description="Turns the user's request into news searches and runs them with the search tool.",
    prompt_file="collector-agent.md",
    output_model=CollectorOutput,
    submit_tool="submit_search_report",
)
ANALYST = AgentSpec(
    name="analyst",
    description="Scores candidate articles against the request and decides if more searching is needed.",
    prompt_file="analyst-agent.md",
    output_model=AnalystOutput,
)
REPORTER = AgentSpec(
    name="reporter",
    description="Writes a short digest of the selected articles.",
    prompt_file="Reporter-agent.md",
    output_model=ReporterOutput,
)
ALL_AGENTS = (COLLECTOR, ANALYST, REPORTER)


class AgentRunner(Protocol):
    async def run(self, spec: AgentSpec, message: str, tools: list[Callable[..., Any]],
                  logger: RunLogger, context: dict[str, Any] | None = None) -> BaseModel:
        """Run one agent turn (including its tool calls) and return its structured output.

        `context` holds the same information as `message` in structured form.
        LLM-backed runners ignore it; the offline heuristic runner and tests use it.
        """
        ...


class AgentOutputError(Exception):
    pass



_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def parse_structured_output(text: str, model: type[BaseModel]) -> BaseModel:
    """Parse a model's text answer into `model`, tolerating code fences and
    surrounding prose (smaller open models often add them)."""
    candidates = [text.strip()]
    candidates += [m.strip() for m in _FENCE_RE.findall(text)]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        candidates.append(text[start:end + 1])
    last_error: Exception | None = None
    for candidate in candidates:
        try:
            return model.model_validate_json(candidate)
        except (ValidationError, ValueError) as e:
            last_error = e
    raise AgentOutputError(f"Could not parse {model.__name__} from agent output: {last_error}")
