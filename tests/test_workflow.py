"""Workflow tests. No network: either the heuristic runner, a scripted runner,
or the real MAF agents (LehmusAgentRunner) on a fake chat client."""

import asyncio
import json
import re

import pytest
from agent_framework import (BaseChatClient, ChatMiddlewareLayer, ChatResponse, Content,
                             FunctionInvocationLayer, Message)

from news_digest.agents import LehmusAgentRunner, run_digest
from news_digest.models import (AnalystOutput, ArticleAssessment, CollectorOutput, ReporterOutput,
                                ReportItem)
from news_digest.runners import HeuristicRunner
from news_digest.specs import ALL_AGENTS, COLLECTOR, parse_structured_output
from news_digest.providers.base import ProviderError
from news_digest.run_log import RunLogger

from conftest import FakeNewsApi


def events(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def run(coro):
    return asyncio.run(coro)


def test_prompts_exist_and_nonempty():
    for spec in ALL_AGENTS:
        assert len(spec.instructions) > 200, spec.name


# --------------------------------------------------------------------------- #
# heuristic runner: whole workflow offline
# --------------------------------------------------------------------------- #
def test_workflow_end_to_end_heuristic(settings, loaded_storage, fake_provider):
    result = run(run_digest("How are Voltara Motors shares doing?", settings,
                            runner=HeuristicRunner(), storage=loaded_storage,
                            provider=fake_provider, today="2026-12-16"))
    assert result.report is not None
    assert len(result.selected_refs) == settings.target_articles
    assert result.rounds == 2                      # round 1 not enough -> feedback loop
    assert result.stop_reason == "analyst_sufficient"           # the agent ended the loop
    assert fake_provider.calls == []
    assert result.report_path.exists()
    assert "https://businessreview.example/" in result.markdown      # URLs from storage

    evs = events(result.log_path)
    kinds = [e["event"] for e in evs]
    assert kinds[0] == "run_start" and kinds[-1] == "run_end"
    assert {e["agent"] for e in evs if e["event"] == "agent_output"} == {"collector", "analyst",
                                                                          "reporter"}
    assert any(e["event"] == "tool_call" and e["agent"] == "collector" for e in evs)
    round2_input = [e for e in evs if e["event"] == "agent_input" and e["agent"] == "collector"][1]
    assert "Feedback from the analyst" in round2_input["message"]


# --------------------------------------------------------------------------- #
# scripted runner: guard rails of the workflow
# --------------------------------------------------------------------------- #
class ScriptedRunner:
    def __init__(self, analyst_outputs):
        self.analyst_outputs = list(analyst_outputs)

    async def run(self, spec, message, tools, logger, context=None):
        if spec.name == "collector":
            tools[0](query=(["Voltara", "Voltara AND Motors", "Kestria"] + ["Port Aldin"] * 9)[context["round"] - 1])
            return CollectorOutput(interpreted_topic="t", focus_terms=["Voltara"])
        if spec.name == "analyst":
            return self.analyst_outputs.pop(0)(context)
        return ReporterOutput(headline="h", overview="o", items=[
            ReportItem(article_ref=a["ref"], summary="s") for a in context["articles"]])


def test_hallucinated_refs_ignored_and_guardrail_ceiling(settings, loaded_storage, fake_provider):
    """An analyst that never ends the loop: after the last search round the tool
    refuses searches (round_limit_reached), and the guardrail ceiling ends the run."""
    def analyst(ctx):
        real = [ArticleAssessment(article_ref=ctx["candidates"][0]["ref"], score=9, reason="ok")
                ] if ctx["candidates"] else []
        return AnalystOutput(assessments=[
            ArticleAssessment(article_ref="a99", score=10, reason="invented"), *real,
        ], sufficient=False, feedback_for_collector="more")

    from news_digest.agents import GUARDRAIL_EXTRA_ROUNDS
    ceiling = settings.max_rounds + GUARDRAIL_EXTRA_ROUNDS
    result = run(run_digest("Voltara", settings, runner=ScriptedRunner([analyst] * ceiling),
                            storage=loaded_storage, provider=fake_provider))
    assert "a99" not in result.assessments
    # one real article scored per search round; no searches after the last search round
    assert len(result.selected_refs) == settings.max_rounds
    assert all(result.assessments[r].score == 9 for r in result.selected_refs)
    assert result.rounds == ceiling and result.stop_reason == "guardrail_round_ceiling"
    evs = events(result.log_path)
    assert any("a99" in w["message"] for w in evs if w["event"] == "warning")
    assert any(e["event"] == "tool_result" and e.get("error_type") == "round_limit_reached"
               for e in evs)


def test_analyst_sufficient_stops_loop(settings, loaded_storage, fake_provider):
    def analyst(ctx):
        return AnalystOutput(assessments=[
            ArticleAssessment(article_ref=c["ref"], score=5, reason="meh") for c in ctx["candidates"]
        ], sufficient=True)

    result = run(run_digest("Voltara", settings, runner=ScriptedRunner([analyst]),
                            storage=loaded_storage, provider=fake_provider))
    assert result.rounds == 1 and result.stop_reason == "analyst_sufficient"
    assert 0 < len(result.selected_refs) <= settings.target_articles


def test_parse_structured_output_tolerates_fences():
    text = 'Sure!\n```json\n{"interpreted_topic": "x", "focus_terms": ["a"]}\n```\nDone.'
    assert parse_structured_output(text, CollectorOutput).focus_terms == ["a"]
    with pytest.raises(Exception):
        parse_structured_output("no json here", CollectorOutput)


# --------------------------------------------------------------------------- #
# real MAF agents on a fake model
# --------------------------------------------------------------------------- #
class FakeModel(FunctionInvocationLayer, ChatMiddlewareLayer, BaseChatClient):
    """Pretends to be Lehmus. Decides what to answer from the agent's instructions."""

    def __init__(self, collector_prose: bool | str = False, collector_loops: bool = False):
        super().__init__()
        self.requests: list[dict] = []
        self.collector_prose = collector_prose
        self.collector_loops = collector_loops     # never stops searching (seen on Lehmus)
        self.n = 0

    async def _inner_get_response(self, *, messages, stream, options, **kwargs):
        instructions = options.get("instructions", "")
        self.requests.append({"instructions": instructions[:40], "options": sorted(options),
                              "n_messages": len(messages)})
        last = messages[-1]
        got_result = any(c.type == "function_result" for c in last.contents)
        user_text = "\n".join(m.text for m in messages if m.role == "user")

        def reply(text):
            return ChatResponse(messages=[Message(role="assistant", contents=[text])])

        if "Convert the given answer" in instructions:
            return reply('{"interpreted_topic": "Voltara shares", "focus_terms": ["Voltara", "shares"]}')
        if "**Collector**" in instructions and self.collector_loops:
            if options.get("tool_choice") == "none":           # MAF's forced last call
                return ChatResponse(messages=[Message(role="assistant", contents=[])])
            if options.get("tools"):
                self.n += 1
                return ChatResponse(messages=[Message(role="assistant", contents=[
                    Content.from_function_call(call_id=f"c{self.n}", name="search_news",
                                               arguments={"query": f"Voltara AND shares {self.n % 2}"})])])
            assert "Do not call any tool" in user_text and "search_news(" in user_text
            return reply('{"interpreted_topic": "Voltara share price", "focus_terms": ["Voltara"]}')
        if "**Collector**" in instructions:
            if "Do not call any tool" in user_text:          # the runner's final-answer call
                assert "response_format" in options and not options.get("tools")
                return reply('{"interpreted_topic": "Voltara share price", "focus_terms": '
                             '["Voltara", "shares"]}')
            if not got_result:
                return ChatResponse(messages=[Message(role="assistant", contents=[
                    Content.from_function_call(call_id="c1", name="search_news",
                                               arguments={"query": "Voltara AND shares"})])])
            if not self.collector_prose:                    # normal path: submit via tool
                return ChatResponse(messages=[Message(role="assistant", contents=[
                    "I have enough articles.",
                    Content.from_function_call(call_id="s1", name="submit_search_report", arguments={
                        "interpreted_topic": "Voltara share price",
                        "focus_terms": ["Voltara", "shares"], "grading_criteria": []})])])
            if self.collector_prose == "json_text":
                return reply('Done.\n```json\n{"interpreted_topic": "Voltara share price", '
                             '"focus_terms": ["Voltara", "shares"], "grading_criteria": []}\n```')
            if self.collector_prose == "broken":
                return reply('Done: {"interpreted_topic": "x", focus_terms: [}')
            if self.collector_prose == "empty":
                return ChatResponse(messages=[Message(role="assistant", contents=[])])
            return reply("I have enough on-topic material. Here is my answer.")
        if "**Analyst**" in instructions:
            new_part = user_text.split("New candidate articles", 1)[1]
            refs = sorted(set(re.findall(r'"ref": "(a\d+)"', new_part)))
            return reply(json.dumps({"assessments": [
                {"article_ref": r, "score": 9, "reason": "about Voltara shares"} for r in refs],
                "sufficient": True, "feedback_for_collector": ""}))
        if "**Reporter**" in instructions:
            assert "response_format" in options          # reporter: no tools -> schema
            refs = re.findall(r'"ref": "(a\d+)"', user_text)
            return reply(json.dumps({"headline": "Voltara shares", "overview": "Mixed.", "items": [
                {"article_ref": r, "summary": "Summary.", "why_it_matters": "Because."}
                for r in refs]}))
        raise AssertionError(f"unexpected agent: {instructions[:80]}")


def test_workflow_with_maf_agents(settings, loaded_storage, fake_provider):
    model = FakeModel()
    runner = LehmusAgentRunner(settings, client=model)
    result = run(run_digest("How are Voltara Motors shares doing?", settings, runner=runner,
                            storage=loaded_storage, provider=fake_provider))
    assert result.stop_reason == "analyst_sufficient" and result.rounds == 1
    assert result.report is not None and result.report.headline == "Voltara shares"
    assert len(result.selected_refs) == 4          # "Voltara AND shares" matches 4 articles
    cfg = runner.client.function_invocation_configuration
    assert cfg["max_function_calls"] == settings.max_searches_per_round + 3
    assert cfg["allow_concurrent_invocation"] is False
    # every request is stateless (store=False) and the tool agents get no response_format
    assert all("store" in r["options"] for r in model.requests)
    collector_reqs = [r for r in model.requests if "**Collector**" in r["instructions"]]
    assert collector_reqs and all("response_format" not in r["options"] for r in collector_reqs)
    # the analyst has no tools now (snippets only), so it gets the JSON schema directly
    analyst_reqs = [r for r in model.requests if "**Analyst**" in r["instructions"]]
    assert analyst_reqs and all("response_format" in r["options"] for r in analyst_reqs)

    evs = events(result.log_path)
    calls = [e for e in evs if e["event"] == "llm_message" and e["agent"] == "collector"]
    assert any(p.get("function_call") == "search_news" for e in calls for p in e["contents"])
    assert any(e["event"] == "tool_call" and e["tool"] == "search_news" for e in evs)


@pytest.mark.parametrize("mode,warning", [
    ("broken", "reformatting"),            # broken JSON -> formatter fixes the syntax
    (True, "answer had no JSON"),          # prose only (Lehmus 2026-12-17) -> final-answer call
    ("json_text", "did not call submit_search_report"),   # JSON as text still accepted
    ("empty", "no final answer"),          # empty answer -> final-answer call
])
def test_unusable_collector_answer_is_recovered(settings, loaded_storage, fake_provider, tmp_path,
                                                mode, warning):
    from news_digest.tools import NewsToolbox
    runner = LehmusAgentRunner(settings, client=FakeModel(collector_prose=mode))
    log = RunLogger(tmp_path / "logs", "t")
    toolbox = NewsToolbox(settings, loaded_storage, fake_provider, log)
    out = run(runner.run(COLLECTOR, "Today's date: 2026-12-16\n\nUser request:\nVoltara shares",
                         toolbox.collector_tools(), log))
    log.close()
    assert out.focus_terms == ["Voltara", "shares"]
    assert any(e["event"] == "warning" and warning in e["message"] for e in events(log.path))


def test_readable_live_log(settings, loaded_storage, fake_provider):
    settings.debug_requests = True
    runner = LehmusAgentRunner(settings, client=FakeModel())
    result = run(run_digest("How are Voltara Motors shares doing?", settings, runner=runner,
                            storage=loaded_storage, provider=fake_provider))
    readable = result.log_path.with_suffix(".log").read_text(encoding="utf-8")
    for expected in ("[user] How are Voltara Motors shares doing?", "--- round 1 ---",
                     "[collector] model call 1: ", "tools: search_news",
                     "[collector] model answered in", "calls search_news",
                     '[collector] -> search_news({"query": "Voltara AND shares"',
                     "[collector] <- search_news: local, 4 hits, 4 returned",
                     "[collector] topic: Voltara share price", "[analyst] scores, best first (4 articles):",
                     " a01  9  about Voltara shares",
                     "[workflow] loop stopped: analyst_sufficient", "[reporter] digest: Voltara shares",
                     "=== run finished: 1 round(s)"):
        assert expected in readable, expected
    latest = settings.log_dir / "latest.log"
    assert latest.is_symlink() and latest.resolve() == result.log_path.with_suffix(".log").resolve()

    dumps = [json.loads(line) for line in
             result.log_path.with_suffix(".requests.jsonl").read_text().splitlines()]
    first = dumps[0]
    assert first["direction"] == "request"
    assert first["tools"] == ["search_news", "submit_search_report"]
    assert any("Voltara" in str(m) for m in first["messages"])
    assert {d["direction"] for d in dumps} == {"request", "response"}


def test_no_request_dump_by_default(settings, loaded_storage, fake_provider):
    runner = LehmusAgentRunner(settings, client=FakeModel())
    result = run(run_digest("Voltara", settings, runner=runner, storage=loaded_storage,
                            provider=fake_provider))
    assert not result.log_path.with_suffix(".requests.jsonl").exists()


def test_no_answer_placeholder_matches_framework():
    from agent_framework import _tools
    from news_digest.agents import NO_ANSWER_PLACEHOLDER
    assert NO_ANSWER_PLACEHOLDER == _tools._FUNCTION_INVOCATION_LIMIT_FALLBACK_TEXT


def test_looping_collector_gets_a_final_answer_call(settings, loaded_storage, fake_provider):
    """Lehmus run 2026-12-17: the collector repeated free (cached) searches until MAF's call
    limit, the forced last call came back empty and the placeholder text was 'reformatted'
    into an invented answer. Now: repeats are refused and count, and an empty answer gets
    one extra call without tools."""
    model = FakeModel(collector_loops=True)
    runner = LehmusAgentRunner(settings, client=model)
    result = run(run_digest("How are Voltara Motors shares doing?", settings, runner=runner,
                            storage=loaded_storage, provider=fake_provider))
    evs = events(result.log_path)
    searches = [e for e in evs if e["event"] == "tool_result" and e["agent"] == "collector"
                and e.get("round", 1)]
    assert any("same search" in (e.get("error") or "") for e in searches)
    # the tool keeps refusing (no API calls); MAF's call limit ends the turn, the forced last
    # call comes back empty and the runner asks once more without tools
    assert any(e.get("error_type") == "search_limit_reached" for e in searches)
    assert any(e["event"] == "warning" and "no final answer" in e["message"] for e in evs)
    assert model.n <= settings.max_searches_per_round + 3
    outputs = [e for e in evs if e["event"] == "agent_output" and e["agent"] == "collector"]
    assert outputs[0]["output"]["interpreted_topic"] == "Voltara share price"
    assert not any(e["agent"] == "collector-formatter" for e in evs if e.get("agent"))
    assert result.report is not None


def test_collector_fallback_without_focus_terms(settings, loaded_storage, fake_provider):
    from news_digest.agents import _usable_collector_output
    log = RunLogger(settings.log_dir, "t")
    empty = CollectorOutput(interpreted_topic="error", focus_terms=[])
    out = _usable_collector_output(empty, None, "How are Voltara Motors shares doing?", log)
    assert "Voltara" in out.focus_terms
    prev = CollectorOutput(interpreted_topic="prev", focus_terms=["x"])
    assert _usable_collector_output(None, prev, "q", log) is prev
    log.close()


class FailingAfter(FakeNewsApi):
    """Answers the first `ok` searches, then fails like an unreachable endpoint."""

    def __init__(self, raw, ok: int):
        super().__init__(raw)
        self.ok = ok

    def search(self, params):
        if len(self.calls) >= self.ok:
            self.calls.append(params)
            raise ProviderError("NewsAPI cannot be reached: timed out", None, "u",
                                code="unreachable", fatal=True)
        return super().search(params)


class TwoSearchRunner(ScriptedRunner):
    """Collector makes two different searches per round; analyst scores everything 5."""

    def __init__(self):
        super().__init__([])
        self.collector_rounds = 0

    async def run(self, spec, message, tools, logger, context=None):
        if spec.name == "collector":
            self.collector_rounds += 1
            r = context["round"]
            tools[0](query=f"Voltara AND round{r}a OR Voltara")
            tools[0](query=f"Kestria AND round{r}b OR Kestria")
            return CollectorOutput(interpreted_topic="t", focus_terms=["Voltara"])
        if spec.name == "analyst":
            # follows the prompt rule: searching no longer possible -> end the loop
            self.saw_status = context["search_status"]
            return AnalystOutput(assessments=[ArticleAssessment(
                article_ref=c["ref"], score=8, reason="ok") for c in context["candidates"]],
                sufficient="no longer possible" in context["search_status"],
                feedback_for_collector="more")
        return await super().run(spec, message, tools, logger, context)


def test_news_source_failure_stops_searching_but_reports(settings, loaded_storage, sample_raw):
    settings.news_mode = "live"
    settings.cache_ttl_hours = 0
    provider = FailingAfter(sample_raw, ok=1)            # 1st search works, 2nd fails
    runner = TwoSearchRunner()
    result = run(run_digest("Voltara", settings, runner=runner, storage=loaded_storage,
                            provider=provider))
    assert runner.collector_rounds == 1                  # the analyst ended the loop
    assert "news API cannot be used" in runner.saw_status
    assert result.stop_reason == "analyst_sufficient"
    assert len(provider.calls) == 2                      # nothing sent after the failure
    assert result.selected_refs                          # articles of the 1st search reported
    assert "cannot be reached" in result.search_problem
    assert "stopped working during the run" in result.markdown
    evs = events(result.log_path)
    assert any(e.get("error_type") == "news_source_unavailable" for e in evs)
    assert not any(e["event"] == "agent_error" for e in evs)


def test_news_source_failure_reaches_maf_agents_as_tool_error(settings, loaded_storage,
                                                               sample_raw):
    settings.news_mode = "live"
    model = FakeModel()
    runner = LehmusAgentRunner(settings, client=model)
    provider = FailingAfter(sample_raw, ok=0)
    result = run(run_digest("How are Voltara Motors shares doing?", settings, runner=runner,
                            storage=loaded_storage, provider=provider))
    evs = events(result.log_path)
    # the collector got the explained error as a tool result and answered normally
    result_msgs = [p for e in evs if e["event"] == "llm_message" and e["agent"] == "collector"
                   for p in e["contents"] if "function_result" in p]
    assert result_msgs and "news_source_unavailable" in result_msgs[0]["function_result"]
    assert result.stop_reason == "analyst_sufficient"     # the (fake) analyst ended the loop
    assert len(provider.calls) == 1
    assert result.search_problem and result.report is None


def test_collector_answer_via_submit_tool_ends_turn(settings, loaded_storage, fake_provider):
    model = FakeModel()
    runner = LehmusAgentRunner(settings, client=model)
    result = run(run_digest("How are Voltara Motors shares doing?", settings, runner=runner,
                            storage=loaded_storage, provider=fake_provider))
    collector_calls = [r for r in model.requests if "**Collector**" in r["instructions"]]
    assert len(collector_calls) == 2          # search, then submit: no model call after submit
    evs = events(result.log_path)
    assert any(e["event"] == "tool_call" and e["tool"] == "submit_search_report" for e in evs)
    out = [e for e in evs if e["event"] == "agent_output" and e["agent"] == "collector"][0]
    assert out["output"]["focus_terms"] == ["Voltara", "shares"]
    assert not any(e["event"] == "warning" and e["agent"] == "collector" for e in evs)


def test_search_result_shows_budget_and_next_step(settings, loaded_storage, fake_provider, tmp_path):
    from news_digest.tools import NewsToolbox
    settings.max_searches_per_round = 2
    log = RunLogger(tmp_path / "logs", "t")
    tb = NewsToolbox(settings, loaded_storage, fake_provider, log)
    first = tb.search_news("Voltara")
    assert first["searches_left_this_round"] == 1 and "submit_search_report" in first["next_step"]
    second = tb.search_news("Kestria")
    assert second["searches_left_this_round"] == 0 and "No searches left" in second["next_step"]
    bad = tb.submit_search_report("", [])
    assert bad["error_type"] == "invalid_arguments"
    assert tb.submit_search_report("topic", ["x"]) == {"status": "received"}
    log.close()
