"""Evaluation gates.

Each gate evaluates the cases of one suite against a target and returns a
GateResult. The registry maps the gate names allowed in case files to
their evaluators.
"""

from gauntlet.gates.base import (
    EVALUATORS,
    judge_withheld_reason,
    run_judge_suite,
    run_suite,
    scores_capability,
    unreadable_case_ids,
    unscoreable_reason,
)
from gauntlet.gates.tool_use import (
    ToolUseEvaluation,
    evaluate_tool_use,
    evaluate_tool_use_detailed,
)

__all__ = [
    "EVALUATORS",
    "ToolUseEvaluation",
    "evaluate_tool_use",
    "evaluate_tool_use_detailed",
    "judge_withheld_reason",
    "run_judge_suite",
    "run_suite",
    "scores_capability",
    "unreadable_case_ids",
    "unscoreable_reason",
]
