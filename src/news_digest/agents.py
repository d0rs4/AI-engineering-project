"""The agents and their workflow, built on Microsoft Agent Framework (MAF).

Workflow (MAF WorkflowBuilder, conditional edges):

        ┌──────────── analyst: "not done" ────────────┐
        ▼                                              │
    [collector] ──────────────────────────────▶ [analyst] ── "done" ──▶ [reporter] ──▶ output
     tool: search_news                          (no tool: grades the snippets it is given)

* collector  runs the Collector agent, which calls `search_news`
* analyst    scores the new articles with the Analyst agent, merges the scores and
             decides whether the loop is done:
               - target reached (`target_articles` scoring >= `min_score`)
               - the Analyst says `sufficient`
               - `max_rounds` reached
             Otherwise the Analyst's feedback goes back to the collector.
* reporter   picks the best articles, runs the Reporter agent and yields the
             final `DigestResult` as the workflow output.

The state moves through the graph as a `DigestState` message. Each executor
works on a deep copy, because edge conditions are evaluated after the message
is sent and an in-place change by the next executor would fire both edges.

Agents are invoked through an `AgentRunner` (specs.py):
* `LehmusAgentRunner`: real MAF `Agent`s on Lehmus (OpenAI Responses API)
* `HeuristicRunner`:   offline stand-in without an LLM (runners/heuristic.py)
"""

from __future__ import annotations

import copy
import json
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable, Never

from agent_framework import (Agent, ChatContext, ChatMiddleware, Executor, FunctionInvocationContext,
                             FunctionMiddleware, MiddlewareTermination, WorkflowBuilder,
                             WorkflowContext, handler)
from pydantic import BaseModel

from .config import Settings
from .messages import analyst_message, collector_message, reporter_message
from .models import AnalystOutput, ArticleAssessment, CollectorOutput, ReporterOutput
from .providers import make_provider
from .providers.base import NewsProvider
from .report import (DigestResult, render_markdown, reporter_articles, save_result,
                     select_articles)
from .run_log import RunLogger, new_run_id
from .runners.heuristic import HeuristicRunner, extract_keywords
from .specs import (ANALYST, COLLECTOR, REPORTER, AgentOutputError, AgentRunner, AgentSpec,
                    parse_structured_output)
from .storage import Storage
from .tools import NewsToolbox


# =========================================================================== #
# Agents on Lehmus (Microsoft Agent Framework)
# =========================================================================== #
#: the text MAF returns when its function-call limit ends a turn without a model answer
#: (agent_framework._tools._FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT, private, so copied)
#: rounds the loop may continue after the last search round before the guardrail stops it
#: (only reachable when the analyst ignores "searching is no longer possible")
GUARDRAIL_EXTRA_ROUNDS = 2

NO_ANSWER_PLACEHOLDER = "Function invocation limit reached before a final answer could be produced."


class LehmusAgentRunner:
    """Runs each agent as a MAF `Agent` on the Lehmus OpenAI-style Responses API.

    Findings from testing Lehmus (see DEVELOPMENT.md) shape this class:
    * `previous_response_id` is not supported -> `store=False`, so MAF sends
      the full history on every call (stateless).
    * tools + a forced JSON schema in one request -> the model skips the tools.
      So agents with tools get no `response_format`; their final text is
      parsed as JSON. The Reporter (no tools) gets the schema directly.
    * If the text cannot be parsed, one extra "format as JSON" call is made.
    """

    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        if client is None:
            from agent_framework.openai import OpenAIChatClient   # Responses API client
            client = OpenAIChatClient(model=settings.llm_model, api_key=settings.llm_api_key,
                                      base_url=settings.llm_base_url)
        cfg = getattr(client, "function_invocation_configuration", None)
        if isinstance(cfg, dict):
            cfg["max_iterations"] = settings.llm_max_tool_iterations
            # second safeguard next to the toolbox's own per-round search limit:
            # MAF stops running tools after this many calls in one agent turn
            # (best effort, checked after each batch) and forces a text answer
            cfg["max_function_calls"] = settings.max_searches_per_round + 3   # + submit + slack
            # one tool call at a time: searches share the SQLite connection and quota counter
            cfg["allow_concurrent_invocation"] = False
        self.client = client

    def _agent(self, spec: AgentSpec) -> Agent:
        return Agent(client=self.client, name=spec.name, description=spec.description,
                     instructions=spec.instructions)

    async def run(self, spec: AgentSpec, message: str, tools: list[Callable[..., Any]],
                  logger: RunLogger, context: dict[str, Any] | None = None) -> BaseModel:
        agent = self._agent(spec)
        options: dict[str, Any] = {"store": False, "temperature": self.settings.llm_temperature}
        if not tools:
            options["response_format"] = spec.output_model
        middleware: list[Any] = [ModelCallLogger(logger, spec.name)]
        if spec.submit_tool and tools:
            middleware.append(SubmitEndsTurn(spec.submit_tool))
        try:
            response = await agent.run(message, tools=tools or None, options=options,
                                       middleware=middleware)
        except Exception as e:  # noqa: BLE001
            if "response_format" not in options:
                raise
            # schema-constrained output rejected by the server -> plain text + parsing
            logger.event("warning", agent=spec.name, message=f"structured output failed: {e!r}")
            options.pop("response_format")
            response = await agent.run(message, options=options, middleware=middleware)
        _log_messages(logger, spec.name, response)

        if spec.submit_tool:
            submitted = _submitted_answer(response, spec)
            if submitted is not None:
                return submitted
            logger.event("warning", agent=spec.name,
                         message=f"the agent did not call {spec.submit_tool}; reading its text")

        text = _final_text(response)
        if _no_answer(text):
            # e.g. the tool-call limit was hit and the forced last call came back empty:
            # MAF then returns a placeholder text. Reformatting that would invent an answer.
            logger.event("warning", agent=spec.name,
                         message="no final answer from the model (tool-call limit reached?); "
                                 "asking once more without tools")
            return await self._final_answer(spec, message, _tool_summary(response), logger)
        try:
            return parse_structured_output(text, spec.output_model)
        except AgentOutputError as e:
            if "{" not in text:
                # prose without any JSON ("Here is my answer."): nothing to reformat,
                # reformatting would invent the content. Ask for the answer itself.
                logger.event("warning", agent=spec.name,
                             message=f"answer had no JSON ({_short_text(text)!r}); asking once "
                                     "more without tools")
                return await self._final_answer(spec, message, _tool_summary(response), logger)
            logger.event("warning", agent=spec.name, message=f"unparseable output, reformatting: {e}")
            return await self._reformat(spec, text, logger)

    async def _final_answer(self, spec: AgentSpec, message: str, tool_summary: str,
                            logger: RunLogger) -> BaseModel:
        """One extra call without tools: the original task, a summary of the tool calls
        already made, and the JSON schema enforced."""
        agent = Agent(client=self.client, name=f"{spec.name}-final", instructions=spec.instructions)
        prompt = (f"{message}\n\nYou have already used your tools in this turn:\n"
                  f"{tool_summary}\n\nDo not call any tool. Answer now with only "
                  "the JSON object.")
        options = {"store": False, "temperature": self.settings.llm_temperature,
                   "response_format": spec.output_model}
        result = await agent.run(prompt, options=options,
                                 middleware=[ModelCallLogger(logger, agent.name)])
        _log_messages(logger, agent.name, result)
        text = _final_text(result)
        if _no_answer(text):
            raise AgentOutputError(f"{spec.name}: the model gave no answer")
        return parse_structured_output(text, spec.output_model)

    async def _reformat(self, spec: AgentSpec, text: str, logger: RunLogger) -> BaseModel:
        """One extra call without tools that turns the agent's answer into valid JSON."""
        formatter = Agent(client=self.client, name=f"{spec.name}-formatter",
                          instructions="Convert the given answer into a JSON object that follows "
                                       "the given JSON schema. Keep the content, output only JSON.")
        prompt = (f"JSON schema:\n{spec.output_schema_json()}\n\nAnswer to convert:\n{text}")
        response = await formatter.run(prompt, options={"store": False, "temperature": 0.0},
                                       middleware=[ModelCallLogger(logger, formatter.name)])
        _log_messages(logger, f"{spec.name}-formatter", response)
        return parse_structured_output(_final_text(response), spec.output_model)


class SubmitEndsTurn(FunctionMiddleware):
    """MAF function middleware: once the agent's submit tool has accepted the answer,
    end the tool loop (MiddlewareTermination), so the model is not asked again.
    The agent decided it is done by calling the tool; this only stops the framework
    from prompting it for more."""

    def __init__(self, tool_name: str):
        self.tool_name = tool_name

    async def process(self, context: FunctionInvocationContext, call_next: Any) -> None:
        await call_next()
        if context.function.name == self.tool_name and '"received"' in _result_text(context.result):
            raise MiddlewareTermination("answer submitted", result=context.result)


def _result_text(result: Any) -> str:
    if isinstance(result, list):
        return " ".join(str(getattr(c, "result", None) or getattr(c, "text", None) or c)
                        for c in result)
    return json.dumps(result) if isinstance(result, dict) else str(result)


def _submitted_answer(response: Any, spec: AgentSpec) -> BaseModel | None:
    """The arguments of the last accepted submit-tool call, as the output model."""
    results = {c.call_id: str(c.result) for m in response.messages for c in m.contents
               if c.type == "function_result"}
    calls = [c for m in response.messages for c in m.contents
             if c.type == "function_call" and c.name == spec.submit_tool]
    for call in reversed(calls):
        if "received" not in results.get(call.call_id, ""):
            continue
        args = call.arguments
        try:
            data = json.loads(args) if isinstance(args, str) else dict(args or {})
            return spec.output_model.model_validate(data)
        except (ValueError, TypeError):
            continue
    return None


def _short_text(text: str, limit: int = 80) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _no_answer(text: str) -> bool:
    text = (text or "").strip()
    return not text or text == NO_ANSWER_PLACEHOLDER


def _tool_summary(response: Any, result_chars: int = 1200) -> str:
    """The tool calls of one agent turn and the start of each result, as plain text."""
    lines = []
    for msg in response.messages:
        for c in msg.contents:
            if c.type == "function_call":
                lines.append(f"- called {c.name}({c.arguments})")
            elif c.type == "function_result":
                lines.append(f"  result: {str(c.result)[:result_chars]}")
    return "\n".join(lines) or "(no tool calls)"


def _final_text(response: Any) -> str:
    """Text of the last assistant message that has text."""
    for msg in reversed(response.messages):
        if msg.role == "assistant" and msg.text:
            return msg.text
    return response.text or ""


def _contents(msg: Any, result_chars: int | None = 1000) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for c in msg.contents:
        if c.type == "text":
            parts.append({"text": c.text})
        elif c.type == "function_call":
            parts.append({"function_call": c.name, "arguments": c.arguments, "call_id": c.call_id})
        elif c.type == "function_result":
            result = str(c.result)
            parts.append({"function_result": result[:result_chars] if result_chars else result,
                          "call_id": c.call_id})
        else:
            parts.append({"type": c.type})
    return parts


def _log_messages(logger: RunLogger, agent: str, response: Any) -> None:
    """Write every model/tool message of one agent turn to the run log."""
    for msg in response.messages:
        logger.event("llm_message", agent=agent, role=str(msg.role), contents=_contents(msg))
    usage = getattr(response, "usage_details", None)
    if usage:
        logger.event("llm_usage", agent=agent, usage=dict(usage))


class ModelCallLogger(ChatMiddleware):
    """MAF chat middleware around every model call of one agent: logs the call
    live (`llm_request` before, `llm_response` / `llm_error` after, with timing
    and tokens) and, with debug_requests, dumps the full request and response."""

    def __init__(self, logger: RunLogger, agent: str):
        self.logger = logger
        self.agent = agent
        self.calls = 0

    async def process(self, context: ChatContext, call_next: Any) -> None:
        self.calls += 1
        call = self.calls
        options = dict(context.options or {})
        tools = [getattr(t, "name", str(t)) for t in options.pop("tools", None) or []]
        self.logger.event("llm_request", agent=self.agent, call=call,
                          n_messages=len(context.messages), tools=tools)
        self.logger.request_dump(
            self.agent, direction="request", call=call, tools=tools, options=options,
            messages=[{"role": str(m.role), "contents": _contents(m, None)} for m in context.messages])
        start = time.monotonic()
        try:
            await call_next()
        except Exception as e:
            self.logger.event("llm_error", agent=self.agent, call=call,
                              seconds=round(time.monotonic() - start, 2), error=repr(e))
            raise
        seconds = round(time.monotonic() - start, 2)
        response = context.result
        messages = list(getattr(response, "messages", None) or [])
        calls = [c.name for m in messages for c in m.contents if c.type == "function_call"]
        text = "\n".join(m.text for m in messages if m.text)
        usage = getattr(response, "usage_details", None)
        self.logger.event("llm_response", agent=self.agent, call=call, seconds=seconds,
                          usage=dict(usage) if usage else None, function_calls=calls, text=text)
        self.logger.request_dump(
            self.agent, direction="response", call=call, seconds=seconds,
            messages=[{"role": str(m.role), "contents": _contents(m, None)} for m in messages])


def make_runner(settings: Settings) -> AgentRunner:
    if settings.runner == "lehmus":
        return LehmusAgentRunner(settings)
    if settings.runner == "heuristic":
        return HeuristicRunner()
    raise ValueError(f"Unknown AGENT_RUNNER {settings.runner!r} (use 'lehmus' or 'heuristic')")


# =========================================================================== #
# Workflow
# =========================================================================== #
@dataclass
class DigestState:
    """The message passed along the workflow edges."""
    user_request: str
    today: str
    round: int = 0
    feedback: str = ""
    collector: CollectorOutput | None = None
    new_refs: list[str] = field(default_factory=list)
    assessments: dict[str, ArticleAssessment] = field(default_factory=dict)
    stop_reason: str = ""          # set when the loop is finished (by the analyst)


@dataclass
class RunDeps:
    """Per-run objects shared by the executors."""
    settings: Settings
    runner: AgentRunner
    toolbox: NewsToolbox
    logger: RunLogger


class _AgentStep(Executor):
    def __init__(self, id: str, deps: RunDeps):
        super().__init__(id=id)
        self.deps = deps

    async def call_agent(self, spec: AgentSpec, message: str, tools: list[Callable[..., Any]],
                         context: dict[str, Any]) -> Any:
        log, toolbox = self.deps.logger, self.deps.toolbox
        log.event("agent_input", agent=spec.name, message=message,
                  tools=[t.__name__ for t in tools])
        toolbox.current_agent = spec.name
        try:
            output = await self.deps.runner.run(spec, message, tools, log, context=context)
        except Exception as e:
            log.event("agent_error", agent=spec.name, error=repr(e))
            raise
        finally:
            toolbox.current_agent = None
        if not isinstance(output, spec.output_model):
            output = spec.output_model.model_validate(output)
        log.event("agent_output", agent=spec.name, output=output.model_dump())
        return output

    def accepted(self, state: DigestState) -> list[dict[str, Any]]:
        out = []
        for ref, a in sorted(state.assessments.items(), key=lambda kv: -kv[1].score):
            if a.score >= self.deps.settings.min_score:
                art = self.deps.toolbox.article(ref)
                out.append({"ref": ref, "title": art.title if art else "?", "score": a.score})
        return out


class CollectorExecutor(_AgentStep):
    @handler
    async def collect(self, state: DigestState, ctx: WorkflowContext[DigestState]) -> None:
        state = copy.deepcopy(state)
        s, toolbox = self.deps.settings, self.deps.toolbox
        state.round += 1
        self.deps.logger.event("round_start", round=state.round)
        toolbox.new_round()

        msg = collector_message(state.user_request, state.today, state.round, s.max_rounds,
                                state.feedback, toolbox.queries, self.accepted(state))
        context = {"user_request": state.user_request, "round": state.round,
                   "feedback": state.feedback, "previous_queries": list(toolbox.queries),
                   "today": state.today}
        try:
            output = await self.call_agent(COLLECTOR, msg, toolbox.collector_tools(), context)
        except AgentOutputError as e:
            # the searches are done and recorded by the tool; only the description is
            # missing. Fall back to the previous round's description or the request itself.
            output = None
            self.deps.logger.event("warning", agent="collector",
                                   message=f"no usable collector answer ({e}); using a fallback")
        state.collector = _usable_collector_output(output, state.collector, state.user_request,
                                                   self.deps.logger)
        # candidates = what the tool really returned, not what the agent claims
        state.new_refs = [r for r in toolbox.found_this_round
                          if r not in state.assessments][: s.max_candidates_per_round]
        await ctx.send_message(state)


def _usable_collector_output(output: CollectorOutput | None, previous: CollectorOutput | None,
                             user_request: str, log: RunLogger) -> CollectorOutput:
    """The analyst needs a topic and focus terms; never pass on an empty answer."""
    if output is not None and output.focus_terms:
        return output
    if previous is not None:
        fallback = previous
    else:
        fallback = CollectorOutput(interpreted_topic=user_request,
                                   focus_terms=extract_keywords(user_request))
    if output is not None:
        log.event("warning", agent="collector",
                  message="collector answer had no focus terms; using a fallback")
    log.event("agent_output", agent="collector", output=fallback.model_dump(), fallback=True)
    return fallback


class AnalystExecutor(_AgentStep):
    """Scores the new candidates. The Analyst agent alone decides whether the loop
    ends (`sufficient`): the code passes on the facts it needs (the goal, the
    accepted articles, the collector's report, whether searching is still
    possible) but does not count scores or stop the loop itself. The one
    exception is a guardrail ceiling that only an agent ignoring "no more
    searching is possible" can reach."""

    @handler
    async def analyse(self, state: DigestState, ctx: WorkflowContext[DigestState]) -> None:
        state = copy.deepcopy(state)
        s, toolbox, log = self.deps.settings, self.deps.toolbox, self.deps.logger
        assert state.collector is not None

        candidates = [toolbox.candidate_view(r, state.collector.focus_terms)
                      for r in state.new_refs]
        search_status = toolbox.search_status()
        msg = analyst_message(state.user_request, state.today, state.collector, candidates,
                              self.accepted(state), state.round, s.max_rounds,
                              s.target_articles, s.min_score, search_status)
        verdict: AnalystOutput = await self.call_agent(
            ANALYST, msg, toolbox.analyst_tools(),
            context={"user_request": state.user_request, "round": state.round,
                     "candidates": candidates, "focus_terms": state.collector.focus_terms,
                     "target": s.target_articles, "min_score": s.min_score,
                     "accepted": len(self.accepted(state)), "search_status": search_status})

        for a in verdict.assessments:
            ref = a.article_ref.strip().lower()
            if ref in state.new_refs:
                state.assessments[ref] = a.model_copy(update={"article_ref": ref})
            else:
                log.event("warning", agent="analyst",
                          message=f"assessment for unknown/old ref {a.article_ref!r} ignored")
        unscored = [r for r in state.new_refs if r not in state.assessments]
        if unscored:
            log.event("warning", agent="analyst", message="candidates left unscored",
                      refs=unscored)

        good = sum(1 for a in state.assessments.values() if a.score >= s.min_score)
        log.event("round_end", round=state.round, new_candidates=len(state.new_refs),
                  good_articles=good, analyst_sufficient=verdict.sufficient,
                  search_status=search_status)
        if verdict.sufficient:
            state.stop_reason = "analyst_sufficient"
        elif state.round >= s.max_rounds + GUARDRAIL_EXTRA_ROUNDS:
            # the analyst kept asking for searches that the tool can no longer make
            state.stop_reason = "guardrail_round_ceiling"
            log.event("warning", agent="analyst",
                      message=f"guardrail: {state.round} rounds without the analyst ending the "
                              "loop although searching is no longer possible; stopping")
        state.feedback = verdict.feedback_for_collector
        await ctx.send_message(state)


class ReporterExecutor(_AgentStep):
    @handler
    async def report(self, state: DigestState, ctx: WorkflowContext[Never, DigestResult]) -> None:
        s, toolbox, log = self.deps.settings, self.deps.toolbox, self.deps.logger
        selected = select_articles(toolbox, state.assessments, s.target_articles, s.min_score)
        log.event("selection", refs=selected, stop_reason=state.stop_reason,
                  scores={r: state.assessments[r].score for r in selected})

        report: ReporterOutput | None = None
        if selected and state.collector is not None:
            articles = reporter_articles(toolbox, selected, state.assessments)
            msg = reporter_message(state.user_request, state.today,
                                   state.collector.interpreted_topic, articles)
            report = await self.call_agent(REPORTER, msg, [],
                                           context={"user_request": state.user_request,
                                                    "articles": articles})

        markdown = render_markdown(state.user_request, report, selected, toolbox,
                                   state.assessments, state.stop_reason, state.round,
                                   search_problem=toolbox.blocked or "")
        await ctx.yield_output(DigestResult(
            run_id=log.run_id, user_request=state.user_request, rounds=state.round,
            stop_reason=state.stop_reason, selected_refs=selected,
            assessments=dict(state.assessments), report=report, markdown=markdown,
            queries=list(toolbox.queries), log_path=log.path,
            search_problem=toolbox.blocked or ""))


def build_workflow(deps: RunDeps):
    collector = CollectorExecutor("collector", deps)
    analyst = AnalystExecutor("analyst", deps)
    reporter = ReporterExecutor("reporter", deps)
    return (
        WorkflowBuilder(name="news-digest", start_executor=collector,
                        max_iterations=(deps.settings.max_rounds + GUARDRAIL_EXTRA_ROUNDS) * 2 + 4)
        .add_edge(collector, analyst)
        .add_edge(analyst, collector, condition=lambda st: not st.stop_reason)
        .add_edge(analyst, reporter, condition=lambda st: bool(st.stop_reason))
        .build()
    )


# =========================================================================== #
# Entry point
# =========================================================================== #
async def run_digest(user_request: str, settings: Settings, *, runner: AgentRunner | None = None,
                     storage: Storage | None = None, provider: NewsProvider | None = None,
                     today: str | None = None, save: bool = True) -> DigestResult:
    """Run the whole multi-agent workflow for one request."""
    storage = storage or Storage(settings.db_path)
    provider = provider or make_provider(settings)
    runner = runner or make_runner(settings)
    run_id = new_run_id()

    with RunLogger(settings.log_dir, run_id, debug_requests=settings.debug_requests) as log:
        log.event("run_start", user_request=user_request, mode=settings.news_mode,
                  provider=provider.name, runner=type(runner).__name__,
                  model=settings.llm_model if isinstance(runner, LehmusAgentRunner) else None,
                  settings={"max_rounds": settings.max_rounds,
                            "target_articles": settings.target_articles,
                            "min_score": settings.min_score})
        toolbox = NewsToolbox(settings, storage, provider, log, run_id)
        workflow = build_workflow(RunDeps(settings, runner, toolbox, log))
        state = DigestState(user_request=user_request, today=today or date.today().isoformat())
        try:
            events = await workflow.run(state)
        except Exception as e:
            log.event("run_end", error=repr(e))
            raise
        outputs = [o for o in events.get_outputs() if isinstance(o, DigestResult)]
        if not outputs:
            failures = [repr(getattr(ev, "data", ev)) for ev in events
                        if "fail" in str(getattr(ev, "type", "")) or "error" in str(getattr(ev, "type", ""))]
            log.event("run_end", error="workflow produced no output", details=failures)
            raise RuntimeError(f"Workflow produced no output. {' '.join(failures)[:1000]}")

        result = outputs[-1]
        if save:
            result.report_path = save_result(result, toolbox, settings.results_dir)
        log.event("run_end", rounds=result.rounds, stop_reason=result.stop_reason,
                  selected=result.selected_refs, report_path=result.report_path)
        return result


def run_digest_sync(user_request: str, settings: Settings, **kwargs: Any) -> DigestResult:
    import asyncio
    return asyncio.run(run_digest(user_request, settings, **kwargs))


__all__ = ["LehmusAgentRunner", "make_runner", "build_workflow", "run_digest", "run_digest_sync",
           "DigestState", "DigestResult"]
