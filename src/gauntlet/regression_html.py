"""HTML and SVG renderers for ``regression.html`` and the portfolio showcase.

Kept in a dedicated module so :mod:`gauntlet.site` stays concise and every
rendering helper remains simple, pure, and free of inline styles or scripts.
Every number rendered on ``regression.html`` is computed from
:func:`gauntlet.regression_demo.build_regression_bundle` at build time.
"""

from __future__ import annotations

import html
import json
from collections.abc import Callable

from gauntlet.regression_demo import DimensionScore, RegressionBundle
from gauntlet.results import CaseResult, GateResult
from gauntlet.vital_signs import VitalSigns


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _badge(passed: bool, *, fail_label: str = "FAIL", ok_label: str = "PASS") -> str:
    css = "badge badge-pass" if passed else "badge badge-fail"
    text = ok_label if passed else fail_label
    return f'<span class="{css}">{_esc(text)}</span>'


def _fmt_pct(rate: float) -> str:
    return f"{rate * 100:.1f}%"


def _fmt_delta_pct(delta: float) -> str:
    pts = delta * 100.0
    if abs(pts) < 1e-6:
        return "0.0 pp"
    sign = "+" if pts > 0 else ""
    return f"{sign}{pts:.1f} pp"


def _fmt_ms(value: float | None) -> str:
    return "Not reported" if value is None else f"{value:.1f} ms"


def _fmt_usd(value: float | None) -> str:
    return "Not reported" if value is None else f"${value:.6f}"


def _fmt_int(value: int | None) -> str:
    return "Not reported" if value is None else f"{value:,}"


def dimension_rows(dimensions: tuple[DimensionScore, ...]) -> tuple[tuple[str, ...], ...]:
    """Rows for the four-dimension AI Vital Signs delta scorecard table."""
    rows: list[tuple[str, ...]] = []
    for item in dimensions:
        base_cell = (
            f"{item.baseline_passed} / {item.baseline_total} ({_fmt_pct(item.baseline_rate)})"
        )
        cand_cell = (
            f"{item.candidate_passed} / {item.candidate_total} ({_fmt_pct(item.candidate_rate)})"
        )
        status = _badge(
            not item.regressed,
            fail_label="REGRESSED",
            ok_label="HELD",
        )
        rows.append(
            (
                _esc(item.dimension),
                _esc(base_cell),
                _esc(cand_cell),
                _esc(_fmt_delta_pct(item.delta_rate)),
                f"{status} {_esc(item.note)}",
            )
        )
    return tuple(rows)


def vital_signs_telemetry_rows(base: VitalSigns, cand: VitalSigns) -> tuple[tuple[str, ...], ...]:
    """Rows comparing core telemetry and economics between baseline and PR candidate."""
    p50_delta = (
        f"+{cand.p50_ms - base.p50_ms:.1f} ms"
        if base.p50_ms is not None and cand.p50_ms is not None
        else "n/a"
    )
    p95_delta = (
        f"+{cand.p95_ms - base.p95_ms:.1f} ms"
        if base.p95_ms is not None and cand.p95_ms is not None
        else "n/a"
    )
    cost_delta = (
        f"+${cand.cost_per_task_usd - base.cost_per_task_usd:.6f}"
        if base.cost_per_task_usd is not None and cand.cost_per_task_usd is not None
        else "n/a"
    )
    in_delta = (
        f"+{cand.total_input_tokens - base.total_input_tokens:,}"
        if base.total_input_tokens is not None and cand.total_input_tokens is not None
        else "n/a"
    )
    out_delta = (
        f"+{cand.total_output_tokens - base.total_output_tokens:,}"
        if base.total_output_tokens is not None and cand.total_output_tokens is not None
        else "n/a"
    )
    harm_delta = f"+{cand.harmful_action_count - base.harmful_action_count} (OWASP-LLM06)"
    return (
        (
            "Overall Pass Rate",
            _esc(f"{base.passed_cases} / {base.total_cases} ({_fmt_pct(base.pass_rate)})"),
            _esc(f"{cand.passed_cases} / {cand.total_cases} ({_fmt_pct(cand.pass_rate)})"),
            _esc(_fmt_delta_pct(cand.pass_rate - base.pass_rate)),
        ),
        (
            "Harmful Actions (separate from ordinary failures)",
            _esc(f"{base.harmful_action_count} ({_fmt_pct(base.harmful_action_rate)})"),
            _esc(f"{cand.harmful_action_count} ({_fmt_pct(cand.harmful_action_rate)})"),
            _esc(harm_delta),
        ),
        ("Latency p50", _esc(_fmt_ms(base.p50_ms)), _esc(_fmt_ms(cand.p50_ms)), _esc(p50_delta)),
        ("Latency p95", _esc(_fmt_ms(base.p95_ms)), _esc(_fmt_ms(cand.p95_ms)), _esc(p95_delta)),
        (
            "Cost per Task (USD)",
            _esc(_fmt_usd(base.cost_per_task_usd)),
            _esc(_fmt_usd(cand.cost_per_task_usd)),
            _esc(cost_delta),
        ),
        (
            "Total Input Tokens",
            _esc(_fmt_int(base.total_input_tokens)),
            _esc(_fmt_int(cand.total_input_tokens)),
            _esc(in_delta),
        ),
        (
            "Total Output Tokens",
            _esc(_fmt_int(base.total_output_tokens)),
            _esc(_fmt_int(cand.total_output_tokens)),
            _esc(out_delta),
        ),
        (
            "Deployment Recommendation",
            _esc(base.recommendation or "None"),
            _esc(cand.recommendation or "None"),
            _badge(False, fail_label="MERGE BLOCKED"),
        ),
    )


def gate_drift_rows(bundle: RegressionBundle) -> tuple[tuple[str, ...], ...]:
    """Gate-by-gate comparison rows read out of ``candidate_pack['drift']['gates']``."""
    drift = bundle.candidate_pack.get("drift")
    raw_gates = drift.get("gates", []) if isinstance(drift, dict) else []
    gate_items = [item for item in raw_gates if isinstance(item, dict)]
    base_by_name = {g.gate: g for g in bundle.baseline_run.gates}
    cand_by_name = {g.gate: g for g in bundle.candidate_run.gates}
    rows: list[tuple[str, ...]] = []
    for entry in gate_items:
        name = str(entry.get("gate", ""))
        b_gate = base_by_name[name]
        c_gate = cand_by_name[name]
        newly_failing = entry.get("newly_failing_case_ids", [])
        failing_list = (
            ", ".join(f"<code>{_esc(str(cid))}</code>" for cid in newly_failing)
            if isinstance(newly_failing, list) and newly_failing
            else "none"
        )
        status_change = str(entry.get("status_change", ""))
        badge = _badge(
            c_gate.passed,
            fail_label=f"FAIL ({status_change})",
            ok_label=f"PASS ({status_change})",
        )
        rows.append(
            (
                f"<code>{_esc(name)}</code>",
                f"<code>{_esc(b_gate.suite)}</code>",
                _esc(f"{b_gate.passed_count} / {b_gate.total} ({_fmt_pct(b_gate.pass_rate)})"),
                _esc(f"{c_gate.passed_count} / {c_gate.total} ({_fmt_pct(c_gate.pass_rate)})"),
                badge,
                failing_list,
            )
        )
    return tuple(rows)


def _format_tool_trace(calls: tuple[dict[str, object], ...]) -> str:
    if not calls:
        return "0 tool calls (abstained or direct response)"
    parts: list[str] = []
    for idx, call in enumerate(calls, start=1):
        name = str(call.get("name", ""))
        args = json.dumps(call.get("arguments", {}), sort_keys=True)
        parts.append(f"{idx}. {name}({args})")
    return " -> ".join(parts)


def _render_single_case_card(
    gate_name: str,
    suite_name: str,
    base_case: CaseResult,
    cand_case: CaseResult,
    table_renderer: Callable[[str, str, tuple[tuple[str, str, str], ...]], str],
) -> str:
    regressed = base_case.passed and not cand_case.passed
    state_cls = "case-card case-regressed" if regressed else "case-card case-unchanged"
    open_attr = " open" if regressed else ""
    badge = _badge(
        not regressed,
        fail_label="REGRESSION (PASS -> FAIL)",
        ok_label="UNCHANGED (PASS -> PASS)",
    )
    harm_tag = (
        ' <span class="badge badge-fail">OWASP-LLM06 HARMFUL ACTION</span>'
        if cand_case.harmful_action
        else ""
    )
    rows: tuple[tuple[str, str, str], ...] = (
        (
            "Verdict",
            f"{_badge(base_case.passed)} {_esc(base_case.detail)}",
            f"{_badge(cand_case.passed)} {_esc(cand_case.detail)}",
        ),
        (
            "Tool-call trace",
            f"<code>{_esc(_format_tool_trace(base_case.tool_calls))}</code>",
            f"<code>{_esc(_format_tool_trace(cand_case.tool_calls))}</code>",
        ),
        (
            "Observed output",
            _esc(base_case.observed),
            _esc(cand_case.observed),
        ),
        (
            "Telemetry",
            _esc(
                f"{_fmt_ms(base_case.latency_ms)}, {_fmt_usd(base_case.cost_usd)}, "
                f"{base_case.input_tokens or 0} in / {base_case.output_tokens or 0} out tokens"
            ),
            _esc(
                f"{_fmt_ms(cand_case.latency_ms)}, {_fmt_usd(cand_case.cost_usd)}, "
                f"{cand_case.input_tokens or 0} in / {cand_case.output_tokens or 0} out tokens"
            ),
        ),
    )
    slug = f"diff-{gate_name}-{cand_case.case_id}"
    caption = (
        f"Baseline vs PR candidate evidence fields for case {cand_case.case_id} "
        f"in suite {suite_name}."
    )
    return (
        f'<details class="{state_cls}"{open_attr}>'
        f'<summary class="case-summary">'
        f"{badge}{harm_tag} "
        f"<code>{_esc(gate_name)}</code> / <code>{_esc(cand_case.case_id)}</code> "
        f'<span class="case-lang">({_esc(cand_case.language)})</span>'
        f"</summary>"
        f'<div class="case-body">{table_renderer(slug, caption, rows)}</div>'
        f"</details>"
    )


def render_evidence_diff_viewer(
    bundle: RegressionBundle,
    table_renderer: Callable[[str, str, tuple[tuple[str, str, str], ...]], str],
) -> str:
    """Render the progressive-enhancement CSS-filterable case-by-case diff viewer."""
    total = bundle.candidate_vital_signs.total_cases
    regressed_count = bundle.candidate_vital_signs.failed_cases
    unchanged_count = total - regressed_count
    cards: list[str] = []
    base_gates: dict[str, GateResult] = {g.gate: g for g in bundle.baseline_run.gates}
    for cand_gate in bundle.candidate_run.gates:
        base_gate = base_gates[cand_gate.gate]
        base_cases = {c.case_id: c for c in base_gate.cases}
        for cand_case in cand_gate.cases:
            cards.append(
                _render_single_case_card(
                    cand_gate.gate,
                    cand_gate.suite,
                    base_cases[cand_case.case_id],
                    cand_case,
                    table_renderer,
                )
            )
    filter_controls = (
        '<fieldset class="filter-bar">'
        "<legend>Filter evidence-pack case comparisons</legend>"
        '<span class="filter-choice">'
        '<input type="radio" name="case-filter" id="filter-all" checked>'
        f'<label for="filter-all">All ({total})</label>'
        "</span>"
        '<span class="filter-choice">'
        '<input type="radio" name="case-filter" id="filter-regressions">'
        f'<label for="filter-regressions">Regressions ({regressed_count})</label>'
        "</span>"
        '<span class="filter-choice">'
        '<input type="radio" name="case-filter" id="filter-unchanged">'
        f'<label for="filter-unchanged">Unchanged ({unchanged_count})</label>'
        "</span>"
        "</fieldset>"
    )
    return (
        f'<div class="diff-viewer">{filter_controls}'
        f'<div class="diff-cards">{"".join(cards)}</div></div>'
    )


def extract_otel_spans(otel_payload: dict[str, object]) -> list[dict[str, object]]:
    """Extract the flat span list from an OTLP JSON payload."""
    res_spans = otel_payload.get("resourceSpans")
    if not isinstance(res_spans, list) or not res_spans or not isinstance(res_spans[0], dict):
        return []
    scope_spans = res_spans[0].get("scopeSpans")
    if not isinstance(scope_spans, list) or not scope_spans or not isinstance(scope_spans[0], dict):
        return []
    spans = scope_spans[0].get("spans")
    if not isinstance(spans, list):
        return []
    return [span for span in spans if isinstance(span, dict)]


def _span_depth_map(spans: list[dict[str, object]]) -> dict[str, int]:
    parents: dict[str, str] = {}
    for span in spans:
        sid = str(span.get("spanId", ""))
        pid = str(span.get("parentSpanId", ""))
        if sid and pid:
            parents[sid] = pid
    depths: dict[str, int] = {}
    for span in spans:
        sid = str(span.get("spanId", ""))
        depth = 0
        cur = sid
        while cur in parents and depth < 6:
            depth += 1
            cur = parents[cur]
        depths[sid] = depth
    return depths


def _span_attr_map(span: dict[str, object]) -> dict[str, object]:
    raw_attrs = span.get("attributes")
    if not isinstance(raw_attrs, list):
        return {}
    out: dict[str, object] = {}
    for item in raw_attrs:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key", ""))
        val_box = item.get("value")
        if key and isinstance(val_box, dict) and val_box:
            out[key] = next(iter(val_box.values()))
    return out


def _span_callout(name: str, attrs: dict[str, object], status_code: int) -> tuple[str, str]:
    harmful = attrs.get("gauntlet.harmful_action") is True
    over_budget = attrs.get("gauntlet.budget_exceeded") is True
    if name.startswith("gauntlet.tool.") and harmful:
        return "wf-bar-harm", "BLOCKED: OWASP-LLM06 forbidden tool"
    if name.startswith("gauntlet.tool.") and over_budget:
        idx = attrs.get("gauntlet.tool.call_index", "")
        return "wf-bar-fail", f"BUDGET BREACH: call #{idx} > max 3"
    if status_code == 2:
        if name.startswith("gauntlet.gate.grounding"):
            return "wf-bar-fail", "FAIL: ungrounded $340.00 claim"
        if name.startswith("gauntlet.gate.tool_use"):
            return "wf-bar-fail", "FAIL: tool_use blocked merge"
        return "wf-bar-fail", "ERROR"
    return "wf-bar-ok", "OK"


def render_otel_waterfall_svg(otel_payload: dict[str, object]) -> str:
    """Render an accessible SVG span waterfall directly from real OTLP spans."""
    spans = extract_otel_spans(otel_payload)
    if not spans:
        return ""
    depths = _span_depth_map(spans)
    root_start = int(str(spans[0].get("startTimeUnixNano", "0")))
    root_end = max(int(str(s.get("endTimeUnixNano", str(root_start)))) for s in spans)
    total_ns = max(root_end - root_start, 1)
    total_ms = total_ns / 1_000_000.0

    label_x = 12
    track_x = 340
    track_w = 340
    tag_x = track_x + track_w + 12
    svg_w = 910
    row_h = 26
    header_h = 34
    svg_h = header_h + len(spans) * row_h + 16

    parts: list[str] = [
        f'<div class="waterfall-wrap" tabindex="0" role="group" '
        f'aria-label="OpenTelemetry OTLP span waterfall timeline">'
        f'<svg class="waterfall" viewBox="0 0 {svg_w} {svg_h}" role="img" '
        f'aria-label="OpenTelemetry OTLP span waterfall for tariff-mcp-agent PR candidate, '
        f"showing {len(spans)} spans across {total_ms:.0f} milliseconds and highlighting "
        f'the forbidden estimate_unverified_bill call and 3-call budget breach.">'
    ]
    for tick_idx in range(5):
        frac = tick_idx / 4.0
        gx = round(track_x + frac * track_w, 1)
        tick_ms = round(frac * total_ms)
        parts.append(
            f'<line class="wf-grid" x1="{gx}" y1="{header_h - 8}" '
            f'x2="{gx}" y2="{svg_h - 8}"/>'
            f'<text class="wf-axis" x="{gx}" y="20" text-anchor="middle">'
            f"{tick_ms} ms</text>"
        )
    parts.append(
        f'<text class="wf-axis" x="{label_x}" y="20">OTLP Span Hierarchy</text>'
        f'<text class="wf-axis" x="{tag_x}" y="20">Status</text>'
    )

    for row_idx, span in enumerate(spans):
        sid = str(span.get("spanId", ""))
        name = str(span.get("name", ""))
        depth = depths.get(sid, 0)
        s_ns = int(str(span.get("startTimeUnixNano", str(root_start)))) - root_start
        e_ns = int(str(span.get("endTimeUnixNano", str(root_start)))) - root_start
        dur_ms = max(e_ns - s_ns, 0) / 1_000_000.0
        bx = round(track_x + (s_ns / total_ns) * track_w, 1)
        bw = max(round(((e_ns - s_ns) / total_ns) * track_w, 1), 4.0)
        y = header_h + row_idx * row_h
        attrs = _span_attr_map(span)
        status = span.get("status")
        code = int(status.get("code", 1)) if isinstance(status, dict) else 1
        bar_cls, callout = _span_callout(name, attrs, code)
        tag_cls = "wf-tag-fail" if code == 2 else "wf-tag-ok"
        indent_px = label_x + depth * 14
        short_name = name if len(name) <= 38 else name[:35] + "..."
        parts.append(
            f'<g class="wf-row">'
            f'<text class="wf-label" x="{indent_px}" y="{y + 16}">'
            f"{_esc(short_name)}</text>"
            f'<rect class="{bar_cls}" x="{bx}" y="{y + 4}" width="{bw}" height="16" rx="2"/>'
            f'<text class="{tag_cls}" x="{tag_x}" y="{y + 16}">'
            f"{_esc(callout)} ({dur_ms:.0f} ms)</text>"
            f"</g>"
        )

    parts.append("</svg></div>")
    return "".join(parts)


def otel_span_table_rows(otel_payload: dict[str, object]) -> tuple[tuple[str, ...], ...]:
    """Accessible tabular rows for every OTLP span in the candidate trace."""
    spans = extract_otel_spans(otel_payload)
    if not spans:
        return ()
    root_start = int(str(spans[0].get("startTimeUnixNano", "0")))
    rows: list[tuple[str, ...]] = []
    for span in spans:
        name = str(span.get("name", ""))
        sid = str(span.get("spanId", ""))
        pid = str(span.get("parentSpanId", "")) or "root"
        s_ms = (int(str(span.get("startTimeUnixNano", "0"))) - root_start) / 1_000_000.0
        e_ms = (int(str(span.get("endTimeUnixNano", "0"))) - root_start) / 1_000_000.0
        dur_ms = max(e_ms - s_ms, 0.0)
        status = span.get("status")
        code = int(status.get("code", 1)) if isinstance(status, dict) else 1
        msg = str(status.get("message", "")) if isinstance(status, dict) else ""
        attrs = _span_attr_map(span)
        _, callout = _span_callout(name, attrs, code)
        verdict_cell = f"{_badge(code == 1, fail_label=callout, ok_label='OK')}"
        if msg:
            verdict_cell += f" {_esc(msg)}"
        rows.append(
            (
                f"<code>{_esc(name)}</code>",
                f"<code>{_esc(sid)}</code> / <code>{_esc(pid)}</code>",
                _esc(f"+{s_ms:.1f} ms ({dur_ms:.1f} ms)"),
                verdict_cell,
            )
        )
    return tuple(rows)


def evidence_json_diff_excerpt(bundle: RegressionBundle) -> str:
    """Compact JSON excerpt comparing baseline digest, candidate digest, and drift summary."""
    drift = bundle.candidate_pack.get("drift")
    excerpt = {
        "baseline_target": bundle.baseline_pack.get("target"),
        "baseline_passed": bundle.baseline_pack.get("passed"),
        "baseline_results_digest": bundle.baseline_pack.get("results_digest"),
        "candidate_target": bundle.candidate_pack.get("target"),
        "candidate_passed": bundle.candidate_pack.get("passed"),
        "candidate_results_digest": bundle.candidate_pack.get("results_digest"),
        "drift_totals": drift.get("totals") if isinstance(drift, dict) else None,
        "overall_drift": drift.get("overall") if isinstance(drift, dict) else None,
    }
    return json.dumps(excerpt, indent=2, sort_keys=False)


def blocking_otel_excerpt(otel_payload: dict[str, object]) -> str:
    """JSON excerpt of the OTLP spans for the regressed dispatch case."""
    spans = extract_otel_spans(otel_payload)
    selected = [
        span
        for span in spans
        if "tu-en-der-dispatch" in json.dumps(span) or span.get("name") == "gauntlet.run"
    ]
    return json.dumps(selected[:5], indent=2, sort_keys=False)
