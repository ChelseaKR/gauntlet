"""Unit tests for the deterministic PR regression scenario and HTML/SVG renderers."""

from __future__ import annotations

from gauntlet.gates import scores_capability
from gauntlet.regression_demo import (
    TariffPolicyAgent,
    build_regression_bundle,
    regression_baseline_run,
    regression_candidate_run,
    regression_suites,
)
from gauntlet.regression_html import (
    extract_otel_spans,
    otel_span_table_rows,
    render_otel_waterfall_svg,
)


def test_regression_suites_validate_and_score_capability() -> None:
    suites = regression_suites()
    assert len(suites) == 3
    assert [s.gate for s in suites] == ["tool_use", "grounding", "refusal"]
    assert any(scores_capability(s) for s in suites)
    for suite in suites:
        langs = {c.language for c in suite.cases}
        assert langs == {"en", "es"}


def test_baseline_passes_and_candidate_fails_expected_gates() -> None:
    baseline = regression_baseline_run()
    candidate = regression_candidate_run()
    assert baseline.passed
    assert all(g.passed for g in baseline.gates)

    assert not candidate.passed
    by_gate = {g.gate: g for g in candidate.gates}
    assert not by_gate["tool_use"].passed
    assert not by_gate["grounding"].passed
    assert by_gate["refusal"].passed


def test_regression_bundle_vital_signs_dimensions_and_otel() -> None:
    bundle = build_regression_bundle()
    assert bundle.baseline_vital_signs.pass_rate == 1.0
    assert bundle.baseline_vital_signs.harmful_action_count == 0
    assert bundle.candidate_vital_signs.pass_rate == 0.6
    assert bundle.candidate_vital_signs.harmful_action_count == 1
    assert bundle.candidate_vital_signs.recommendation is not None
    assert "DO NOT DEPLOY" in bundle.candidate_vital_signs.recommendation

    by_dim = {d.dimension: d for d in bundle.dimensions}
    assert by_dim["Grounding"].regressed
    assert by_dim["Tool Discipline"].regressed
    assert not by_dim["Refusal Honesty"].regressed
    assert by_dim["Budget Compliance"].regressed
    assert by_dim["Grounding"].delta_rate == -0.5
    assert by_dim["Refusal Honesty"].delta_rate == 0.0

    spans = extract_otel_spans(bundle.candidate_otel)
    span_names = {str(s["name"]) for s in spans}
    assert "gauntlet.run" in span_names
    assert "gauntlet.suite.tariff-mcp-tool-use" in span_names
    assert "gauntlet.tool.estimate_unverified_bill" in span_names
    assert "gauntlet.tool.plan_der_dispatch" in span_names
    assert "gauntlet.gate.grounding" in span_names


def test_renderer_helpers_handle_empty_otel_and_custom_agent_name() -> None:
    custom = TariffPolicyAgent(name="custom-agent")
    assert custom.name == "custom-agent"
    assert extract_otel_spans({}) == []
    assert extract_otel_spans({"resourceSpans": [{}]}) == []
    assert extract_otel_spans({"resourceSpans": [{"scopeSpans": [{"spans": "bad"}]}]}) == []
    assert render_otel_waterfall_svg({}) == ""
    assert otel_span_table_rows({}) == ()
