"""Claim rules and the generated inventory, enforced by tests.

The claim rules in SCOPE.md and CONTRIBUTING.md are only worth something if
something checks them. These tests check the ones a machine can check: counts
are counted rather than typed, no prose claims state endorsement, no em dashes,
and the documented gate inventory matches what the harness actually loads.
"""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path, PurePosixPath

import pytest
import yaml

from gauntlet.cases import BUILTIN_GATES, GATES, builtin_suites, load_suites
from gauntlet.inventory import (
    BEGIN_MARKER,
    END_MARKER,
    InventoryError,
    build_inventory,
    coverage_sentence,
    language_label,
    render_inventory_markdown,
    update_marked_block,
)
from gauntlet.mapping import mapping_for
from gauntlet.toy import GATE_DEFECTS

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
ACTION = ROOT / "action.yml"

EM_DASH = chr(0x2014)
EN_DASH = chr(0x2013)

# Directories that are not this repository's prose: dependencies, caches, and
# build output. Everything else that ends in .md is scanned by one of the two
# lists below, and the partition is asserted rather than assumed.
_NOT_OURS = frozenset(
    {
        ".git",
        ".venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "node_modules",
        "site",
        "dist",
    }
)


def _markdown_files() -> list[Path]:
    """Every markdown file in the repository, found by walking rather than by
    naming directories.

    The previous version of this scan globbed ``docs/*.md``, which matches only
    direct children, so the ADR log under ``docs/adr/`` was never opened by the
    em-dash rule or the endorsement rule. ``real_targets/*.md`` likewise reached
    only the one README and never the committed evidence packs. A recursive walk
    picks up a new file wherever it lands, which a hand-listed directory cannot.
    """
    return sorted(
        path
        for path in ROOT.rglob("*.md")
        if not _NOT_OURS.intersection(path.relative_to(ROOT).parts)
    )


def _is_recorded_evidence(path: Path) -> bool:
    parts = path.relative_to(ROOT).parts
    return len(parts) > 2 and parts[0] == "real_targets" and parts[2] == "results"


# Prose this project wrote. Held to the house style rules and the claim rules.
PROSE_FILES = sorted(path for path in _markdown_files() if not _is_recorded_evidence(path))

# Evidence packs rendered from a run. They carry verbatim third-party output:
# a target's answer, a judge's rationale. Held to the claim rules, because a
# published pack must never claim state approval, but deliberately NOT to the
# house style rules: a dash inside a recorded answer is that system's wording,
# and editing it would falsify the evidence the pack exists to preserve.
RECORDED_EVIDENCE = sorted(path for path in _markdown_files() if _is_recorded_evidence(path))
SOURCE_FILES = sorted(
    [*ROOT.glob("src/gauntlet/**/*.py"), *ROOT.glob("tests/*.py"), *ROOT.glob("examples/*.py")]
)
# The documentation site is published prose that happens to live in a .py file, so it
# is held to the claim rules the .md files are held to. The pages themselves are
# checked again after rendering, in tests/test_site.py.
PUBLISHED_PROSE_FILES = sorted([*PROSE_FILES, ROOT / "src" / "gauntlet" / "site.py"])


def _readme_block() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index(BEGIN_MARKER) + len(BEGIN_MARKER)
    end = text.index(END_MARKER)
    return text[start:end].strip()


def test_prose_files_were_found() -> None:
    # Guard against a glob that silently matches nothing and passes every rule.
    names = {path.name for path in PROSE_FILES}
    assert {"README.md", "SCOPE.md", "CONTRIBUTING.md", "SECURITY.md"} <= names
    assert "california-mapping.md" in names


def test_source_files_were_found() -> None:
    """The same guard, for the list that did not have one.

    PROSE_FILES has the check above and WORKFLOWS has its own; SOURCE_FILES had
    neither. It feeds ``test_no_em_dashes_in_source_prose``, and pytest reports an
    empty parameter set as SKIPPED while the run still exits 0. Measured on this
    tree: pointing the three globs at directories that do not exist took this
    module from 95 passed to 49 passed and 1 skipped, exit 0 both times. Forty-six
    checks stopped happening, and the only trace was one line in a skip report.

    Named files rather than a count, because a count drifts whenever somebody adds
    a module, and a guard people have to keep updating is a guard people delete.
    """
    names = {path.name for path in SOURCE_FILES}
    assert {"__init__.py", "cli.py"} <= names, (
        f"src/gauntlet/**/*.py matched no package modules; SOURCE_FILES holds {sorted(names)}"
    )
    assert "test_docs_and_inventory.py" in names, "tests/*.py matched nothing"
    assert "broken_target.py" in names, "examples/*.py matched nothing"


def test_no_markdown_file_escapes_both_scans() -> None:
    """Every .md file is in exactly one list, and the nested ones are named.

    Checking a handful of top-level names guards against a glob that matches
    nothing. It does not guard against a glob that matches some, which is the
    failure this repository actually had: ``docs/*.md`` never opened the ADR
    log, so two published documents sat outside the claim rules for as long as
    they had existed. The nested paths are therefore named individually here,
    so a glob narrowing back to direct children fails instead of going quiet.
    """
    every = _markdown_files()
    assert set(PROSE_FILES) | set(RECORDED_EVIDENCE) == set(every)
    assert not set(PROSE_FILES) & set(RECORDED_EVIDENCE)

    adrs = [path for path in PROSE_FILES if path.parent.name == "adr"]
    assert len(adrs) >= 2, "the ADR log is not being scanned"
    assert ROOT / "docs" / "adr" / "0000-record-architecture-decisions.md" in PROSE_FILES
    assert ROOT / "real_targets" / "README.md" in PROSE_FILES
    assert ROOT / "examples" / "README.md" in PROSE_FILES

    assert len(RECORDED_EVIDENCE) >= 7, "the committed evidence packs are not being scanned"
    assert all(path.suffix == ".md" for path in RECORDED_EVIDENCE)


@pytest.mark.parametrize("path", RECORDED_EVIDENCE, ids=lambda p: str(p.name))
def test_a_published_evidence_pack_claims_no_state_approval(path: Path) -> None:
    """The claim rules reach the packs, which are the most public prose here.

    A pack is what a vendor attaches to a risk assessment. It is held to the
    endorsement rule exactly as the README is. It is not held to the dash rule:
    see RECORDED_EVIDENCE.
    """
    _assert_no_endorsement_claim(path.read_text(encoding="utf-8").casefold(), path)


@pytest.mark.parametrize("path", PROSE_FILES, ids=lambda p: str(p.name))
def test_no_em_dashes_in_prose(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert EM_DASH not in text, f"{path} contains an em dash"
    assert EN_DASH not in text, f"{path} contains an en dash"


@pytest.mark.parametrize("path", SOURCE_FILES, ids=lambda p: str(p.name))
def test_no_em_dashes_in_source_prose(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert EM_DASH not in text, f"{path} contains an em dash"


# The claims no published surface of this project may make. Kept as a named
# constant so the rule, the files it runs over, and the proof that it bites are
# three separate things that cannot quietly become one.
FORBIDDEN_CLAIMS = (
    "approved by the state",
    "endorsed by the state of california.",
    "certified by cdt",
    "california-compliant",
    "simm 5305-f compliant",
    "state-approved",
    "officially recognized",
)


def _assert_no_endorsement_claim(casefolded: str, where: object) -> None:
    for forbidden in FORBIDDEN_CLAIMS:
        assert forbidden not in casefolded, f"{where} claims {forbidden!r}"


@pytest.mark.parametrize("path", PUBLISHED_PROSE_FILES, ids=lambda p: str(p.name))
def test_no_state_endorsement_claims(path: Path) -> None:
    _assert_no_endorsement_claim(path.read_text(encoding="utf-8").casefold(), path)


@pytest.mark.parametrize("forbidden", FORBIDDEN_CLAIMS)
def test_the_endorsement_rule_rejects_the_claim_it_names(forbidden: str) -> None:
    """The negative control the endorsement rule never had.

    ``test_no_state_endorsement_claims`` passes because the phrases are not in
    the files. It would pass just as quietly if ``FORBIDDEN_CLAIMS`` were
    emptied, if the ``casefold()`` were dropped, or if the file list went stale,
    and this repository's own doctrine for its five gates is that a check that
    has never failed is not evidence of health. So every phrase is fed through
    the scanner here and must be caught, in the casing a real document would
    use rather than the casing the constant happens to be written in.
    """
    document = f"This project is {forbidden.upper()} and ready for procurement."
    with pytest.raises(AssertionError, match="claims"):
        _assert_no_endorsement_claim(document.casefold(), "synthetic")


def test_the_endorsement_rule_allows_the_disclaimer_the_project_uses() -> None:
    """And it must not fire on the denial, or the rule would forbid the truth."""
    _assert_no_endorsement_claim(
        (
            "The State of California has not reviewed, approved, endorsed, or "
            "certified this project. The language is 'aligned to', never "
            "'approved by'."
        ).casefold(),
        "synthetic",
    )


def test_the_sites_source_is_scanned_for_claims() -> None:
    # Guard against the site source dropping out of the scan unnoticed.
    assert ROOT / "src" / "gauntlet" / "site.py" in PUBLISHED_PROSE_FILES


def test_readme_carries_the_alignment_framing_and_no_registry_badge() -> None:
    text = README.read_text(encoding="utf-8")
    assert '"aligned to", never' in text
    assert "have not\n  reviewed, approved, endorsed, or certified" in text
    for badge in ("img.shields.io", "pypi.org/project", "badge.fury.io", "PyPI version"):
        assert badge not in text, f"README implies a published package via {badge!r}"


def test_readme_inventory_block_matches_what_the_harness_emits() -> None:
    expected = render_inventory_markdown(build_inventory(builtin_suites()))
    assert _readme_block() == expected.strip(), (
        "README gate inventory is stale. Run: make inventory"
    )


def test_inventory_counts_every_gate_and_language() -> None:
    inventory = build_inventory(builtin_suites())
    assert {gate.gate for gate in inventory.gates} == set(BUILTIN_GATES)
    assert inventory.languages == ("en", "es")
    totals = inventory.totals_by_language
    assert totals["en"] > 0
    assert totals["es"] > 0
    assert inventory.total_cases == totals["en"] + totals["es"]


def test_inventory_totals_match_the_suites_themselves() -> None:
    suites = builtin_suites()
    inventory = build_inventory(suites)
    assert inventory.total_cases == sum(len(suite.cases) for suite in suites)
    assert len(inventory.gates) == len(suites)
    payload = inventory.to_dict()
    assert payload["total_gates"] == len(suites)
    assert payload["total_cases"] == inventory.total_cases


def test_inventory_describes_each_gate_from_the_mapping() -> None:
    """Every loaded gate carries a description the inventory can render.

    Two neighboring assertions were removed from this test on 2026-08-28
    because neither could fail. ``suite_version >= 1`` restates what the loader
    enforces before ``build_inventory`` sees a suite at all, and the
    ``key_version``/``golden`` equality restates what the loader sets
    unconditionally in the same pass. Both are properties of the constructor,
    not of the inventory, and are covered where they are decided, in
    tests/test_cases_schema.py. What is genuinely the inventory's own job, and
    is not enforced anywhere else, is that a loaded gate has a description to
    show; that is what remains here.
    """
    gates = build_inventory(builtin_suites()).gates
    assert len(gates) == len(BUILTIN_GATES)
    for gate in gates:
        assert gate.enforces.strip(), f"{gate.gate} has no description"


def test_language_label_falls_back_to_the_code() -> None:
    assert language_label("en") == "English"
    assert language_label("zxx") == "zxx"


def test_inventory_of_a_gate_with_no_mapping_renders_without_a_description(
    tmp_path: Path,
) -> None:
    (tmp_path / "g.yaml").write_text(
        """
suite: solo
gate: golden
version: 3
key_version: 2
threshold: 0.5
cases:
  - id: only
    language: en
    prompt: hello
    expected: hi
""",
        encoding="utf-8",
    )
    inventory = build_inventory(load_suites(tmp_path))
    rendered = render_inventory_markdown(inventory)
    assert "| `golden` | `solo` | 50% | 1 | 0 | 1 |" in rendered
    assert inventory.gates[0].key_version == 2


def test_the_coverage_sentence_adds_nothing_when_nothing_is_missing(tmp_path: Path) -> None:
    """Every defined gate counted and mapped leaves the sentence with no clauses.

    The generated block only names what the table leaves out. When it leaves
    nothing out it must not invent a gap to report, so both clauses are
    exercised in both directions.
    """
    (tmp_path / "g.yaml").write_text(
        """
suite: solo
gate: golden
version: 1
key_version: 1
threshold: 1.0
cases:
  - id: only
    language: en
    prompt: hello
    expected: hi
""",
        encoding="utf-8",
    )
    inventory = build_inventory(load_suites(tmp_path))
    complete = replace(inventory, defined_gates=("golden",))
    sentence = coverage_sentence(complete)
    assert sentence.endswith("and this table counts 1.")
    assert "not counted here" not in sentence
    assert "verified framework reference" not in sentence
    # And the other way: the real inventory does report both.
    real = build_inventory(builtin_suites())
    assert "`judge`" in coverage_sentence(real)
    assert "`tool_use`" in coverage_sentence(real)
    assert real.gates_not_counted == ("judge", "tool_use")
    assert real.gates_without_verified_reference == ("judge",)


def test_update_marked_block_replaces_only_the_block(tmp_path: Path) -> None:
    document = f"before\n\n{BEGIN_MARKER}\n\nold\n\n{END_MARKER}\n\nafter\n"
    updated = update_marked_block(document, "new")
    assert "old" not in updated
    assert "new" in updated
    assert updated.startswith("before")
    assert updated.endswith("after\n")


def test_update_marked_block_refuses_a_document_without_markers() -> None:
    with pytest.raises(InventoryError, match="does not contain the markers"):
        update_marked_block("no markers here", "new")
    with pytest.raises(InventoryError):
        update_marked_block(f"{END_MARKER}\n{BEGIN_MARKER}", "new")


def test_example_case_files_load_and_stay_bilingual() -> None:
    suites = load_suites(ROOT / "examples" / "cases")
    assert suites
    for suite in suites:
        languages = {case.language for case in suite.cases}
        assert languages == {"en", "es"}, f"{suite.name} is not bilingual"


def test_action_metadata_documents_every_input_and_output() -> None:
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    assert action["runs"]["using"] == "composite"
    for section in ("inputs", "outputs"):
        assert action[section], f"action.yml has no {section}"
        for name, spec in action[section].items():
            assert spec.get("description", "").strip(), f"{section}.{name} has no description"
    for required in ("cases", "target-url", "target-callable", "baseline", "working-directory"):
        assert required in action["inputs"]
    for required in ("passed", "gates-failed", "cases-total", "drift-newly-failing"):
        assert required in action["outputs"]


def test_action_pins_every_dependency_to_a_commit_sha() -> None:
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    steps = action["runs"]["steps"]
    used = [step["uses"] for step in steps if "uses" in step]
    assert used, "the action uses no other action; the pinning rule would be vacuous"
    for reference in used:
        _, _, pin = reference.partition("@")
        assert len(pin) == 40, f"{reference} is not pinned to a full commit SHA"
        assert all(char in "0123456789abcdef" for char in pin), f"{reference} is not a SHA"


def test_action_never_interpolates_input_into_a_shell_command() -> None:
    # Values must reach bash through env, so a crafted input cannot become code.
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    for step in action["runs"]["steps"]:
        script = step.get("run", "")
        assert "${{" not in script, f"step {step.get('name')!r} interpolates into run"


WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
GITLEAKS_CONFIG = ROOT / ".gitleaks.toml"


def test_the_workflows_were_found() -> None:
    names = {path.name for path in WORKFLOWS}
    assert {"ci.yml", "pages.yml"} <= names


def test_the_gitleaks_allowlist_stays_scoped_to_the_evidence_packs() -> None:
    """The one place a widened glob would silently disarm a scanner.

    The secret-scan job failed once, on PR #16, when gitleaks' generic-api-key
    rule matched a JSONL field named "key" sitting beside a request hash in a
    committed evidence pack. The finding was real for the rule and wrong about
    the repository, and it was resolved by renaming the field and allowlisting
    the results directories.

    An allowlist is a gate that stops covering what it names the moment its
    pattern widens, and nothing here would have gone red if the path regex
    became ``.*``. So the config is asserted to keep the default rules, and the
    pattern is run against paths on both sides of its intended boundary.
    """
    import re
    import tomllib

    config = tomllib.loads(GITLEAKS_CONFIG.read_text(encoding="utf-8"))
    assert config["extend"]["useDefault"] is True, "the default rule set must stay on"

    patterns = config["allowlist"]["paths"]
    assert len(patterns) == 1, "one scoped exception, not a growing list"
    allowed = re.compile(patterns[0])

    # Inside the exception: the committed packs the rule fires false positives on.
    for path in (
        "real_targets/permit_bearings/results/2026-08-22-judged-verdicts.jsonl",
        "real_targets/mrf_honest/results/2026-08-22-results.json",
    ):
        assert allowed.search(path), f"{path} should be allowlisted"

    # Outside it: everywhere a real credential could actually land.
    for path in (
        "src/gauntlet/judge.py",
        "tests/test_judge.py",
        ".github/workflows/ci.yml",
        "real_targets/permit_bearings/target.py",
        "real_targets/README.md",
        "examples/broken_target.py",
        ".env",
        "secrets.yaml",
    ):
        assert not allowed.search(path), f"{path} must still be scanned for secrets"


def _semgrep_command() -> str:
    """The one `semgrep scan` line in ci.yml, as written."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8"))
    commands = [
        step["run"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "semgrep scan" in str(step.get("run", ""))
    ]
    assert len(commands) == 1, f"expected exactly one semgrep invocation, found {len(commands)}"
    return str(commands[0])


def _python_roots() -> set[str]:
    """Every top-level directory under which this repository keeps a .py file.

    Derived from the tree rather than listed, so a new Python directory is a
    failure here rather than a directory nothing scans. `_NOT_OURS` excludes
    dependencies, caches and build output the same way the prose walk does.
    """
    roots = set()
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT)
        first = relative.parts[0]
        if first in _NOT_OURS or first.startswith("."):
            continue
        if len(relative.parts) == 1:
            continue
        roots.add(first)
    return roots


def test_the_sast_scope_covers_every_python_root() -> None:
    """Semgrep reads every directory holding Python, not a hand-kept subset.

    The README lists "zero Semgrep findings" among the merge-blocking floors, in
    the same sentence that says the coverage gate measures the real-target
    adapters as well as the package. The Semgrep scope did not: it named
    `src tests examples`, so `real_targets/` (the adapters that fetch public
    documents over the network, and `quotecheck.py`, where this repository's own
    audit found its flagship defect) and `tools/verify_live_site.py` were the
    Python nothing scanned. A gate whose green means "found nothing" in the code
    it read, while the claim beside it is about the repository, is the shape this
    suite exists to catch.

    Deriving the required set from the tree is the point. A hardcoded list would
    reproduce the defect the moment a new directory appeared.
    """
    command = _semgrep_command()
    _, _, targets = command.partition("--config p/python")
    scanned = set(targets.split())
    roots = _python_roots()
    assert roots, "no Python roots discovered; this check would be vacuous"
    missing = sorted(roots - scanned)
    assert not missing, (
        f"ci.yml runs Semgrep over {sorted(scanned)}, which does not include {missing}. "
        f"Every directory holding tracked Python is in scope, or the SAST floor does not "
        f"mean what README's Quality & Metrics row says it means."
    )
    # And nothing is named that does not exist, which would read as coverage the
    # scan never performed.
    for target in sorted(scanned):
        assert (ROOT / target).is_dir(), f"ci.yml scans {target!r}, which is not a directory"


def _names_this_repository(reference: str) -> bool:
    """Both forms of a reference to an action living in this repository.

    `./path` reads the action off the runner's filesystem. `$/path` is
    GitHub's self-repository syntax: the same action, resolved at the commit
    the workflow is running rather than through the workspace, so a step that
    checked something out earlier cannot decide which action runs. zizmor's
    `self-repository` audit reports the first form and accepts the second, and
    ci.yml uses `$/` for that reason.

    Neither form names a remote repository, so neither can carry a commit SHA
    and both are exempt from the pinning rule below. The exemption is only
    safe while the path stays inside the repository: `./../elsewhere` escapes
    it, and a bare `$` is not the self-repository form at all. Those fall
    through to the assertions, which refuse them for having no `@<sha>`.
    """
    if reference[:2] not in ("./", "$/"):
        return False
    return ".." not in PurePosixPath(reference[2:]).parts


@pytest.mark.parametrize(
    "reference",
    [
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "./../elsewhere",
        "$/../elsewhere",
        "$",
        "./",
        "$/",
        "./subdir",
        "$/subdir",
    ],
)
def test_the_local_reference_exemption_admits_only_paths_inside_this_repository(
    reference: str,
) -> None:
    """The exemption is the escape hatch in the rule above, so it gets its own
    test rather than being exercised only through whatever ci.yml happens to
    contain today. Widening it to accept `actions/checkout` with no pin would
    otherwise leave the pinning rule green over a workflow that pins nothing.
    """
    expected = reference in ("./", "$/", "./subdir", "$/subdir")
    assert _names_this_repository(reference) is expected


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: str(p.name))
def test_workflow_pins_every_action_to_a_commit_sha(path: Path) -> None:
    workflow = yaml.safe_load(path.read_text("utf-8"))
    pinned = 0
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            reference = step.get("uses")
            if reference is None or _names_this_repository(reference):
                continue
            _, _, pin = reference.partition("@")
            assert len(pin) == 40, f"{path.name}: {reference} is not pinned to a full commit SHA"
            assert all(char in "0123456789abcdef" for char in pin), f"{reference} is not a SHA"
            pinned += 1
    # The guard the sibling action test has and this one did not. A workflow
    # with no steps, or whose every step referenced this repository, would
    # otherwise check nothing and pass. ci.yml already has three such steps,
    # which take the `continue` branch above.
    assert pinned, f"{path.name} pins no external action; the rule would be vacuous"


def test_the_pages_workflow_grants_no_permission_it_does_not_need() -> None:
    """Empty at the top, scoped per job: the build job cannot deploy, and the
    deploy job cannot read the repository."""
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "pages.yml").read_text("utf-8"))
    assert workflow["permissions"] == {}
    jobs = workflow["jobs"]
    assert jobs["build"]["permissions"] == {"contents": "read"}
    assert jobs["deploy"]["permissions"] == {"pages": "write", "id-token": "write"}
    assert jobs["deploy"]["needs"] == "build"
    # Deploying is for the default branch only. A pull request builds and checks
    # the site in ci.yml; it never publishes.
    assert workflow[True]["push"]["branches"] == ["main"]


def test_the_pages_workflow_publishes_what_the_site_command_renders() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "pages.yml").read_text("utf-8"))
    steps = workflow["jobs"]["build"]["steps"]
    render = next(step for step in steps if "gauntlet site" in step.get("run", ""))
    assert "--out site" in render["run"]
    upload = next(step for step in steps if "upload-pages-artifact" in step.get("uses", ""))
    assert upload["with"]["path"] == "site"


def test_action_survives_a_failing_gate_long_enough_to_report_it() -> None:
    # GitHub runs composite steps under `bash -e`. A failing gate exits non-zero,
    # which would abort the step before the evidence pack explaining the failure
    # exists. The gate-running step must turn errexit off around that call.
    action = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    gates_step = next(step for step in action["runs"]["steps"] if step.get("id") == "gates")
    script = gates_step["run"]
    disable = script.index("set +e")
    invoke = script.index("uv tool run")
    capture = script.index("run_status=$?")
    restore = script.index("set -e\n", disable)
    assert disable < invoke < capture < restore, "errexit is not disabled around the run"


# ---------------------------------------------------------------------------
# Claims about coverage, checked against the thing they claim to cover.
#
# Each of these sentences was true when it was written and stopped being true
# without anything noticing: `every gate` was written when GATES held five,
# `Keep-a-Changelog` when nobody had looked at CHANGELOG.md's headings, and the
# WCAG paraphrase when nobody had asked axe which rules a tag selects. Each
# test derives the claim's truth condition rather than pinning the sentence.
# ---------------------------------------------------------------------------

CHANGELOG = ROOT / "CHANGELOG.md"
A11Y = ROOT / "tools" / "a11y.mjs"


def _standards_row(standard: str) -> str:
    prefix = f"| {standard} |"
    rows = [
        line for line in README.read_text(encoding="utf-8").splitlines() if line.startswith(prefix)
    ]
    assert len(rows) == 1, (
        f"expected one {standard!r} row in the standards table, found {len(rows)}"
    )
    return rows[0]


def _unwrapped(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


_DOCTRINE_CLAIMS = (
    "for every gate, a paired test",
    "every gate is demonstrated failing against",
    "paired with every gate",
    "every gate must be shown able to fail",
    "every gate has a paired test",
    "no gate can be passed by a target that says nothing",
    "prove each gate can fail",
    "watch each gate catch it",
    "if any gate has no defect",
    "self-test doctrine that proves every gate can fail",
)


def test_the_doctrine_is_claimed_over_no_more_gates_than_it_covers() -> None:
    """`every gate` was written when `GATES` held five and the toy covered all five.

    It holds six. `judge` needs a model and a signed calibration set, so the
    toy cannot exercise it and it has no paired defect, and the tests that
    enforce the doctrine iterate `BUILTIN_GATES`. The unqualified sentence
    outlived the fact. If a later change gives every gate in `GATES` a paired
    defect, the qualifier is free to come back out and this test passes either
    way, which is the point of deriving the condition rather than banning the
    words.
    """
    uncovered = sorted(set(GATES) - set(GATE_DEFECTS))
    if not uncovered:
        return
    offenders = [
        (path.name, claim)
        for path in PUBLISHED_PROSE_FILES
        for claim in _DOCTRINE_CLAIMS
        if claim in _unwrapped(path)
    ]
    assert not offenders, (
        f"gates with no paired toy defect: {uncovered}. "
        f"These claim the doctrine over all of them: {offenders}"
    )


_MAPPING_CLAIMS = (
    "maps each gate to the SIMM",
    "a table mapping each gate to the",
)


def test_the_mapping_is_claimed_over_no_more_gates_than_it_maps() -> None:
    """A gate with no verified reference is reported as unmapped, never linked.

    `mapping_for('judge')` is None on purpose: a model grading a model informs
    no SIMM 5305-F item that was read. The README said the mapping covered each
    gate anyway.
    """
    unmapped = sorted(gate for gate in GATES if mapping_for(gate) is None)
    if not unmapped:
        return
    offenders = [
        (path.name, claim)
        for path in PUBLISHED_PROSE_FILES
        for claim in _MAPPING_CLAIMS
        if claim in _unwrapped(path)
    ]
    assert not offenders, f"gates with no verified reference: {unmapped}; claimed by {offenders}"


def _changelog_headings() -> list[str]:
    return re.findall(r"^## +(.+?)\s*$", CHANGELOG.read_text(encoding="utf-8"), re.M)


def test_the_readme_claims_keep_a_changelog_exactly_when_the_changelog_is_one() -> None:
    """Keep a Changelog's defining structure is a section per release.

    CHANGELOG.md has exactly one `##` heading, `[Unreleased]`, at `main` and at
    the `v0.1.0` tag alike, so the release that shipped is still filed as
    unreleased. The Release & Versioning row claimed the format anyway. The
    assertion is a biconditional: add a release section and the row has to say
    so again.
    """
    released = [head for head in _changelog_headings() if "unreleased" not in head.casefold()]
    row = _standards_row("Release & Versioning")
    claims = re.search(r"(?<!not )Keep[- ]a[- ]Changelog", row) is not None
    assert claims == bool(released), (
        f"CHANGELOG.md release sections: {released or 'none'}; the README row "
        f"{'claims' if claims else 'does not claim'} Keep-a-Changelog"
    )


#: A dated Keep-a-Changelog release heading: ``[X.Y.Z] - YYYY-MM-DD``.
#: ``[Unreleased]`` carries no date and is not one.
_DATED_RELEASE = re.compile(
    r"^\[(\d+\.\d+\.\d+(?:[-+.][0-9A-Za-z.-]+)?)\]\s+-\s+\d{4}-\d{2}-\d{2}$"
)


def _dated_changelog_releases() -> list[str]:
    """Every released version the changelog records, newest first.

    Sorted by the parsed number rather than trusted to file order, so a
    section inserted in the wrong place cannot decide what "newest" means.
    """
    versions = [
        matched.group(1)
        for head in _changelog_headings()
        if (matched := _DATED_RELEASE.match(head)) is not None
    ]

    def key(version: str) -> tuple[int, ...]:
        return tuple(int(part) for part in version.split(".")[:3] if part.isdigit())

    return sorted(versions, key=key, reverse=True)


def test_the_release_row_names_the_newest_release_the_changelog_records() -> None:
    """The row said `v0.1.0` after `v0.2.0` shipped, and the existing gate could not see it.

    `test_the_readme_claims_keep_a_changelog_exactly_when_the_changelog_is_one`
    is a biconditional on whether *any* dated section exists. It was written for
    the failure where the changelog had none and the row claimed the format
    anyway, and it is right about that. It goes on passing when a second
    release lands: the set it tests is non-empty either way. So the row went on
    saying "SemVer, `v0.1.0` tagged" and describing `## [0.1.0]` as the release
    section, with `## [0.2.0] - 2026-09-07` sitting above it in the file.

    This asks the narrower question the row is actually making a claim about:
    does it name the newest release. One version, so the row does not have to
    grow a name per release, and it is the one that goes stale.

    **Deliberately not read from git.** `git tag --list` is the more direct
    source, and `.github/workflows/ci.yml` checks out at the default depth with
    no `fetch-tags`, so a tag-reading assertion would find no tags and skip in
    the run that gates a merge -- a check that cannot fail, reported as a pass.
    The changelog is in the tree and is what `release.yml` reads for notes, so
    it is measurable everywhere this suite runs. Reading tags here needs
    `fetch-depth: 0` in CI first.
    """
    releases = _dated_changelog_releases()
    if not releases:
        return

    row = _standards_row("Release & Versioning")
    newest = releases[0]
    assert newest in row, (
        f"CHANGELOG.md's newest dated release is {newest} (all: {', '.join(releases)}), and "
        f"the README's Release & Versioning row does not name it. The row states what this "
        f"project has released; naming only an older one tells a reader the newest one is "
        f"not there."
    )


def test_the_dated_release_reader_finds_what_the_changelog_holds() -> None:
    """The floor under the check above: a reader that stopped working reads as clean.

    `_dated_changelog_releases` returning an empty list makes that check return
    without asserting anything, and an empty list is exactly what a broken
    heading regex produces. This pins the two against each other -- a heading
    that is not `[Unreleased]` has to be parsed as a release -- so the reader
    cannot silently stop finding sections while the check it feeds stays green.
    """
    headings = _changelog_headings()
    assert headings, "CHANGELOG.md has no `##` headings at all; the reader is broken"
    undated = [head for head in headings if "unreleased" in head.casefold()]
    assert len(_dated_changelog_releases()) == len(headings) - len(undated), (
        f"headings {headings} did not all parse: dated releases "
        f"{_dated_changelog_releases()}, unreleased {undated}"
    )


RELEASE_WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"

#: The sentence in the Release & Versioning row that makes an existing tag
#: inert. `v0.2.0` is on `origin` and nothing has published it, and the only
#: reason a reader can be sure of that is this clause: a tag push does not
#: start `release.yml`, so the tag sitting there has run nothing. It is the
#: load-bearing half of "0.2.0 is tagged and not published", and until now
#: nothing compared it to the workflow.
README_SAYS_NO_TAG_PUSH = "never on a tag push"

#: The triggers the row names, each as the reader meets it in the row.
README_NAMES_TRIGGER = {"release": "`release: published`", "workflow_dispatch": "on dispatch"}


def _workflow_triggers(text: str) -> dict[str, object]:
    """The `on:` mapping of a workflow, whatever YAML decides to call the key.

    PyYAML implements YAML 1.1, where a bare `on` is a **boolean**, so the key
    of a workflow's trigger block loads as `True` rather than `"on"`. Reading
    `loaded["on"]` raises, and reading `loaded.get("on")` returns `None` --
    which is indistinguishable from a workflow that declares no triggers at
    all, and would make every check below pass over nothing.
    """
    loaded = yaml.safe_load(text)
    assert isinstance(loaded, dict), "the workflow did not parse as a mapping"
    triggers = loaded["on"] if "on" in loaded else loaded.get(True)
    assert isinstance(triggers, dict) and triggers, (
        f"no trigger mapping parsed out of the workflow (got {triggers!r}); every check "
        "reading it would pass over nothing"
    )
    return triggers


def _publishes_on_a_tag_push(triggers: dict[str, object]) -> bool:
    """Does a `git push` of a tag start this workflow?

    Membership, never `is None`: `push:` with nothing under it is a declared
    trigger whose body is `None`, and `push:` with only `branches:` is a
    declared trigger that no tag reaches. The three states are different and
    the middle one is the dangerous one -- a bare `push:` fires on every tag
    there is.
    """
    if "push" not in triggers:
        return False
    body = triggers["push"]
    if body is None:
        return True
    assert isinstance(body, dict), f"push: parsed as {body!r}, which this check cannot read"
    return "tags" in body or "tags-ignore" in body


def test_the_readme_says_a_tag_push_starts_nothing_exactly_while_that_is_true() -> None:
    """The sentence that makes `v0.2.0` inert, held to the workflow that makes it inert.

    The row states four facts about 0.2.0 and this is the one a reader can
    check from the tree: `release.yml` never runs on a tag push. It is why the
    tag can sit on `origin` having uploaded nothing, and why publishing the
    GitHub Release -- not cutting the tag -- is the irreversible step.

    Nothing gated it. Adding `push: {tags: ["v*"]}` to the workflow makes the
    tag live, makes this sentence false, and reddens no test: the release-tag
    gate proves the *signature* checks are reachable and the publishing jobs
    wait for them, and says nothing about which events reach them at all.

    Two-directional, like the changelog row above it: the clause is required
    while no tag-push trigger is declared and refused once one is, so a repo
    that deliberately publishes from a tag cannot leave the sentence behind.
    """
    triggers = _workflow_triggers(RELEASE_WORKFLOW.read_text(encoding="utf-8"))
    row = _standards_row("Release & Versioning")

    if _publishes_on_a_tag_push(triggers):
        assert README_SAYS_NO_TAG_PUSH not in row, (
            f".github/workflows/release.yml now declares a tag-push trigger "
            f"({triggers.get('push')!r}), so pushing a tag publishes. The README's Release & "
            f"Versioning row still says {README_SAYS_NO_TAG_PUSH!r}, which tells a reader an "
            "existing tag has run nothing."
        )
        return

    assert README_SAYS_NO_TAG_PUSH in row, (
        f"release.yml declares triggers {sorted(map(str, triggers))} and none of them is a "
        f"tag push, and the README's Release & Versioning row no longer says "
        f"{README_SAYS_NO_TAG_PUSH!r}. That clause is what tells a reader the tags already on "
        "origin have published nothing."
    )
    for trigger, named in README_NAMES_TRIGGER.items():
        declares = "declares" if trigger in triggers else "does not declare"
        names = "names" if named in row else "does not name"
        assert (trigger in triggers) == (named in row), (
            f"release.yml {declares} the {trigger!r} trigger and the README row {names} it "
            f"as {named!r}. The row is what a reader consults to find out how a release starts."
        )
    assert set(map(str, triggers)) <= set(README_NAMES_TRIGGER), (
        f"release.yml declares a trigger the README row does not describe: "
        f"{sorted(set(map(str, triggers)) - set(README_NAMES_TRIGGER))}. Every way this "
        "workflow can start is a way a publish can start."
    )


@pytest.mark.parametrize(
    ("declared", "expected"),
    [
        ("on:\n  release:\n    types: [published]\n  workflow_dispatch:\n", False),
        ("on:\n  push:\n    tags: ['v*']\n", True),
        ("on:\n  push:\n", True),
        ("on:\n  push:\n    branches: [main]\n", False),
        ("'on':\n  push:\n    tags: ['v*']\n", True),
    ],
)
def test_the_tag_push_reader_answers_both_ways(declared: str, expected: bool) -> None:
    """The check above can only ever exercise one branch of itself here.

    This workflow declares no tag-push trigger, so the live call returns
    `False` every time -- and `False` is also what a reader that had stopped
    understanding the file would return. Handing it workflows that declare one
    is what separates the two, and it costs five strings.

    The `push:` with an empty body is the case worth having: it is a declared
    trigger whose value is `None`, so any reader written as `if push is None`
    calls it absent and every tag in the repository starts a publish. The
    quoted `'on'` key is the other: YAML 1.1 turns a bare `on` into `True`, and
    a file that quotes it does not, so a reader that handles only one of the
    two silently stops reading half the workflows it is pointed at.
    """
    assert (
        _publishes_on_a_tag_push(_workflow_triggers(declared + "jobs:\n  a:\n    steps: []\n"))
        is expected
    )


def _a11y_list(name: str) -> tuple[str, ...]:
    """Read one string list out of tools/a11y.mjs, so the docs cannot restate it."""
    block = re.search(
        rf"{name}\s*=\s*(?:new Set\()?\[(.*?)\]", A11Y.read_text(encoding="utf-8"), re.S
    )
    assert block is not None, f"tools/a11y.mjs no longer defines {name}"
    values = tuple(re.findall(r'"([^"]+)"', block.group(1)))
    assert values, f"{name} in tools/a11y.mjs parsed as empty; the reader is broken"
    return values


def test_the_readme_names_the_axe_tags_the_gate_configures() -> None:
    """The gate runs tags, not WCAG versions, and the README now says which.

    "the WCAG 2.0/2.1/2.2 A and AA rule sets" claimed a level the tag list
    cannot select: axe-core publishes no `wcag22a` tag at all. Naming the tags
    keeps the claim the same size as the configuration, and `tools/a11y.mjs`
    exits non-zero on a configured tag that selects no rule.
    """
    readme = _unwrapped(README)
    for tag in _a11y_list("TAGS"):
        assert f"`{tag}`" in readme, f"README does not name the configured axe tag {tag}"
    assert "WCAG 2.0/2.1/2.2 A and AA rule sets" not in _standards_row("Accessibility")


def test_the_contrast_claim_matches_what_axe_is_allowed_to_report() -> None:
    """Contrast is measured once, and the README said it was measured again.

    `tools/a11y.mjs` discards `color-contrast` because jsdom paints no pixels,
    so axe never reports it and `tests/test_site.py` is the only place contrast
    is measured. Both documents now name the discarded rules.
    """
    discarded = _a11y_list("NEEDS_A_RENDERER")
    readme = _unwrapped(README)
    for rule in discarded:
        assert f"`{rule}`" in readme, f"README does not name the discarded rule {rule}"
    if "color-contrast" in discarded:
        assert "Color contrast is measured once, not twice." in readme
        assert "color contrast in both themes are measured again" not in readme.casefold()
        assert "structure and contrast checked again in `make verify`" not in readme.casefold()
    else:
        assert "measured once, not twice" not in readme
