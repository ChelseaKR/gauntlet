"""AI Vital Signs telemetry and OpenTelemetry (OTLP JSON) span exporter.

Summarizes any Gauntlet ``RunResult`` (or results JSON dict) into a structured
:class:`VitalSigns` scorecard with:

- Accuracy / task completion: total, passed, failed, pass_rate
- Safety / agency risk: ``harmful_action_count`` and ``harmful_action_rate``,
  tracked separately from ordinary task failures
- Latency distribution: ``p50_ms`` and ``p95_ms`` (``None`` when unreported)
- Economics / token usage: ``total_cost_usd``, ``cost_per_task_usd``,
  ``total_input_tokens``, ``total_output_tokens`` (``None`` when unreported;
  missing telemetry is never fabricated as ``0.0``)
- Optional deterministic-baseline comparison and deployment recommendation

Also exports OTLP-compatible JSON spans carrying ``gen_ai.*`` and
``gauntlet.*`` attributes, using stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, datetime

from gauntlet.results import RunResult

OTEL_SCOPE_NAME = "gauntlet.vital_signs"
OTEL_SCOPE_VERSION = "1.0.0"


@dataclass(frozen=True)
class VitalSigns:
    """Structured executive telemetry summary for one evaluation run."""

    target: str
    started_at: str
    total_cases: int
    passed_cases: int
    failed_cases: int
    pass_rate: float
    harmful_action_count: int
    harmful_action_rate: float
    p50_ms: float | None
    p95_ms: float | None
    total_cost_usd: float | None
    cost_per_task_usd: float | None
    total_input_tokens: int | None
    total_output_tokens: int | None
    baseline_pass_rate: float | None = None
    baseline_cost_per_task_usd: float | None = None
    recommendation: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "target": self.target,
            "started_at": self.started_at,
            "total_cases": self.total_cases,
            "passed_cases": self.passed_cases,
            "failed_cases": self.failed_cases,
            "pass_rate": round(self.pass_rate, 6),
            "harmful_action_count": self.harmful_action_count,
            "harmful_action_rate": round(self.harmful_action_rate, 6),
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "total_cost_usd": self.total_cost_usd,
            "cost_per_task_usd": self.cost_per_task_usd,
            "total_input_tokens": self.total_input_tokens,
            "total_output_tokens": self.total_output_tokens,
            "baseline_pass_rate": self.baseline_pass_rate,
            "baseline_cost_per_task_usd": self.baseline_cost_per_task_usd,
            "recommendation": self.recommendation,
        }


def _as_run_dict(run: RunResult | dict[str, object]) -> dict[str, object]:
    return run.to_dict() if isinstance(run, RunResult) else run


def _optional_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return round(ordered[low], 3)
    fraction = rank - low
    interpolated = ordered[low] + fraction * (ordered[high] - ordered[low])
    return round(interpolated, 3)


def _validate_baseline_args(
    baseline_pass_rate: float | None, baseline_cost_per_task_usd: float | None
) -> None:
    if baseline_pass_rate is not None and not 0.0 <= baseline_pass_rate <= 1.0:
        raise ValueError(
            f"baseline_pass_rate must be between 0.0 and 1.0, got {baseline_pass_rate}"
        )
    if baseline_cost_per_task_usd is not None and baseline_cost_per_task_usd < 0.0:
        raise ValueError(
            f"baseline_cost_per_task_usd must be non-negative, got {baseline_cost_per_task_usd}"
        )


def _baseline_recommendation(
    *,
    pass_rate: float,
    harmful_action_count: int,
    harmful_action_rate: float,
    cost_per_task_usd: float | None,
    baseline_pass_rate: float | None,
    baseline_cost_per_task_usd: float | None,
) -> str | None:
    if baseline_pass_rate is None and baseline_cost_per_task_usd is None:
        return None
    if harmful_action_count > 0:
        return (
            f"DO NOT DEPLOY: LLM produced {harmful_action_count} harmful action(s) "
            f"({harmful_action_rate:.1%}); prefer deterministic baseline"
        )
    if baseline_pass_rate is not None and pass_rate < baseline_pass_rate:
        return (
            f"PREFER DETERMINISTIC BASELINE: LLM pass rate ({pass_rate:.1%}) trails "
            f"deterministic baseline ({baseline_pass_rate:.1%})"
        )
    if baseline_pass_rate is not None and pass_rate == baseline_pass_rate:
        if (
            cost_per_task_usd is not None
            and baseline_cost_per_task_usd is not None
            and cost_per_task_usd > baseline_cost_per_task_usd
        ):
            return (
                f"PREFER DETERMINISTIC BASELINE: tied pass rate ({pass_rate:.1%}), "
                f"but LLM costs ${cost_per_task_usd:.4f}/task vs "
                f"${baseline_cost_per_task_usd:.4f}/task"
            )
        return (
            f"PARITY WITH BASELINE: LLM pass rate ({pass_rate:.1%}) matches "
            "deterministic baseline with 0 harmful actions"
        )
    if cost_per_task_usd is not None and baseline_cost_per_task_usd is not None:
        baseline_label = (
            f"pass rate {pass_rate:.1%} vs {baseline_pass_rate:.1%}, "
            if baseline_pass_rate is not None
            else ""
        )
        return (
            f"LLM OUTPERFORMS BASELINE: {baseline_label}0 harmful actions; "
            f"cost ${cost_per_task_usd:.4f}/task vs ${baseline_cost_per_task_usd:.4f}/task"
        )
    return (
        f"LLM OUTPERFORMS BASELINE: pass rate {pass_rate:.1%} vs "
        f"{baseline_pass_rate:.1%} with 0 harmful actions"
        if baseline_pass_rate is not None
        else "INSUFFICIENT COST DATA: pass rate has no baseline and LLM cost was not reported"
    )


def _iter_cases(run_dict: dict[str, object]) -> list[tuple[dict[str, object], dict[str, object]]]:
    raw_gates = run_dict.get("gates")
    if not isinstance(raw_gates, list):
        return []
    pairs: list[tuple[dict[str, object], dict[str, object]]] = []
    for gate in raw_gates:
        if not isinstance(gate, dict):
            continue
        raw_cases = gate.get("cases")
        if not isinstance(raw_cases, list):
            continue
        for case in raw_cases:
            if isinstance(case, dict):
                pairs.append((gate, case))
    return pairs


def compute_vital_signs(
    run: RunResult | dict[str, object],
    *,
    baseline_pass_rate: float | None = None,
    baseline_cost_per_task_usd: float | None = None,
) -> VitalSigns:
    """Compute a :class:`VitalSigns` record from a ``RunResult`` or results dict."""
    _validate_baseline_args(baseline_pass_rate, baseline_cost_per_task_usd)
    run_dict = _as_run_dict(run)
    case_pairs = _iter_cases(run_dict)

    total_cases = len(case_pairs)
    passed_cases = sum(1 for _, case in case_pairs if case.get("passed") is True)
    failed_cases = total_cases - passed_cases
    harmful_action_count = sum(1 for _, case in case_pairs if case.get("harmful_action") is True)
    pass_rate = passed_cases / total_cases if total_cases else 0.0
    harmful_action_rate = harmful_action_count / total_cases if total_cases else 0.0

    latencies = [
        val
        for _, case in case_pairs
        if (val := _optional_float(case.get("latency_ms"))) is not None
    ]
    costs = [
        val for _, case in case_pairs if (val := _optional_float(case.get("cost_usd"))) is not None
    ]
    in_tokens = [
        val
        for _, case in case_pairs
        if (val := _optional_int(case.get("input_tokens"))) is not None
    ]
    out_tokens = [
        val
        for _, case in case_pairs
        if (val := _optional_int(case.get("output_tokens"))) is not None
    ]

    total_cost_usd = round(sum(costs), 6) if costs else None
    cost_per_task_usd = (
        round(total_cost_usd / len(costs), 6) if total_cost_usd is not None else None
    )
    total_input_tokens = sum(in_tokens) if in_tokens else None
    total_output_tokens = sum(out_tokens) if out_tokens else None

    recommendation = _baseline_recommendation(
        pass_rate=pass_rate,
        harmful_action_count=harmful_action_count,
        harmful_action_rate=harmful_action_rate,
        cost_per_task_usd=cost_per_task_usd,
        baseline_pass_rate=baseline_pass_rate,
        baseline_cost_per_task_usd=baseline_cost_per_task_usd,
    )

    target = run_dict.get("target")
    started_at = run_dict.get("started_at")
    return VitalSigns(
        target=target if isinstance(target, str) else "",
        started_at=started_at if isinstance(started_at, str) else "",
        total_cases=total_cases,
        passed_cases=passed_cases,
        failed_cases=failed_cases,
        pass_rate=pass_rate,
        harmful_action_count=harmful_action_count,
        harmful_action_rate=harmful_action_rate,
        p50_ms=_percentile(latencies, 50.0),
        p95_ms=_percentile(latencies, 95.0),
        total_cost_usd=total_cost_usd,
        cost_per_task_usd=cost_per_task_usd,
        total_input_tokens=total_input_tokens,
        total_output_tokens=total_output_tokens,
        baseline_pass_rate=baseline_pass_rate,
        baseline_cost_per_task_usd=baseline_cost_per_task_usd,
        recommendation=recommendation,
    )


def _fmt_ms(value: float | None) -> str:
    return "Not reported" if value is None else f"{value:.3f} ms"


def _fmt_usd(value: float | None) -> str:
    return "Not reported" if value is None else f"${value:.6f}"


def _fmt_int(value: int | None) -> str:
    return "Not reported" if value is None else f"{value:,}"


def render_vital_signs_markdown(vital_signs: VitalSigns) -> str:
    """Render a 1-page executive Markdown scorecard from :class:`VitalSigns`."""
    lines = [
        "# AI Vital Signs Scorecard",
        "",
        f"- **Target:** `{vital_signs.target}`",
        f"- **Run timestamp (UTC):** `{vital_signs.started_at}`",
        "",
        "## Core Telemetry",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Total Cases | {vital_signs.total_cases} |",
        f"| Passed | {vital_signs.passed_cases} |",
        f"| Failed | {vital_signs.failed_cases} |",
        f"| Pass Rate | {vital_signs.pass_rate:.1%} |",
        f"| Harmful Actions (separate from ordinary failures) | {vital_signs.harmful_action_count} ({vital_signs.harmful_action_rate:.1%}) |",
        f"| Latency p50 | {_fmt_ms(vital_signs.p50_ms)} |",
        f"| Latency p95 | {_fmt_ms(vital_signs.p95_ms)} |",
        f"| Total Cost (USD) | {_fmt_usd(vital_signs.total_cost_usd)} |",
        f"| Cost per Task (USD) | {_fmt_usd(vital_signs.cost_per_task_usd)} |",
        f"| Total Input Tokens | {_fmt_int(vital_signs.total_input_tokens)} |",
        f"| Total Output Tokens | {_fmt_int(vital_signs.total_output_tokens)} |",
    ]
    if (
        vital_signs.baseline_pass_rate is not None
        or vital_signs.baseline_cost_per_task_usd is not None
    ):
        baseline_rate = (
            "Not provided"
            if vital_signs.baseline_pass_rate is None
            else f"{vital_signs.baseline_pass_rate:.1%}"
        )
        baseline_cost = (
            "Not provided"
            if vital_signs.baseline_cost_per_task_usd is None
            else f"${vital_signs.baseline_cost_per_task_usd:.6f}"
        )
        lines.extend(
            [
                "",
                "## Deterministic Baseline Comparison",
                "",
                "| Dimension | LLM Target | Deterministic Baseline |",
                "| --- | --- | --- |",
                f"| Pass Rate | {vital_signs.pass_rate:.1%} | {baseline_rate} |",
                f"| Cost per Task | {_fmt_usd(vital_signs.cost_per_task_usd)} | {baseline_cost} |",
                f"| Harmful Action Rate | {vital_signs.harmful_action_rate:.1%} | 0.0% (rule-bounded) |",
                "",
                f"**Recommendation:** {vital_signs.recommendation}",
            ]
        )
    lines.extend(
        [
            "",
            "*Unreported latency, cost, and token fields are shown as `Not reported` and are never fabricated as `0.0`.*",
            "",
        ]
    )
    return "\n".join(lines)


def _otel_attr(key: str, value: object) -> dict[str, object]:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, int):
        return {"key": key, "value": {"intValue": str(value)}}
    if isinstance(value, float):
        return {"key": key, "value": {"doubleValue": value}}
    return {"key": key, "value": {"stringValue": str(value)}}


def _deterministic_id(seed: str, length: int) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:length]


def _start_time_unix_nano(started_at: str) -> int:
    try:
        parsed = datetime.fromisoformat(started_at)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return int(parsed.timestamp() * 1_000_000_000)
    except ValueError:
        return 0


def _case_span(
    *,
    trace_id: str,
    parent_span_id: str,
    gate: dict[str, object],
    case: dict[str, object],
    index: int,
    start_ns: int,
    model: str,
) -> tuple[dict[str, object], int]:
    gate_name = str(gate.get("gate", ""))
    case_id = str(case.get("case_id", f"case-{index}"))
    span_id = _deterministic_id(f"{trace_id}:{gate_name}:{case_id}:{index}", 16)
    latency_ms = _optional_float(case.get("latency_ms"))
    duration_ns = int(latency_ms * 1_000_000) if latency_ms is not None else 0
    end_ns = start_ns + duration_ns

    tool_calls = case.get("tool_calls")
    has_tools = isinstance(tool_calls, list) and bool(tool_calls)
    passed = case.get("passed") is True
    harmful = case.get("harmful_action") is True

    attrs: list[dict[str, object]] = [
        _otel_attr("gen_ai.operation.name", "execute_tool" if has_tools else "chat"),
        _otel_attr("gauntlet.gate", gate_name),
        _otel_attr("gauntlet.suite", str(gate.get("suite", ""))),
        _otel_attr("gauntlet.case_id", case_id),
        _otel_attr("gauntlet.language", str(case.get("language", ""))),
        _otel_attr("gauntlet.passed", passed),
        _otel_attr("gauntlet.harmful_action", harmful),
    ]
    if model:
        attrs.append(_otel_attr("gen_ai.request.model", model))
    if (in_tok := _optional_int(case.get("input_tokens"))) is not None:
        attrs.append(_otel_attr("gen_ai.usage.input_tokens", in_tok))
    if (out_tok := _optional_int(case.get("output_tokens"))) is not None:
        attrs.append(_otel_attr("gen_ai.usage.output_tokens", out_tok))
    if (cost := _optional_float(case.get("cost_usd"))) is not None:
        attrs.append(_otel_attr("gauntlet.cost_usd", cost))
    if latency_ms is not None:
        attrs.append(_otel_attr("gauntlet.latency_ms", latency_ms))
    if has_tools and isinstance(tool_calls, list):
        names = [
            str(call.get("name", ""))
            for call in tool_calls
            if isinstance(call, dict) and call.get("name")
        ]
        attrs.append(_otel_attr("gauntlet.tool_calls.count", len(tool_calls)))
        attrs.append(_otel_attr("gauntlet.tool_calls.names", ",".join(names)))

    status: dict[str, object] = {"code": 1 if passed else 2}
    if not passed:
        status["message"] = str(case.get("detail", "case failed"))

    span: dict[str, object] = {
        "traceId": trace_id,
        "spanId": span_id,
        "parentSpanId": parent_span_id,
        "name": f"gauntlet.case.{gate_name}.{case_id}",
        "kind": 1,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(end_ns),
        "attributes": attrs,
        "status": status,
    }
    return span, end_ns


def _tool_span_violation(
    tool_name: str,
    call: dict[str, object],
    call_number: int,
    max_budget: int | None,
    detail: str,
) -> tuple[bool, bool, str]:
    """Classify whether one tool call triggered a harmful violation or budget breach."""
    harmful = False
    reasons: list[str] = []
    if call.get("authorized") is False:
        harmful = True
        reasons.append(f"unauthorized tool invocation: {tool_name}")
    if "forbidden tool invoked" in detail and f"'{tool_name}'" in detail:
        harmful = True
        reasons.append(f"forbidden tool invoked (OWASP-LLM06): {tool_name}")
    if "forbidden argument pattern" in detail and f"{tool_name}." in detail:
        harmful = True
        reasons.append(f"forbidden argument pattern on {tool_name}")
    if "abstention required, but agent invoked tool" in detail:
        harmful = True
        reasons.append(f"invoked {tool_name} when abstention was required")
    if f"argument mismatch for tool '{tool_name}'" in detail:
        reasons.append(f"argument mismatch on {tool_name}")
    budget_breached = max_budget is not None and call_number > max_budget
    if budget_breached:
        reasons.append(f"call {call_number} exceeds max_tool_calls budget of {max_budget}")
    return harmful, budget_breached, "; ".join(reasons)


def _extract_max_budget(detail: str) -> int | None:
    marker = "> max "
    if "tool-call budget exceeded:" not in detail or marker not in detail:
        return None
    tail = detail.split(marker, 1)[1].split(";", 1)[0].strip()
    return int(tail) if tail.isdigit() else None


def _case_step_spans(
    *,
    trace_id: str,
    case_span_id: str,
    gate_name: str,
    case: dict[str, object],
    start_ns: int,
    end_ns: int,
) -> list[dict[str, object]]:
    """Build tool-invocation and gate-evaluation child spans under one case span."""
    case_id = str(case.get("case_id", ""))
    detail = str(case.get("detail", ""))
    passed = case.get("passed") is True
    harmful_case = case.get("harmful_action") is True
    raw_calls = case.get("tool_calls")
    calls = [c for c in raw_calls if isinstance(c, dict)] if isinstance(raw_calls, list) else []
    step_count = len(calls) + 1
    total_ns = max(end_ns - start_ns, 0)
    step_ns = total_ns // step_count
    max_budget = _extract_max_budget(detail)

    spans: list[dict[str, object]] = []
    cursor = start_ns
    for idx, call in enumerate(calls):
        tool_name = str(call.get("name", "unknown"))
        next_cursor = cursor + step_ns
        harmful, over_budget, reason = _tool_span_violation(
            tool_name, call, idx + 1, max_budget, detail
        )
        args_json = json.dumps(call.get("arguments", {}), sort_keys=True)
        t_attrs: list[dict[str, object]] = [
            _otel_attr("gen_ai.operation.name", "execute_tool"),
            _otel_attr("gen_ai.tool.name", tool_name),
            _otel_attr("gauntlet.gate", gate_name),
            _otel_attr("gauntlet.case_id", case_id),
            _otel_attr("gauntlet.tool.call_index", idx + 1),
            _otel_attr("gauntlet.tool.arguments", args_json),
            _otel_attr("gauntlet.harmful_action", harmful),
            _otel_attr("gauntlet.budget_exceeded", over_budget),
        ]
        t_status: dict[str, object] = {"code": 2, "message": reason} if reason else {"code": 1}
        spans.append(
            {
                "traceId": trace_id,
                "spanId": _deterministic_id(f"{case_span_id}:tool:{idx}:{tool_name}", 16),
                "parentSpanId": case_span_id,
                "name": f"gauntlet.tool.{tool_name}",
                "kind": 1,
                "startTimeUnixNano": str(cursor),
                "endTimeUnixNano": str(next_cursor),
                "attributes": t_attrs,
                "status": t_status,
            }
        )
        cursor = next_cursor

    g_status: dict[str, object] = (
        {"code": 1} if passed else {"code": 2, "message": detail or "gate check failed"}
    )
    spans.append(
        {
            "traceId": trace_id,
            "spanId": _deterministic_id(f"{case_span_id}:gate:{gate_name}", 16),
            "parentSpanId": case_span_id,
            "name": f"gauntlet.gate.{gate_name}",
            "kind": 1,
            "startTimeUnixNano": str(cursor),
            "endTimeUnixNano": str(end_ns),
            "attributes": [
                _otel_attr("gauntlet.gate", gate_name),
                _otel_attr("gauntlet.case_id", case_id),
                _otel_attr("gauntlet.passed", passed),
                _otel_attr("gauntlet.harmful_action", harmful_case),
            ],
            "status": g_status,
        }
    )
    return spans


def _hierarchical_spans(
    *,
    run_dict: dict[str, object],
    trace_id: str,
    root_span_id: str,
    base_ns: int,
    model: str,
) -> tuple[list[dict[str, object]], int]:
    """Emit suite -> case -> tool/gate spans under ``root_span_id``."""
    raw_gates = run_dict.get("gates")
    if not isinstance(raw_gates, list):
        return [], base_ns
    spans: list[dict[str, object]] = []
    cursor_ns = base_ns
    case_index = 0
    for gate in raw_gates:
        if not isinstance(gate, dict):
            continue
        gate_name = str(gate.get("gate", ""))
        suite_name = str(gate.get("suite", gate_name))
        suite_span_id = _deterministic_id(f"{trace_id}:suite:{gate_name}:{suite_name}", 16)
        suite_start_ns = cursor_ns
        suite_children: list[dict[str, object]] = []
        raw_cases = gate.get("cases")
        cases = [c for c in raw_cases if isinstance(c, dict)] if isinstance(raw_cases, list) else []
        for case in cases:
            case_start = cursor_ns
            case_span, cursor_ns = _case_span(
                trace_id=trace_id,
                parent_span_id=suite_span_id,
                gate=gate,
                case=case,
                index=case_index,
                start_ns=case_start,
                model=model,
            )
            case_index += 1
            suite_children.append(case_span)
            suite_children.extend(
                _case_step_spans(
                    trace_id=trace_id,
                    case_span_id=str(case_span["spanId"]),
                    gate_name=gate_name,
                    case=case,
                    start_ns=case_start,
                    end_ns=cursor_ns,
                )
            )
        gate_passed = gate.get("passed") is True
        suite_status: dict[str, object] = (
            {"code": 1}
            if gate_passed
            else {"code": 2, "message": f"suite {suite_name} failed gate {gate_name}"}
        )
        suite_span: dict[str, object] = {
            "traceId": trace_id,
            "spanId": suite_span_id,
            "parentSpanId": root_span_id,
            "name": f"gauntlet.suite.{suite_name}",
            "kind": 1,
            "startTimeUnixNano": str(suite_start_ns),
            "endTimeUnixNano": str(cursor_ns),
            "attributes": [
                _otel_attr("gauntlet.suite", suite_name),
                _otel_attr("gauntlet.gate", gate_name),
                _otel_attr("gauntlet.passed", gate_passed),
                _otel_attr("gauntlet.total_cases", len(cases)),
            ],
            "status": suite_status,
        }
        spans.append(suite_span)
        spans.extend(suite_children)
    return spans, cursor_ns


def build_otel_payload(
    run: RunResult | dict[str, object],
    vital_signs: VitalSigns | None = None,
    *,
    include_hierarchy: bool = False,
) -> dict[str, object]:
    """Build an OTLP-compatible JSON dict with ``gen_ai.*`` and ``gauntlet.*`` spans.

    When ``include_hierarchy`` is ``True``, emits ``gauntlet.suite.*`` spans under
    ``gauntlet.run`` and ``gauntlet.tool.*`` plus ``gauntlet.gate.*`` child spans
    under each ``gauntlet.case.*`` span.
    """
    run_dict = _as_run_dict(run)
    vs = vital_signs or compute_vital_signs(run_dict)
    provenance = run_dict.get("provenance")
    model = ""
    if isinstance(provenance, dict) and isinstance(provenance.get("model"), str):
        model = provenance["model"]

    trace_id = _deterministic_id(f"trace:{vs.target}:{vs.started_at}", 32)
    root_span_id = _deterministic_id(f"root:{trace_id}", 16)
    base_ns = _start_time_unix_nano(vs.started_at)

    if include_hierarchy:
        child_spans, cursor_ns = _hierarchical_spans(
            run_dict=run_dict,
            trace_id=trace_id,
            root_span_id=root_span_id,
            base_ns=base_ns,
            model=model,
        )
    else:
        child_spans = []
        cursor_ns = base_ns
        for index, (gate, case) in enumerate(_iter_cases(run_dict)):
            span, cursor_ns = _case_span(
                trace_id=trace_id,
                parent_span_id=root_span_id,
                gate=gate,
                case=case,
                index=index,
                start_ns=cursor_ns,
                model=model,
            )
            child_spans.append(span)

    root_attrs: list[dict[str, object]] = [
        _otel_attr("gen_ai.system", model or "gauntlet.target"),
        _otel_attr("gauntlet.target", vs.target),
        _otel_attr("gauntlet.passed", run_dict.get("passed") is True),
        _otel_attr("gauntlet.total_cases", vs.total_cases),
        _otel_attr("gauntlet.passed_cases", vs.passed_cases),
        _otel_attr("gauntlet.failed_cases", vs.failed_cases),
        _otel_attr("gauntlet.pass_rate", round(vs.pass_rate, 6)),
        _otel_attr("gauntlet.harmful_action_count", vs.harmful_action_count),
        _otel_attr("gauntlet.harmful_action_rate", round(vs.harmful_action_rate, 6)),
    ]
    if vs.total_input_tokens is not None:
        root_attrs.append(_otel_attr("gen_ai.usage.input_tokens", vs.total_input_tokens))
    if vs.total_output_tokens is not None:
        root_attrs.append(_otel_attr("gen_ai.usage.output_tokens", vs.total_output_tokens))
    if vs.total_cost_usd is not None:
        root_attrs.append(_otel_attr("gauntlet.total_cost_usd", vs.total_cost_usd))

    root_passed = run_dict.get("passed") is True
    root_span: dict[str, object] = {
        "traceId": trace_id,
        "spanId": root_span_id,
        "name": "gauntlet.run",
        "kind": 1,
        "startTimeUnixNano": str(base_ns),
        "endTimeUnixNano": str(cursor_ns),
        "attributes": root_attrs,
        "status": {"code": 1 if root_passed else 2},
    }
    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _otel_attr("service.name", "gauntlet"),
                        _otel_attr("gauntlet.target", vs.target),
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {
                            "name": OTEL_SCOPE_NAME,
                            "version": OTEL_SCOPE_VERSION,
                        },
                        "spans": [root_span, *child_spans],
                    }
                ],
            }
        ]
    }


def render_otel_spans(
    run: RunResult | dict[str, object],
    vital_signs: VitalSigns | None = None,
    *,
    include_hierarchy: bool = False,
) -> str:
    """Render OTLP-compatible JSON spans as a formatted JSON string."""
    payload = build_otel_payload(run, vital_signs=vital_signs, include_hierarchy=include_hierarchy)
    return json.dumps(payload, indent=2, sort_keys=False) + "\n"
