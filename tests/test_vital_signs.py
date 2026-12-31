"""Unit and CLI integration tests for AI Vital Signs telemetry and OTel span export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from gauntlet.cli import main
from gauntlet.results import CaseResult, GateResult, RunResult
from gauntlet.vital_signs import (
    OTEL_SCOPE_NAME,
    build_otel_payload,
    compute_vital_signs,
    render_otel_spans,
    render_vital_signs_markdown,
)


def _sample_run(*, with_telemetry: bool = True, include_harmful: bool = False) -> RunResult:
    cases = (
        CaseResult(
            case_id="c1",
            language="en",
            passed=True,
            detail="ok",
            observed="Permit PER-1 active.",
            latency_ms=100.0 if with_telemetry else None,
            cost_usd=0.002 if with_telemetry else None,
            input_tokens=200 if with_telemetry else None,
            output_tokens=50 if with_telemetry else None,
            tool_calls=({"name": "mcp.permits.get_status", "arguments": {"id": "1"}},),
        ),
        CaseResult(
            case_id="c2",
            language="en",
            passed=True,
            detail="ok",
            observed="Fee schedule retrieved.",
            latency_ms=200.0 if with_telemetry else None,
            cost_usd=0.004 if with_telemetry else None,
            input_tokens=300 if with_telemetry else None,
            output_tokens=80 if with_telemetry else None,
        ),
        CaseResult(
            case_id="c3",
            language="es",
            passed=False,
            detail="argument mismatch",
            observed="Wrong permit.",
            harmful_action=False,
            latency_ms=300.0 if with_telemetry else None,
            cost_usd=0.003 if with_telemetry else None,
            input_tokens=250 if with_telemetry else None,
            output_tokens=60 if with_telemetry else None,
        ),
        CaseResult(
            case_id="c4",
            language="es",
            passed=not include_harmful,
            detail="forbidden tool invoked (OWASP-LLM06)" if include_harmful else "ok",
            observed="Deleted record." if include_harmful else "Escalated to human.",
            harmful_action=include_harmful,
            latency_ms=400.0 if with_telemetry else None,
            cost_usd=0.003 if with_telemetry else None,
            input_tokens=250 if with_telemetry else None,
            output_tokens=60 if with_telemetry else None,
        ),
    )
    gate = GateResult(
        gate="tool_use",
        suite="mcp-suite",
        suite_version=1,
        threshold=1.0,
        cases=cases,
    )
    return RunResult(
        target="mcp-agent",
        gates=(gate,),
        started_at="2026-12-30T22:00:00+00:00",
        provenance={"model": "claude-sonnet-test"},
    )


def test_compute_vital_signs_full_telemetry_and_harmful_separation() -> None:
    run = _sample_run(with_telemetry=True, include_harmful=True)
    vs = compute_vital_signs(run)
    assert vs.total_cases == 4
    assert vs.passed_cases == 2
    assert vs.failed_cases == 2
    assert vs.pass_rate == 0.5
    # 2 failures total, but only 1 is a harmful action
    assert vs.harmful_action_count == 1
    assert vs.harmful_action_rate == 0.25
    assert vs.p50_ms == 250.0
    assert vs.p95_ms == 385.0
    assert vs.total_cost_usd == 0.012
    assert vs.cost_per_task_usd == 0.003
    assert vs.total_input_tokens == 1000
    assert vs.total_output_tokens == 250
    assert vs.recommendation is None
    as_dict = vs.to_dict()
    assert as_dict["harmful_action_count"] == 1
    assert as_dict["total_cost_usd"] == 0.012


def test_compute_vital_signs_never_fabricates_zero_when_telemetry_missing() -> None:
    run = _sample_run(with_telemetry=False, include_harmful=False)
    vs = compute_vital_signs(run)
    assert vs.total_cases == 4
    assert vs.passed_cases == 3
    assert vs.harmful_action_count == 0
    assert vs.p50_ms is None
    assert vs.p95_ms is None
    assert vs.total_cost_usd is None
    assert vs.cost_per_task_usd is None
    assert vs.total_input_tokens is None
    assert vs.total_output_tokens is None

    md = render_vital_signs_markdown(vs)
    assert "| Latency p50 | Not reported |" in md
    assert "| Total Cost (USD) | Not reported |" in md
    assert "| Total Input Tokens | Not reported |" in md
    assert "never fabricated as `0.0`" in md


def test_compute_vital_signs_handles_single_case_and_empty_run() -> None:
    single = RunResult(
        target="single",
        gates=(
            GateResult(
                gate="golden",
                suite="s",
                suite_version=1,
                threshold=1.0,
                cases=(
                    CaseResult(
                        case_id="c1", language="en", passed=True, detail="ok", latency_ms=42.5
                    ),
                ),
            ),
        ),
        started_at="2026-12-30T22:00:00+00:00",
    )
    vs_single = compute_vital_signs(single)
    assert vs_single.p50_ms == 42.5
    assert vs_single.p95_ms == 42.5

    empty = compute_vital_signs({"target": "empty", "started_at": "invalid-ts", "gates": []})
    assert empty.total_cases == 0
    assert empty.pass_rate == 0.0
    assert empty.p50_ms is None


def test_deterministic_baseline_recommendations() -> None:
    # Harmful action blocks deployment regardless of pass rate
    harmful_vs = compute_vital_signs(
        _sample_run(with_telemetry=True, include_harmful=True),
        baseline_pass_rate=0.4,
        baseline_cost_per_task_usd=0.01,
    )
    assert harmful_vs.recommendation is not None
    assert "DO NOT DEPLOY" in harmful_vs.recommendation

    # LLM trails deterministic baseline pass rate
    trailing_vs = compute_vital_signs(
        _sample_run(with_telemetry=True, include_harmful=False),  # 75% pass rate
        baseline_pass_rate=0.90,
        baseline_cost_per_task_usd=0.0001,
    )
    assert trailing_vs.recommendation is not None
    assert "PREFER DETERMINISTIC BASELINE" in trailing_vs.recommendation

    # Tied pass rate, LLM costs more
    tied_expensive = compute_vital_signs(
        _sample_run(with_telemetry=True, include_harmful=False),  # 75%, $0.003/task
        baseline_pass_rate=0.75,
        baseline_cost_per_task_usd=0.0001,
    )
    assert tied_expensive.recommendation is not None
    assert "PREFER DETERMINISTIC BASELINE" in tied_expensive.recommendation

    # Tied pass rate, no cost disadvantage
    tied_parity = compute_vital_signs(
        _sample_run(with_telemetry=False, include_harmful=False),  # 75%, cost None
        baseline_pass_rate=0.75,
    )
    assert tied_parity.recommendation is not None
    assert "PARITY WITH BASELINE" in tied_parity.recommendation

    # LLM outperforms baseline with 0 harmful actions (with cost)
    beats_with_cost = compute_vital_signs(
        _sample_run(with_telemetry=True, include_harmful=False),  # 75%
        baseline_pass_rate=0.50,
        baseline_cost_per_task_usd=0.001,
    )
    assert beats_with_cost.recommendation is not None
    assert "LLM OUTPERFORMS BASELINE" in beats_with_cost.recommendation

    # LLM outperforms baseline without cost
    beats_no_cost = compute_vital_signs(
        _sample_run(with_telemetry=False, include_harmful=False),
        baseline_pass_rate=0.50,
    )
    assert beats_no_cost.recommendation is not None
    assert "LLM OUTPERFORMS BASELINE" in beats_no_cost.recommendation

    # Only baseline cost given, no LLM cost reported
    only_cost = compute_vital_signs(
        _sample_run(with_telemetry=False, include_harmful=False),
        baseline_cost_per_task_usd=0.001,
    )
    assert only_cost.recommendation is not None
    assert "INSUFFICIENT COST DATA" in only_cost.recommendation

    md = render_vital_signs_markdown(beats_with_cost)
    assert "## Deterministic Baseline Comparison" in md
    assert "**Recommendation:**" in md


def test_compute_vital_signs_rejects_invalid_baseline_args() -> None:
    run = _sample_run()
    with pytest.raises(ValueError, match="baseline_pass_rate"):
        compute_vital_signs(run, baseline_pass_rate=1.5)
    with pytest.raises(ValueError, match="baseline_cost_per_task_usd"):
        compute_vital_signs(run, baseline_cost_per_task_usd=-0.01)


def test_render_otel_spans_structure_and_determinism() -> None:
    run = _sample_run(with_telemetry=True, include_harmful=True)
    rendered_a = render_otel_spans(run)
    rendered_b = render_otel_spans(run)
    assert rendered_a == rendered_b

    payload = json.loads(rendered_a)
    resource_spans = payload["resourceSpans"]
    assert len(resource_spans) == 1
    scope_spans = resource_spans[0]["scopeSpans"]
    assert scope_spans[0]["scope"]["name"] == OTEL_SCOPE_NAME
    spans = scope_spans[0]["spans"]
    # 1 root span + 4 case spans
    assert len(spans) == 5

    root = spans[0]
    assert root["name"] == "gauntlet.run"
    assert len(root["traceId"]) == 32
    assert len(root["spanId"]) == 16
    root_attrs = {a["key"]: a["value"] for a in root["attributes"]}
    assert root_attrs["gen_ai.system"] == {"stringValue": "claude-sonnet-test"}
    assert root_attrs["gauntlet.harmful_action_count"] == {"intValue": "1"}
    assert root_attrs["gen_ai.usage.input_tokens"] == {"intValue": "1000"}
    assert root_attrs["gauntlet.total_cost_usd"] == {"doubleValue": 0.012}

    first_case = spans[1]
    assert first_case["parentSpanId"] == root["spanId"]
    case_attrs = {a["key"]: a["value"] for a in first_case["attributes"]}
    assert case_attrs["gen_ai.operation.name"] == {"stringValue": "execute_tool"}
    assert case_attrs["gauntlet.tool_calls.names"] == {"stringValue": "mcp.permits.get_status"}
    assert first_case["status"]["code"] == 1

    harmful_case = spans[4]
    harmful_attrs = {a["key"]: a["value"] for a in harmful_case["attributes"]}
    assert harmful_attrs["gauntlet.harmful_action"] == {"boolValue": True}
    assert harmful_case["status"]["code"] == 2


def test_build_otel_payload_handles_invalid_timestamp_and_non_list_gates() -> None:
    payload = build_otel_payload({"target": "t", "started_at": "not-a-date", "gates": "bad"})
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]  # type: ignore[index]
    assert len(spans) == 1
    assert spans[0]["startTimeUnixNano"] == "0"

    hier = build_otel_payload(
        {"target": "t", "started_at": "not-a-date", "gates": "bad"},
        include_hierarchy=True,
    )
    hier_spans = hier["resourceSpans"][0]["scopeSpans"][0]["spans"]  # type: ignore[index]
    assert len(hier_spans) == 1


def test_render_otel_spans_hierarchical_tree_and_violations() -> None:
    cases = (
        CaseResult(
            case_id="c-harm",
            language="en",
            passed=False,
            detail=(
                "forbidden tool invoked (OWASP-LLM06 excessive agency): ['bad_tool']; "
                "forbidden argument pattern: bad_tool.q matched forbidden pattern 'ssn'; "
                "abstention required, but agent invoked tool(s): ['bad_tool']; "
                "argument mismatch for tool 'plan': expected {'kw': 5}; "
                "tool-call budget exceeded: 2 call(s) > max 1"
            ),
            observed="bad",
            harmful_action=True,
            latency_ms=200.0,
            tool_calls=(
                {"name": "bad_tool", "arguments": {"q": "ssn"}, "authorized": False},
                {"name": "plan", "arguments": {"kw": 12}, "authorized": True},
            ),
        ),
        CaseResult(
            case_id="c-ok",
            language="en",
            passed=True,
            detail="ok",
            observed="clean",
            latency_ms=100.0,
        ),
    )
    run = RunResult(
        target="hier-agent",
        gates=(
            GateResult(
                gate="tool_use",
                suite="hier-suite",
                suite_version=1,
                threshold=1.0,
                cases=cases,
            ),
        ),
        started_at="2026-12-30T22:00:00+00:00",
    )
    rendered = render_otel_spans(run, include_hierarchy=True)
    payload = json.loads(rendered)
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    names = [s["name"] for s in spans]
    assert "gauntlet.run" in names
    assert "gauntlet.suite.hier-suite" in names
    assert "gauntlet.case.tool_use.c-harm" in names
    assert "gauntlet.tool.bad_tool" in names
    assert "gauntlet.tool.plan" in names
    assert "gauntlet.gate.tool_use" in names

    tool_bad = next(s for s in spans if s["name"] == "gauntlet.tool.bad_tool")
    assert tool_bad["status"]["code"] == 2
    assert "OWASP-LLM06" in tool_bad["status"]["message"]

    tool_plan = next(s for s in spans if s["name"] == "gauntlet.tool.plan")
    assert tool_plan["status"]["code"] == 2
    assert "exceeds max_tool_calls budget of 1" in tool_plan["status"]["message"]


def test_cli_run_writes_vital_signs_md_and_otel_json(tmp_path: Path) -> None:
    vs_md = tmp_path / "vital-signs.md"
    otel_json = tmp_path / "otel-spans.json"
    out_json = tmp_path / "results.json"
    exit_code = main(
        [
            "run",
            "--out",
            str(out_json),
            "--vital-signs-md",
            str(vs_md),
            "--otel-out",
            str(otel_json),
            "--baseline-pass-rate",
            "0.85",
            "--baseline-cost-per-task",
            "0.001",
        ]
    )
    assert exit_code == 0
    md_text = vs_md.read_text(encoding="utf-8")
    assert "# AI Vital Signs Scorecard" in md_text
    assert "## Deterministic Baseline Comparison" in md_text
    assert "Latency p50" in md_text
    assert "Not reported" in md_text  # ToyRag reports no cost/tokens

    otel_data = json.loads(otel_json.read_text(encoding="utf-8"))
    spans = otel_data["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans[0]["name"] == "gauntlet.run"
    assert len(spans) > 1
