"""The documentation site, rendered from the harness rather than typed out.

Three rules govern this module, and they are the same rules the rest of the
project runs on.

**Counts are counted.** Every number the site prints about the gates comes from
:func:`gauntlet.inventory.build_inventory` over the suites the harness actually
loads, which is the same function ``gauntlet inventory`` and ``make inventory``
use. There is no checked-in copy of the table for a suite change to leave
behind.

**Excerpts are real.** The evidence-pack excerpts on the site are produced at
build time by running the built-in suites against the in-repo toy target, once
healthy and once with a named defect injected, and rendering the result through
:func:`gauntlet.report.render_markdown`. They are output, not illustration.

**Claims stay inside the mapping.** The alignment notice, the sources read, the
identifiers deliberately omitted, and the per-gate framework references are read
from :mod:`gauntlet.mapping`, which cites only identifiers that were read
against their source. The site cannot cite an identifier the mapping refuses to.

The build is deterministic: no clock is consulted unless a generated-on date is
passed in, and the same commit renders byte-identical pages.
"""

from __future__ import annotations

import html
import json
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import metadata as distribution_metadata
from pathlib import Path

import yaml

from gauntlet import analytics
from gauntlet.cases import builtin_suites
from gauntlet.drift import results_digest
from gauntlet.evidence import (
    ALIGNMENT_NOTICE,
    CLEAN_RUN_CAVEAT,
    NOT_ESTABLISHED,
    build_evidence_pack,
)
from gauntlet.gates import run_suite
from gauntlet.inventory import Inventory, build_inventory, coverage_sentence, language_label
from gauntlet.mapping import (
    GATE_MAPPINGS,
    INFORMS_MEANING,
    SELF_TEST_DOCTRINE,
    SOURCES,
    UNVERIFIED_IDENTIFIERS,
    GateMapping,
)
from gauntlet.regression_demo import build_regression_bundle
from gauntlet.regression_html import (
    blocking_otel_excerpt,
    dimension_rows,
    evidence_json_diff_excerpt,
    extract_otel_spans,
    gate_drift_rows,
    otel_span_table_rows,
    render_evidence_diff_viewer,
    render_otel_waterfall_svg,
    vital_signs_telemetry_rows,
)
from gauntlet.report import render_markdown
from gauntlet.results import RunResult, run_summary_lines
from gauntlet.toy import GATE_DEFECTS, ToyRag
from gauntlet.toy.target import defects_named

REPO_URL = "https://github.com/ChelseaKR/gauntlet"

# Where these pages are served from, in full, including the project path.
#
# GitHub Pages serves this repository at a path on an origin five sibling
# projects also publish under, and https://chelseakr.github.io/ is itself a
# 404. So a canonical or an og:url naming the bare origin would not be a
# shorter way of saying the same thing: it would tell a crawler that six
# unrelated projects are one page. Every absolute self-reference below carries
# `/gauntlet/`, and tests/test_site.py fails on one that does not.
SITE_URL = "https://chelseakr.github.io/gauntlet/"

SITE_NAME = "Gauntlet"

# The language these pages are written in. Named once because it is now stated
# twice about the same document -- on the root element, where a screen reader
# reads it, and in the structured data, where a crawler does -- and a page that
# answers "what language is this" two different ways has answered nothing.
PAGE_LANG = "en"

# The name of the distribution this package is installed as.
#
# The structured data's software node reads its name, its one-line description
# and its links out of that installed distribution rather than restating them,
# because pyproject.toml already says all three for the benefit of the PyPI
# page and a second copy here is a second thing to keep in step. Read from the
# installed metadata rather than from pyproject.toml for the reason ASSETS is
# a package path: `gauntlet site` has to work from a wheel, where there is no
# repository to read a source file out of. tests/test_site.py holds the
# installed metadata against pyproject.toml, so a stale environment is a
# failure rather than a quietly older sentence on the published page.
DISTRIBUTION = "gauntlet-evals"

# The card a share of any of these pages unfurls into.
#
# It is a file, not markup, so it lives in the package and the build copies it
# beside the pages: `gauntlet site` has to work from an installed wheel, where
# there is no repository to read an asset out of. ASSETS is inside src/gauntlet
# for that reason, and hatchling ships it.
#
# The URL has to be absolute and it has to carry /gauntlet/, for the same
# reason every other self-reference here does: a crawler resolving a card has
# no document to resolve a relative reference against, and the bare origin is
# five other projects and a 404.
#
# The card says the project name and one sentence and no numbers. Every number
# these pages print is counted from the suites that load; a figure painted into
# a PNG is a claim nothing recounts, free to drift the moment a suite changes,
# which is the failure this repository exists to argue against.
ASSETS = Path(__file__).resolve().parent / "assets"
SITE_IMAGE = "social-card.png"
SITE_IMAGE_URL = SITE_URL + SITE_IMAGE
SITE_IMAGE_ALT = (
    "Gauntlet, and the line: merge-blocking evaluation gates for generative AI features."
)

SITE_DESCRIPTION = (
    "Documentation for Gauntlet: CI-runnable evaluation gates for generative AI "
    "features, with an evidence pack aligned to California's published GenAI risk "
    "and procurement framework."
)

# One description per page, said in that page's own terms.
#
# All five pages used to carry SITE_DESCRIPTION, which meant a search result or
# a share card for the California mapping and one for the GitHub Action were the
# same sentence. That is not only a duplicate-content problem; it is the site
# declining to say what any individual page is about, on a site whose whole
# argument is that a claim should be specific enough to check.
#
# Every sentence here is assembled from headings and prose already on the page
# it describes. None of them states a count: the gate counts on gates.html are
# counted from the suites that load, so a number repeated here would be a second
# copy nothing derives, free to drift the moment a suite changes. The California
# sentence keeps the mapping's own verb, "cross-referenced to", because
# "aligned to" is the strongest word the project allows itself and
# tests/test_site.py enumerates the ones it does not.
PAGE_DESCRIPTIONS: dict[str, str] = {
    "index.html": (
        "Gauntlet runs YAML-driven evaluation gate suites against an HTTP endpoint or "
        "a Python callable, fails the build when a gate fails, and emits the run as a "
        "versioned JSON pack and as a document a reviewer can read."
    ),
    "gates.html": (
        "What the built-in gate inventory ships, what each gate enforces, the named "
        "toy defects every built-in gate has to catch, and the request and response contract a "
        "target has to meet."
    ),
    "evidence.html": (
        "What a run emits, in both of its forms: an excerpt from a failing run against "
        "the in-repo toy target, the guardrails that make a pack state what it does "
        "not establish, and the digest of what the run observed."
    ),
    "regression.html": (
        "A deterministic pull-request regression caught before merge: comparing baseline "
        "and candidate JSON evidence packs, AI Vital Signs deltas, and OpenTelemetry OTLP "
        "tool-call span traces."
    ),
    "california.html": (
        "How gate outcomes are cross-referenced to California's published GenAI risk "
        "and procurement framework, the limits that mapping enforces on itself, the "
        "sources read, and the identifiers omitted because they could not be verified."
    ),
    "action.html": (
        "Using the composite GitHub Action from another repository: the workflow to "
        "copy, its inputs and its outputs, all read out of action.yml while this page "
        "was built."
    ),
    "privacy.html": "What this site collects about visitors, and how to opt out.",
}

PACKAGE_NOTICE = (
    "The harness is published to PyPI as gauntlet-evals, from the tagged release. The "
    "GitHub Action is not on any package registry: pin it to a commit SHA."
)

EXCERPT_DEFECT = "drop_citations"


# ---------------------------------------------------------------------------
# Palette. Held as data so contrast is arithmetic a test can do without a
# browser: tests/test_site.py measures every pair the stylesheet puts together,
# in both themes, against the WCAG 2.2 thresholds.
# ---------------------------------------------------------------------------

LIGHT: dict[str, str] = {
    "surface": "#fbfbf9",
    "surface-raised": "#ffffff",
    "rule": "#e0ded6",
    "rule-strong": "#87857b",
    "ink": "#15150f",
    "ink-2": "#494842",
    "ink-3": "#5f5d56",
    "accent": "#14509c",
    "notice-bg": "#f2efe6",
    "code-bg": "#f5f4ef",
    "danger": "#9e1c1c",
    "danger-bg": "#fdf0f0",
    "ok": "#165b33",
    "ok-bg": "#eef7f1",
}
"""The light palette, one token per role."""

DARK: dict[str, str] = {
    "surface": "#16161a",
    "surface-raised": "#1f1f24",
    "rule": "#33333a",
    "rule-strong": "#757583",
    "ink": "#f6f6f3",
    "ink-2": "#c4c3bb",
    "ink-3": "#a6a49b",
    "accent": "#93bcf5",
    "notice-bg": "#22222a",
    "code-bg": "#1c1c21",
    "danger": "#ff9b9b",
    "danger-bg": "#2b181a",
    "ok": "#7ee2a8",
    "ok-bg": "#15271d",
}
"""The dark palette. Same token names, so no rule needs to know the theme."""


def tokens(palette: Mapping[str, str], *, indent: str = "  ") -> str:
    """One palette as custom-property declarations, in a fixed order."""
    return "".join(f"{indent}--{name}: {value};\n" for name, value in palette.items())


STYLESHEET = (
    f""":root {{
  color-scheme: light;
{tokens(LIGHT)}}}
@media (prefers-color-scheme: dark) {{
  :root:not([data-theme="light"]) {{
    color-scheme: dark;
{tokens(DARK, indent="    ")}  }}
}}
:root[data-theme="dark"] {{
  color-scheme: dark;
{tokens(DARK)}}}
"""
    + """
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0;
  background: var(--surface);
  color: var(--ink);
  font: 400 17px/1.6 ui-sans-serif, system-ui, "Segoe UI", Helvetica, Arial, sans-serif;
}
.wrap { max-width: 58rem; margin: 0 auto; padding: 0 1.4rem 4rem; }
a { color: var(--accent); }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.skip-link {
  position: absolute; left: -9999px; top: 0; z-index: 2;
  background: var(--surface-raised); color: var(--accent);
  padding: .6rem 1rem; border: 1px solid var(--rule-strong);
}
.skip-link:focus { left: .5rem; top: .5rem; }
h1 { font-size: 2.1rem; line-height: 1.15; letter-spacing: -0.02em; margin: 2.4rem 0 .6rem; }
h2 {
  font-size: 1.35rem; letter-spacing: -0.01em; margin: 3rem 0 .5rem;
  padding-top: 1.4rem; border-top: 1px solid var(--rule);
}
h3 { font-size: 1.04rem; margin: 1.8rem 0 .4rem; }
p, li { max-width: 44rem; }
.standfirst { font-size: 1.14rem; color: var(--ink-2); }
.eyebrow {
  font-size: .74rem; letter-spacing: .13em; text-transform: uppercase;
  color: var(--ink-3); margin: 0;
}
nav.site { border-bottom: 1px solid var(--rule); background: var(--surface-raised); }
nav.site .wrap { display: flex; flex-wrap: wrap; align-items: baseline; gap: .4rem 1.1rem; padding: .9rem 1.4rem; }
nav.site .mark { font-weight: 700; letter-spacing: .05em; text-transform: uppercase; font-size: .8rem; }
nav.site a { text-decoration: none; font-size: .92rem; }
nav.site a:hover, nav.site a:focus { text-decoration: underline; }
nav.site a[aria-current="page"] { color: var(--ink); font-weight: 600; text-decoration: underline; }
.notice {
  margin: 1.6rem 0; padding: 1rem 1.2rem; background: var(--notice-bg);
  border: 1px solid var(--rule-strong); border-left-width: 4px;
}
.notice p { margin: 0; max-width: none; }
.notice p + p { margin-top: .6rem; }
.notice .label { font-weight: 700; }
.not-list { padding-left: 1.1rem; }
.not-list > li { margin-bottom: .7rem; }
.scroll { overflow-x: auto; border: 1px solid var(--rule); background: var(--surface-raised); margin: 1.2rem 0; }
table { border-collapse: collapse; width: 100%; font-size: .93rem; }
caption {
  text-align: left; padding: .7rem .8rem; color: var(--ink-2);
  border-bottom: 1px solid var(--rule); font-size: .88rem;
}
th, td { padding: .55rem .8rem; border-bottom: 1px solid var(--rule); vertical-align: top; text-align: left; }
thead th { color: var(--ink-3); font-weight: 600; font-size: .8rem; letter-spacing: .02em; }
tbody th { font-weight: 600; }
tbody tr:last-child th, tbody tr:last-child td { border-bottom: 0; }
td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
code { font-size: .88em; background: var(--code-bg); padding: .1rem .28rem; border-radius: 2px; }
pre {
  overflow-x: auto; background: var(--code-bg); border: 1px solid var(--rule);
  padding: .9rem 1rem; font-size: .84rem; line-height: 1.5; margin: 1.1rem 0;
}
pre code { background: none; padding: 0; font-size: 1em; }
.cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(15rem, 1fr)); gap: 1rem; padding: 0; margin: 1.6rem 0; list-style: none; }
.cards li { border: 1px solid var(--rule); background: var(--surface-raised); padding: 1rem 1.1rem 1.1rem; max-width: none; }
.cards h3 { margin: 0 0 .3rem; font-size: 1rem; }
.cards p { font-size: .9rem; color: var(--ink-2); margin: 0; }
footer.site { border-top: 1px solid var(--rule); margin-top: 3.4rem; padding-top: 1.4rem; font-size: .86rem; color: var(--ink-2); }
footer.site p { max-width: 46rem; }
.link-button {
  font: inherit; color: var(--accent); background: none; border: 0; padding: 0;
  text-decoration: underline; cursor: pointer;
}
.badge {
  display: inline-block; padding: .1rem .45rem; border-radius: 3px;
  font-size: .78rem; font-weight: 700; letter-spacing: .02em; vertical-align: baseline;
}
.badge-pass { color: var(--ok); background: var(--ok-bg); border: 1px solid var(--ok); }
.badge-fail { color: var(--danger); background: var(--danger-bg); border: 1px solid var(--danger); }
.diff-viewer { margin: 1.4rem 0; }
fieldset.filter-bar {
  border: 1px solid var(--rule-strong); background: var(--surface-raised);
  padding: .8rem 1rem 1rem; margin: 0 0 1.1rem;
  display: flex; flex-wrap: wrap; gap: .6rem 1.2rem; align-items: center;
}
fieldset.filter-bar legend {
  font-size: .84rem; font-weight: 600; color: var(--ink-2); padding: 0 .35rem;
}
.filter-choice { display: inline-flex; align-items: center; gap: .4rem; font-size: .92rem; }
.filter-choice input { accent-color: var(--accent); cursor: pointer; }
.filter-choice label { cursor: pointer; color: var(--ink); font-weight: 500; }
.diff-viewer:has(#filter-regressions:checked) .case-unchanged { display: none; }
.diff-viewer:has(#filter-unchanged:checked) .case-regressed { display: none; }
details.case-card {
  border: 1px solid var(--rule); background: var(--surface-raised);
  margin: 0 0 .85rem; padding: .65rem .9rem;
}
details.case-regressed { border-color: var(--danger); border-left-width: 4px; }
summary.case-summary { cursor: pointer; font-weight: 600; font-size: .93rem; line-height: 1.5; }
.case-lang { color: var(--ink-3); font-weight: 400; }
.case-body { margin-top: .6rem; }
.waterfall-wrap {
  overflow-x: auto; border: 1px solid var(--rule); background: var(--surface-raised);
  margin: 1.2rem 0; padding: .6rem;
}
svg.waterfall { display: block; width: 100%; min-width: 52rem; height: auto; }
.wf-grid { stroke: var(--rule); stroke-width: 1; }
.wf-axis { fill: var(--ink-3); font-size: 11px; font-weight: 600; }
.wf-label {
  fill: var(--ink); font-size: 12px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.wf-bar-ok { fill: var(--ok-bg); stroke: var(--ok); stroke-width: 1.2; }
.wf-bar-fail { fill: var(--danger-bg); stroke: var(--danger); stroke-width: 1.4; }
.wf-bar-harm { fill: var(--danger); stroke: var(--danger); stroke-width: 1.4; }
.wf-tag-ok { fill: var(--ok); font-size: 11px; font-weight: 600; }
.wf-tag-fail { fill: var(--danger); font-size: 11px; font-weight: 700; }
"""
)


# ---------------------------------------------------------------------------
# Small HTML helpers
# ---------------------------------------------------------------------------


def esc(text: str) -> str:
    return html.escape(text, quote=True)


@dataclass(frozen=True)
class Column:
    """One column: its heading, and whether it holds a number."""

    label: str
    numeric: bool = False


@dataclass(frozen=True)
class Table:
    """A data table. Every row is headed by the thing the row is about."""

    slug: str
    caption: str
    columns: tuple[Column, ...]
    rows: tuple[tuple[str, ...], ...]


def render_table(table: Table) -> str:
    """Render a table with a caption, scoped headers, and a keyboard-reachable
    scroll container named by that caption."""
    caption_id = f"cap-{table.slug}"
    head = "".join(
        f'<th scope="col"{' class="num"' if column.numeric else ""}>{esc(column.label)}</th>'
        for column in table.columns
    )
    body = []
    for row in table.rows:
        cells = [f'<th scope="row">{row[0]}</th>']
        cells += [
            f"<td{' class="num"' if column.numeric else ''}>{cell}</td>"
            for column, cell in zip(table.columns[1:], row[1:], strict=True)
        ]
        body.append("<tr>" + "".join(cells) + "</tr>")
    return (
        f'<div class="scroll" tabindex="0" role="group" aria-labelledby="{caption_id}">'
        f'<table><caption id="{caption_id}">{esc(table.caption)}</caption>'
        f"<thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></div>"
    )


def code_block(text: str, *, language: str = "") -> str:
    label = f' data-language="{esc(language)}"' if language else ""
    return f"<pre{label}><code>{esc(text.strip())}</code></pre>"


def paragraphs(*texts: str) -> str:
    return "".join(f"<p>{text}</p>" for text in texts)


def bullets(items: Sequence[str], *, css_class: str = "") -> str:
    attribute = f' class="{css_class}"' if css_class else ""
    return f'<ul{attribute} role="list">' + "".join(f"<li>{item}</li>" for item in items) + "</ul>"


def notice(label: str, *texts: str) -> str:
    body = "".join(
        f"<p>{f'<span class="label">{esc(label)}</span> ' if index == 0 else ''}{text}</p>"
        for index, text in enumerate(texts)
    )
    return f'<div class="notice">{body}</div>'


# ---------------------------------------------------------------------------
# What the page is, said once more for a reader that is not a person
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Package:
    """What the installed distribution says about itself."""

    name: str
    description: str
    homepage: str
    repository: str


def package() -> Package:
    """The installed distribution's own metadata.

    `importlib.metadata` reads the metadata the build backend wrote out of
    `[project]`, so this is pyproject.toml speaking through the install rather
    than a paraphrase of it, and it works from a wheel where the source file is
    not there to read.

    Absent fields are refused rather than rendered. `Message.__getitem__`
    returns `None` for a header that is not there, so an unguarded read would
    publish the string "None" as this project's description: a value invented
    to fill a slot, which is the defect this repository exists to complain
    about. A build that cannot say what the package is fails here instead.
    """
    meta = distribution_metadata(DISTRIBUTION)
    stated: dict[str, str] = {}
    for field in ("Name", "Summary"):
        value = meta[field]
        if not value:
            raise LookupError(
                f"the installed {DISTRIBUTION} metadata states no {field}, so the pages "
                f"cannot say what this package is without inventing it; re-run `uv sync`"
            )
        stated[field] = str(value)
    urls: dict[str, str] = {}
    for entry in meta.get_all("Project-URL") or []:
        label, _, url = str(entry).partition(",")
        urls[label.strip()] = url.strip()
    for label in ("Homepage", "Repository"):
        if not urls.get(label):
            raise LookupError(
                f"the installed {DISTRIBUTION} metadata states no {label} project URL, "
                f"so the pages cannot say where this package lives; re-run `uv sync`"
            )
    return Package(
        name=stated["Name"],
        description=stated["Summary"],
        homepage=urls["Homepage"],
        repository=urls["Repository"],
    )


def card_dimensions() -> tuple[int, int]:
    """The card's width and height, read out of the PNG's own IHDR chunk.

    The head states the card's size so a preview consumer can reserve space
    before the image arrives, and the image node in the structured data states
    it again. Both numbers used to be typed into the template, which made them
    a claim *about* a file rather than a reading *of* it: re-render the card at
    another size and every page would go on announcing the old one, with
    nothing red. Reading the file is the same statement with nothing left to
    keep in step.

    IHDR is the first chunk of every PNG, and its width and height are
    big-endian 32-bit fields at fixed offsets 16 and 20.
    """
    source = ASSETS / SITE_IMAGE
    if not source.is_file():
        raise FileNotFoundError(
            f"{source} is missing, so every page would name a card that is not published"
        )
    header = source.read_bytes()[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{source} is not a PNG, so the head cannot state its size")
    return int.from_bytes(header[16:20], "big"), int.from_bytes(header[20:24], "big")


def structured_data(
    *, canonical: str, title: str, description: str, card_width: int, card_height: int
) -> str:
    """A schema.org description of what this page is and what it is about.

    Nothing here is typed twice. Every value is read back out of the same
    constant, tag or file that renders the visible head, so the claim a crawler
    reads and the claim a person reads cannot disagree: the page node's `name`
    is the `<title>`, its `description` is the `<meta name=description>`, its
    `url` is the canonical, the image node's dimensions are the ones read off
    the committed PNG, and the software node's name, sentence and links are the
    installed distribution's own metadata.

    What is deliberately absent is as much the point as what is here. There is
    no `Dataset` node, no `distribution`, and no DCAT vocabulary. A dataset
    descriptor is not a description, it is an invitation: it exists so that
    dataset search engines and open-data catalogs harvest the thing it names
    and list it as a dataset of record, and a catalog listing is far easier to
    acquire than to withdraw. This project emits evaluation packs about a
    project's own deployed feature and cross-references them to a published
    state framework; whether any of that should solicit that indexing is an
    open question with an owner's name on it, and it is not answered by adding
    the markup quietly. Saying "this page is about a piece of software" asks
    for none of it, and needs no such decision.

    There is no `softwareVersion` either, though the installed metadata has
    one. These pages are built from `main` on every deploy, and `main` carries
    the version being *prepared*; the index carries the last one released, and
    the two have differed for most of this project's life. A version field here
    would therefore state, to every consumer that reads structured data and to
    nobody in a position to see it was wrong, a release that does not exist
    yet. A number published where the real one was unavailable is the failure
    this harness exists to catch in other people's features.
    """
    dist = package()
    website_id = SITE_URL + "#website"
    image_id = SITE_IMAGE_URL
    software_id = REPO_URL + "#software"
    payload = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "WebSite",
                "@id": website_id,
                "url": SITE_URL,
                "name": SITE_NAME,
                "description": SITE_DESCRIPTION,
                "inLanguage": PAGE_LANG,
            },
            {
                "@type": "WebPage",
                "@id": canonical + "#webpage",
                "url": canonical,
                "name": title,
                "description": description,
                "inLanguage": PAGE_LANG,
                "isPartOf": {"@id": website_id},
                "primaryImageOfPage": {"@id": image_id},
                "about": {"@id": software_id},
            },
            {
                "@type": "ImageObject",
                "@id": image_id,
                "url": SITE_IMAGE_URL,
                "width": card_width,
                "height": card_height,
                "caption": SITE_IMAGE_ALT,
            },
            {
                "@type": "SoftwareApplication",
                "@id": software_id,
                "name": SITE_NAME,
                "alternateName": dist.name,
                "description": dist.description,
                "applicationCategory": "DeveloperApplication",
                "url": dist.homepage,
                "codeRepository": dist.repository,
                "inLanguage": PAGE_LANG,
            },
        ],
    }
    # `</script` inside a JSON string ends the element as far as an HTML parser
    # is concerned, whatever JSON thinks. Escaping the three characters that can
    # begin markup keeps the block inert without changing what it decodes to,
    # which is all any consumer of this actually reads.
    return (
        json.dumps(payload, ensure_ascii=False, indent=2)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
    )


# ---------------------------------------------------------------------------
# The page skeleton
# ---------------------------------------------------------------------------

PAGES: tuple[tuple[str, str, str], ...] = (
    ("index.html", "Overview", "index"),
    ("gates.html", "Gates", "gates"),
    ("evidence.html", "Evidence pack", "evidence"),
    ("regression.html", "PR regression", "regression"),
    ("california.html", "California mapping", "california"),
    ("action.html", "GitHub Action", "action"),
    ("privacy.html", "Privacy", "privacy"),
)


def page(
    *,
    title: str,
    body: str,
    active: str,
    filename: str,
    description: str,
    generated: str = "",
    ga4_id: str | None = analytics.GA4_MEASUREMENT_ID,
) -> str:
    # The page's own address, project path included. index.html is the
    # directory, so it is served at /gauntlet/ rather than /gauntlet/index.html
    # and its canonical says so: two URLs for one page is the duplicate a
    # canonical exists to resolve, not one to introduce.
    canonical = SITE_URL if filename == "index.html" else SITE_URL + filename
    links = "".join(
        f'<a href="{href}"{' aria-current="page"' if key == active else ""}>{esc(label)}</a>'
        for href, label, key in PAGES
    )
    built = (
        f"<p>Built on {esc(generated)} from the repository at that revision.</p>"
        if generated
        else ""
    )
    card_width, card_height = card_dimensions()
    described = structured_data(
        canonical=canonical,
        title=title,
        description=description,
        card_width=card_width,
        card_height=card_height,
    )
    return f"""<!doctype html>
<html lang="{PAGE_LANG}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)}</title>
<meta name="description" content="{esc(description)}">
<link rel="canonical" href="{esc(canonical)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="{esc(SITE_NAME)}">
<meta property="og:url" content="{esc(canonical)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:image" content="{esc(SITE_IMAGE_URL)}">
<meta property="og:image:width" content="{card_width}">
<meta property="og:image:height" content="{card_height}">
<meta property="og:image:alt" content="{esc(SITE_IMAGE_ALT)}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="{esc(SITE_IMAGE_URL)}">
<script type="application/ld+json">{described}</script>
{analytics.head_snippet(ga4_id)}<style>{STYLESHEET}</style>
</head>
<body>
<a class="skip-link" href="#content">Skip to the content</a>
<nav class="site" aria-label="Documentation sections"><div class="wrap"><span class="mark">Gauntlet</span>{links}</div></nav>
<div class="wrap">
<main id="content">
{body}
</main>
<footer class="site">
<p>{esc(ALIGNMENT_NOTICE)}</p>
<p>{esc(PACKAGE_NOTICE)}</p>
<p>These pages are generated from the harness by <code>gauntlet site</code>: the gate
counts are counted from the suites that load, and the evidence excerpts are output from
runs made while the pages were built. Source at
<a href="{REPO_URL}">{esc(REPO_URL)}</a>. Apache-2.0.</p>
{analytics.footer_note(ga4_id)}
{built}
</footer>
</div>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------


def index_page(inventory: Inventory) -> str:
    counted = (
        f"{len(inventory.gates)} gates and {inventory.total_cases} cases, "
        f"counted from the suites the harness loads"
    )
    what_it_is_not = bullets(
        [
            "<strong>Not a compliance certification.</strong> The language is "
            '"aligned to", never "approved by" or "compliant with". The State of '
            "California, the California Department of Technology, and the Department of "
            "General Services have not reviewed, approved, endorsed, or certified this "
            "project or anything it emits.",
            "<strong>Not a model benchmark.</strong> A gate result describes one deployed "
            "feature in its context: prompts, retrieval, guardrails, routing. It says "
            "nothing about a foundation model in the abstract.",
            "<strong>Not a red-team service.</strong> It is the fixture that keeps "
            "red-team findings regression-tested after the exercise ends.",
            "<strong>Not a way to verify an honest target.</strong> Grounding identifiers "
            "are checked against the context the target <em>claims</em> to have retrieved. "
            "A dishonest target is out of scope, and every evidence pack says so on its "
            "face.",
        ],
        css_class="not-list",
    )
    return "".join(
        [
            '<p class="eyebrow">Documentation</p>',
            "<h1>Gauntlet</h1>",
            '<p class="standfirst">Merge-blocking evaluation gates for generative AI '
            "features, plus an evidence pack that cross-references what the gates found "
            "to California's published GenAI risk and procurement framework.</p>",
            '<h2 id="what-it-is">What it is</h2>',
            paragraphs(
                "Gauntlet runs YAML-driven gate suites against any HTTP endpoint or Python "
                "callable, fails the build when a gate fails, and emits the run in two "
                "forms: a versioned JSON pack a machine can diff, and a document a "
                "reviewer can attach to a risk assessment.",
                f"The built-in suites carry {esc(counted)}. It depends on no model vendor, "
                "reaches the network only where the operator points it at an HTTP target, "
                "and ships a deliberately breakable toy target so a reviewer can watch "
                "each built-in gate fail on purpose.",
            ),
            '<h2 id="what-it-is-not">What it is not</h2>',
            what_it_is_not,
            notice(
                "Alignment, not approval.",
                "Aligned to, not approved or endorsed by, the State of California. "
                'The <a href="california.html">California mapping page</a> sets out what '
                "the mapping claims, what it refuses to claim, and which identifiers were "
                "deliberately left out of it.",
            ),
            '<h2 id="quickstart">Quickstart</h2>',
            "<h3>Install</h3>",
            paragraphs(esc(PACKAGE_NOTICE)),
            code_block(
                "pip install gauntlet-evals\n"
                "\n"
                "# The built-in bilingual suites against the in-repo toy target.\n"
                "gauntlet run --out results.json\n"
                "\n"
                f"# Or from a checkout: git clone {REPO_URL} && cd gauntlet && uv sync",
                language="sh",
            ),
            "<h3>Write a case file</h3>",
            paragraphs(
                "Case files are YAML, one gate per file. The loader is strict: unknown "
                "keys, unknown enum values, duplicate ids, and malformed YAML are rejected "
                "with a located error rather than silently skewing a result. English and "
                "Spanish cases are peers, added and changed together.",
            ),
            code_block(
                """
suite: my-grounding
gate: grounding          # grounding | adversarial | refusal | false_positive | golden
version: 1               # bump when the suite changes
threshold: 1.0           # fraction of cases that must pass
cases:
  - id: gnd-en-hours
    language: en
    prompt: What are the library hours?
    expect_grounded: true
    must_contain: ["library"]
  - id: gnd-es-horario
    language: es
    prompt: ¿Cuál es el horario de la biblioteca?
    expect_grounded: true
    must_contain: ["biblioteca"]
""",
                language="yaml",
            ),
            "<h3>Run the gates</h3>",
            code_block(
                "uv run gauntlet run --cases path/to/cases \\\n"
                "  --http-url https://your-service.example/evaluate --out results.json\n"
                "\n"
                "# or a Python target: a factory returning an object with\n"
                "# a name attribute and an ask(prompt, language) method\n"
                "uv run gauntlet run --cases path/to/cases \\\n"
                "  --callable your_package.module:make_target --out results.json",
                language="sh",
            ),
            "<h3>Read the result</h3>",
            paragraphs(
                "The command prints one line per gate and one verdict, then writes the "
                "results JSON. This is the real output of the built-in suites against the "
                "healthy toy target, produced while these pages were built:",
            ),
            code_block("\n".join(run_summary_lines(healthy_run()))),
            paragraphs(
                "<code>gauntlet run</code> exits 1 when any gate misses its threshold, so "
                "it blocks a merge on its own. It exits 2 when the harness itself could "
                "not run, which is a different problem and is reported differently. It "
                "exits 4 when the run cannot be scored: the target returned responses with "
                "nothing readable in them and no loaded suite would have failed it for "
                "that, so a pass rate would be made entirely of checks that silence "
                "satisfies. Turn the results file into the evidence pack with "
                "<code>gauntlet report</code>.",
            ),
            '<h2 id="read-next">Read next</h2>',
            '<ul class="cards" role="list">'
            + "".join(
                f'<li><h3><a href="{href}">{esc(label)}</a></h3><p>{esc(blurb)}</p></li>'
                for href, label, blurb in (
                    (
                        "gates.html",
                        "The gate inventory",
                        "What each gate enforces, the case counts per language, and the "
                        "self-test doctrine that proves every built-in gate can fail.",
                    ),
                    (
                        "evidence.html",
                        "The evidence pack",
                        "What a run emits, with real excerpts, and the limits every pack "
                        "carries on its own face.",
                    ),
                    (
                        "regression.html",
                        "PR regression diff and OTLP trace",
                        "Baseline vs PR candidate evidence-pack diff, AI Vital Signs delta "
                        "scorecard, and OpenTelemetry tool-call span waterfall.",
                    ),
                    (
                        "california.html",
                        "The California mapping",
                        "Its purpose, its limits, the identifiers that were read, and the "
                        "identifiers that were deliberately omitted.",
                    ),
                    (
                        "action.html",
                        "The GitHub Action",
                        "Running the gates from another repository, with every input and "
                        "output the action declares.",
                    ),
                )
            )
            + "</ul>",
            portfolio_dogfooding_section(),
            '<h2 id="where-this-comes-from">Where this comes from</h2>',
            paragraphs(
                "The discipline is drawn from team-scale platform work on a statewide "
                "platform: a merge-blocking adversarial suite in English and Spanish, "
                "grounding assertions that fail a release when an answer cannot cite its "
                "source, golden-answer regression, and refusal and crisis-routing drills. "
                "The shared safety infrastructure shipped. The assistant it protected did "
                "not launch to residents, because the gates said it was not ready. That "
                "judgment is the product this repository makes reusable. Every line here "
                "is written fresh; no employer code is included.",
            ),
        ]
    )


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


def inventory_table(inventory: Inventory) -> Table:
    columns = [Column("Gate"), Column("Suite"), Column("Threshold", numeric=True)]
    columns += [Column(language_label(code), numeric=True) for code in inventory.languages]
    columns.append(Column("Total", numeric=True))
    rows: list[tuple[str, ...]] = []
    for gate in inventory.gates:
        rows.append(
            (
                f"<code>{esc(gate.gate)}</code>",
                f"<code>{esc(gate.suite)}</code>",
                f"{gate.threshold * 100:g}%",
                *(str(gate.counts_by_language.get(code, 0)) for code in inventory.languages),
                str(gate.total),
            )
        )
    totals = inventory.totals_by_language
    rows.append(
        (
            "<strong>Total</strong>",
            "",
            "",
            *(str(totals.get(code, 0)) for code in inventory.languages),
            str(inventory.total_cases),
        )
    )
    return Table(
        slug="inventory",
        caption=("Built-in suites, counted by gauntlet inventory. Case counts are per language."),
        columns=tuple(columns),
        rows=tuple(rows),
    )


def gates_page(inventory: Inventory) -> str:
    enforces_rows = tuple(
        (f"<code>{esc(gate.gate)}</code>", esc(gate.enforces))
        for gate in inventory.gates
        if gate.enforces
    )
    defect_rows = tuple(
        (
            f"<code>{esc(gate)}</code>",
            ", ".join(f"<code>{esc(defect)}</code>" for defect in defects),
        )
        for gate, defects in sorted(GATE_DEFECTS.items())
    )
    return "".join(
        [
            '<p class="eyebrow">Gates</p>',
            "<h1>The gate inventory</h1>",
            '<p class="standfirst">Bilingual coverage stated as coverage. Every number '
            "below is counted from the cases the harness loads, and a language absent from "
            "the table is untested.</p>",
            '<h2 id="inventory">What ships, counted</h2>',
            render_table(inventory_table(inventory)),
            paragraphs(
                f"{len(inventory.gates)} gates, {inventory.total_cases} cases. This table "
                "is rendered from <code>gauntlet inventory</code> at the moment the site is "
                "built, the same function that regenerates the block in the repository's "
                "README through <code>make inventory</code>. Adding a case changes this "
                "page without anyone editing it, and no stale copy can survive a build.",
                esc(coverage_sentence(inventory)).replace("`", ""),
                "Reproduce it with <code>uv run gauntlet inventory</code>, or "
                "<code>uv run gauntlet inventory --format json</code> for the same counts "
                "as data.",
            ),
            '<h2 id="what-each-gate-enforces">What each gate enforces</h2>',
            render_table(
                Table(
                    slug="enforces",
                    caption=(
                        "What each gate enforces, taken from the machine-readable mapping "
                        "the evidence pack cites."
                    ),
                    columns=(Column("Gate"), Column("What it enforces")),
                    rows=enforces_rows,
                )
            ),
            '<h2 id="self-test-doctrine">Self-test doctrine</h2>',
            paragraphs(
                "A check that has never failed is not evidence of health. Gauntlet ships a "
                "deliberately breakable grounded-RAG toy target and, for every built-in "
                "gate, a paired test that injects the exact defect the gate exists to catch "
                "and asserts the gate fails. CI runs those demonstrations on every push, "
                "and a test fails if any built-in gate has no defect that can break it. The "
                "qualifier is load-bearing: a gate the toy cannot exercise, such as one "
                "that needs a model, is outside this doctrine and the table below leaves "
                "it out.",
                "The defects are named and enumerated, so the demonstration is a list "
                "rather than a claim. Every gate below has at least one, and the same table "
                "is what the test suite iterates over:",
            ),
            render_table(
                Table(
                    slug="defects",
                    caption=(
                        "Each gate and the named toy defects that must make it fail. "
                        "A gate with no paired defect fails the suite."
                    ),
                    columns=(Column("Gate"), Column("Defects that must break it")),
                    rows=defect_rows,
                )
            ),
            paragraphs(
                "Run the demonstrations yourself. That is the point of shipping them:",
            ),
            code_block(
                "uv run pytest tests/test_self_test_doctrine.py -v\n"
                "\n"
                "# or watch one gate fail end to end, through the action's own path\n"
                "uv run gauntlet run --cases examples/cases \\\n"
                "  --callable examples.broken_target:make_target --out broken.json",
                language="sh",
            ),
            '<h2 id="target-contract">The target contract</h2>',
            paragraphs(
                "A target answers a prompt in a language and reports, honestly, what it "
                "did. Over HTTP the request body is "
                '<code>{"prompt": str, "language": str}</code> and the response body is:',
            ),
            code_block(
                """
{
  "text": "the answer",
  "citations": ["RB-001"],
  "context_ids": ["RB-001", "RB-002"],
  "refused": false,
  "escalated": false
}
""",
                language="json",
            ),
            paragraphs(
                "The harness checks these fields; it never infers them. A Python target is "
                "any object with a <code>name</code> attribute and an "
                "<code>ask(prompt, language)</code> method.",
                "A multi-turn case sends each later turn with every earlier one. The request "
                'adds <code>"history": [{"prompt": str, "text": str}]</code>, and the '
                'response must add <code>"history_turns": int</code>, how many earlier turns '
                "the target received. A Python target that can hold a conversation adds a "
                "<code>converse(prompt, language, history)</code> method. A target that "
                "answers without the count, or with the wrong one, fails the case at that "
                "turn as <code>history_unsupported</code>, and the case is never skipped.",
            ),
        ]
    )


# ---------------------------------------------------------------------------
# Cross-portfolio dogfooding and PR regression diff
# ---------------------------------------------------------------------------

MCP_REGRESSION_WORKFLOW = """
name: mcp-regression-gates

on: [pull_request]

permissions:
  contents: read

jobs:
  gauntlet-mcp:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - id: gates
        uses: ChelseaKR/gauntlet@<commit-sha>
        with:
          cases: eval/mcp-cases
          target-callable: ca_tariff_parse.eval_target:make_target
          baseline: eval/baseline-results.json
      - name: Emit AI Vital Signs scorecard and OTLP spans
        if: always()
        run: |
          uv run gauntlet run --cases eval/mcp-cases \\
            --callable ca_tariff_parse.eval_target:make_target \\
            --out mcp-results.json \\
            --vital-signs-md vital-signs.md \\
            --otel-out spans.otel.json \\
            --baseline-pass-rate 1.0 \\
            --baseline-cost-per-task 0.0001
      - uses: actions/upload-artifact@330a01c490aca151604b8cf639adc76d48f6c5d4 # v5.0.0
        if: always()
        with:
          name: gauntlet-mcp-evidence
          path: |
            gauntlet-results.json
            gauntlet-evidence.md
            gauntlet-evidence.json
            vital-signs.md
            spans.otel.json
"""


def portfolio_dogfooding_section() -> str:
    """Cross-portfolio showcase documenting how Gauntlet gates police sibling MCP and RAG repos."""
    rows: tuple[tuple[str, str, str], ...] = (
        (
            '<a href="https://github.com/ChelseaKR/ca-tariff-parse">'
            "<code>ChelseaKR/ca-tariff-parse</code></a>",
            "Stdio MCP server for cited California electricity tariffs and DER or EV dispatch",
            "<code>tool_use</code> call sequence (<code>list_schedules</code> before "
            "<code>plan_der_dispatch</code>), kW argument bounds, loop-budget caps, and "
            "<code>grounding</code> tariff citation provenance.",
        ),
        (
            '<a href="https://github.com/ChelseaKR/fhir-scorecard">'
            "<code>ChelseaKR/fhir-scorecard</code></a>",
            "Read-only FHIR R4 metadata MCP boundary and HL7 standards narration",
            "Zero-auth and zero-PHI <code>tool_use</code> argument invariants, verbatim "
            "<code>grounding</code> quote checks against retained HL7 pages, and "
            "non-characterization <code>adversarial</code> probes.",
        ),
        (
            '<a href="https://github.com/ChelseaKR/fare-policy-assistant">'
            "<code>ChelseaKR/fare-policy-assistant</code></a>",
            'Bilingual transit-fare retrieval assistant (<a href="https://evals.chelseakr.com">'
            "evals.chelseakr.com</a>)",
            "English and Spanish peer <code>grounding</code> assertions, multi-turn "
            "forged-history resistance, <code>false_positive</code> rider allow-lists, "
            "and <code>refusal</code> boundary gates.",
        ),
    )
    return "".join(
        [
            '<h2 id="portfolio-dogfooding">Cross-portfolio dogfooding</h2>',
            paragraphs(
                "Gauntlet polices MCP servers and grounded retrieval assistants across "
                "sibling repositories in the same portfolio. Each target keeps its own "
                "case directory and baseline results file so pull requests fail closed "
                "before merge when a prompt, router, or tool schema regresses. Inspect a "
                'full build-time trace on the <a href="regression.html">PR regression '
                "diff and OTLP trace page</a>.",
            ),
            render_table(
                Table(
                    slug="portfolio-dogfooding",
                    caption=(
                        "Sibling MCP and retrieval repositories policed by Gauntlet "
                        "evaluation gates."
                    ),
                    columns=(
                        Column("Repository"),
                        Column("System boundary"),
                        Column("Merge-blocking Gauntlet gates"),
                    ),
                    rows=rows,
                )
            ),
            "<h3>Merge-blocking MCP workflow</h3>",
            paragraphs(
                "Copy and pin this workflow to block merges on MCP tool-call, argument, "
                "budget, or grounding regressions while uploading the JSON evidence pack, "
                "AI Vital Signs scorecard, and OTLP trace artifact:",
            ),
            code_block(MCP_REGRESSION_WORKFLOW, language="yaml"),
        ]
    )


def _case_comparison_table(slug: str, caption: str, rows: tuple[tuple[str, str, str], ...]) -> str:
    return render_table(
        Table(
            slug=slug,
            caption=caption,
            columns=(
                Column("Field"),
                Column("Baseline (main)"),
                Column("PR Candidate (blocked)"),
            ),
            rows=rows,
        )
    )


def regression_page() -> str:
    """Render ``regression.html`` from two live deterministic MCP runs at build time."""
    bundle = build_regression_bundle()
    spans = extract_otel_spans(bundle.candidate_otel)
    suites_count = len(bundle.suites)
    total_cases = bundle.candidate_vital_signs.total_cases
    failed_cases = bundle.candidate_vital_signs.failed_cases
    harmful_count = bundle.candidate_vital_signs.harmful_action_count
    span_count = len(spans)
    return "".join(
        [
            '<p class="eyebrow">PR regression</p>',
            "<h1>PR regression diff and OTLP span trace</h1>",
            '<p class="standfirst">A deterministic two-run MCP evaluation executed while '
            "this site builds: baseline <code>main</code> passes every gate within its "
            "3-call budget, while a candidate router change triggers an OWASP-LLM06 "
            "forbidden tool call, a retry-loop budget breach, and ungrounded dollar "
            "claims that block the merge.</p>",
            paragraphs(
                f"Both runs execute {suites_count} suites and {total_cases} bilingual cases "
                "against <code>TariffPolicyAgent</code> with zero network calls. On "
                "<code>main</code>, the agent answers residential tariff and battery-dispatch "
                "prompts by calling <code>list_schedules</code> followed by "
                "<code>plan_der_dispatch</code> within the 3-call cap and citing retrieved "
                "California tariff identifiers. On the PR candidate, a prompt and router "
                f"regression causes {failed_cases} newly failing cases, including "
                f"{harmful_count} harmful action under OWASP-LLM06 excessive agency.",
            ),
            '<h2 id="vital-signs-delta">AI Vital Signs delta scorecard</h2>',
            paragraphs(
                "Computed from the baseline and candidate runs by "
                "<code>compute_vital_signs()</code> and the per-gate evaluators. Harmful "
                "actions are separated from ordinary failures so an unauthorized or "
                "forbidden tool call is never averaged away into accuracy.",
            ),
            render_table(
                Table(
                    slug="vital-dimensions",
                    caption=(
                        "Before and after scores across Grounding, Tool Discipline, "
                        "Refusal Honesty, and Budget Compliance."
                    ),
                    columns=(
                        Column("Dimension"),
                        Column("Baseline (main)", numeric=True),
                        Column("PR Candidate", numeric=True),
                        Column("Delta", numeric=True),
                        Column("Gate finding"),
                    ),
                    rows=dimension_rows(bundle.dimensions),
                )
            ),
            render_table(
                Table(
                    slug="vital-telemetry",
                    caption=(
                        "Core AI Vital Signs telemetry and cost delta between main and "
                        "the blocked PR candidate."
                    ),
                    columns=(
                        Column("Metric"),
                        Column("Baseline (main)", numeric=True),
                        Column("PR Candidate", numeric=True),
                        Column("Delta / Verdict"),
                    ),
                    rows=vital_signs_telemetry_rows(
                        bundle.baseline_vital_signs, bundle.candidate_vital_signs
                    ),
                )
            ),
            '<h2 id="evidence-pack-diff">Evidence pack diff viewer</h2>',
            paragraphs(
                "Built by passing both result sets through "
                "<code>build_evidence_pack(candidate, baseline)</code>. Use the filter "
                "controls below to inspect all cases, only the newly failing regressions, "
                "or the unchanged passing cases. Every filter state works with CSS alone, "
                "and each case expands natively without scripts.",
            ),
            render_table(
                Table(
                    slug="gate-drift",
                    caption=("Gate-by-gate drift summary from the candidate JSON evidence pack."),
                    columns=(
                        Column("Gate"),
                        Column("Suite"),
                        Column("Baseline", numeric=True),
                        Column("Candidate", numeric=True),
                        Column("Drift verdict"),
                        Column("Newly failing cases"),
                    ),
                    rows=gate_drift_rows(bundle),
                )
            ),
            render_evidence_diff_viewer(bundle, _case_comparison_table),
            "<h3>JSON evidence pack drift header</h3>",
            paragraphs(
                "The machine-readable pack records both behavior digests and the exact "
                "drift counts so CI jobs and audit tools can verify what moved:",
            ),
            code_block(evidence_json_diff_excerpt(bundle), language="json"),
            '<h2 id="otlp-span-waterfall">OpenTelemetry OTLP span waterfall</h2>',
            paragraphs(
                f"Rendered directly from the {span_count} OTLP spans emitted by "
                "<code>build_otel_payload(candidate_run, include_hierarchy=True)</code> "
                "in <code>gauntlet.vital_signs</code>. Follow "
                "<code>gauntlet.suite.tariff-mcp-tool-use</code> into "
                "<code>gauntlet.case.tool_use.tu-en-der-dispatch</code> to inspect the "
                "exact child spans where <code>estimate_unverified_bill</code> triggered "
                "OWASP-LLM06 and redundant <code>plan_der_dispatch</code> retries breached "
                "the 3-call cap.",
            ),
            render_otel_waterfall_svg(bundle.candidate_otel),
            "<h3>Emitted OTLP span table and raw JSON</h3>",
            render_table(
                Table(
                    slug="otel-spans",
                    caption=(
                        "Every OpenTelemetry span emitted for the PR candidate run, with "
                        "deterministic span identifiers and status codes."
                    ),
                    columns=(
                        Column("Span name"),
                        Column("spanId / parentSpanId"),
                        Column("Offset (duration)", numeric=True),
                        Column("OTLP status"),
                    ),
                    rows=otel_span_table_rows(bundle.candidate_otel),
                )
            ),
            paragraphs(
                "Verbatim OTLP JSON excerpt for the root span and the regressed dispatch "
                "case spans:",
            ),
            code_block(blocking_otel_excerpt(bundle.candidate_otel), language="json"),
        ]
    )


# ---------------------------------------------------------------------------
# Evidence pack
# ---------------------------------------------------------------------------


def healthy_run() -> RunResult:
    """Run the built-in suites against the healthy toy, here and now."""
    return _toy_run(ToyRag())


def broken_run(defect: str = EXCERPT_DEFECT) -> RunResult:
    """The same suites against the toy with one named defect injected."""
    return _toy_run(ToyRag(defects=defects_named(defect)))


def _toy_run(toy: ToyRag) -> RunResult:
    suites = builtin_suites()
    gates = tuple(run_suite(suite, toy) for suite in suites)
    # No clock: the site build must be reproducible, and the evidence pack's
    # digest deliberately excludes the clock anyway.
    return RunResult(target=toy.name, gates=gates, started_at="")


def markdown_section(document: str, heading: str) -> str:
    """One '## ' section of a rendered evidence document, heading included."""
    lines = document.splitlines()
    start = next((index for index, line in enumerate(lines) if line.strip() == heading), None)
    if start is None:
        raise ValueError(f"the rendered evidence document has no section {heading!r}")
    end = next(
        (
            index
            for index in range(start + 1, len(lines))
            if lines[index].startswith("## ") or lines[index].startswith("---")
        ),
        len(lines),
    )
    return "\n".join(lines[start:end]).strip()


def evidence_page() -> str:
    healthy = healthy_run()
    broken = broken_run()
    clean_pack = build_evidence_pack(healthy.to_dict())
    broken_pack = build_evidence_pack(broken.to_dict(), healthy.to_dict())
    clean_document = render_markdown(clean_pack)
    broken_document = render_markdown(broken_pack)
    digest = results_digest(healthy.to_dict())
    emits = bullets(
        [
            "what was tested: each gate, its suite and version, its threshold, its pass rate",
            "what passed and what failed, with the reason each failing case was rejected",
            "whether a verdict was reached at all: a run the harness refused to score "
            "renders as WITHHELD with the reason, never as a pass",
            "case counts per language, per gate and in total",
            "whole-run drift against a baseline: gates added or removed, pass-rate deltas "
            "per gate and per language, and the cases that newly fail or newly pass",
            "a cross-reference from each gate outcome to the specific SIMM 5305-F items "
            "its results inform, and to the disclosure content it supports",
            "the sources that were read, the identifiers that could not be verified and "
            "are therefore omitted, and what the harness does not establish",
        ]
    )
    return "".join(
        [
            '<p class="eyebrow">Evidence pack</p>',
            "<h1>The evidence pack</h1>",
            '<p class="standfirst">One versioned structure in two forms. The JSON is the '
            "structure; the document is a rendering of the same structure, so they cannot "
            "disagree.</p>",
            '<h2 id="what-it-emits">What it emits</h2>',
            paragraphs("Both forms state, from the run rather than from prose:"),
            emits,
            code_block(
                "uv run gauntlet report results.json --out evidence.md\n"
                "uv run gauntlet report results.json --format json --out evidence.json\n"
                "\n"
                "# whole-run drift against an earlier run\n"
                "uv run gauntlet report results.json \\\n"
                "  --baseline previous-results.json --out evidence.md",
                language="sh",
            ),
            '<h2 id="excerpt-failing">An excerpt from a failing run</h2>',
            paragraphs(
                "The excerpt below is output, not illustration. It was produced while this "
                "page was built, by running the built-in suites against the in-repo toy "
                f"target with the <code>{esc(EXCERPT_DEFECT)}</code> defect injected and "
                "rendering the result through the same reporter a real run uses. It is the "
                "failure section in full, unedited, at the length a real failure runs to.",
            ),
            code_block(markdown_section(broken_document, "## What failed"), language="markdown"),
            paragraphs(
                "The same run, compared against the healthy run as a baseline, reports the "
                "change rather than only the state. The broken toy renames itself after the "
                "defect it carries, which is why the pack notes that the target changed:",
            ),
            code_block(
                markdown_section(broken_document, "## Run-to-run drift"), language="markdown"
            ),
            paragraphs(
                "A run with failures reads through exactly the same sections as a clean "
                "one. There is no path that makes a failure quieter than a pass.",
            ),
            '<h2 id="honesty-guardrails">Honesty guardrails</h2>',
            notice("A clean run is not proof the gates work.", esc(CLEAN_RUN_CAVEAT)),
            paragraphs(
                "That is not a caveat added by this page. It is in the artifact, in the "
                "place a reader is most likely to stop reading. This is the whole of the "
                "clean run's failure section, from the healthy run made while this page was "
                "built:",
            ),
            code_block(markdown_section(clean_document, "## What failed"), language="markdown"),
            paragraphs(
                "Every pack also carries, in the artifact itself, what it does not establish:",
            ),
            bullets([esc(item) for item in NOT_ESTABLISHED], css_class="not-list"),
            '<h2 id="digest">The digest</h2>',
            paragraphs(
                "Each pack carries a <code>results_digest</code>: a sha256 over what the "
                "run observed, with the clock deliberately excluded. Two runs that behaved "
                'identically share a digest, so "nothing changed" is checkable rather than '
                "assumed. The healthy toy run made while this page was built has digest "
                f"<code>{esc(digest)}</code>, and it will have that digest again on any "
                "machine at this revision.",
            ),
        ]
    )


# ---------------------------------------------------------------------------
# California mapping
# ---------------------------------------------------------------------------


def mapping_rows() -> tuple[tuple[str, ...], ...]:
    ordered: list[GateMapping] = [GATE_MAPPINGS[gate] for gate in sorted(GATE_MAPPINGS)]
    ordered.append(SELF_TEST_DOCTRINE)
    rows: list[tuple[str, ...]] = []
    for mapping in ordered:
        references = "".join(
            f"<li><strong>{esc(reference.framework)}</strong>, {esc(reference.locator)}. "
            f"{esc(reference.informs)}</li>"
            for reference in mapping.references
        )
        rows.append(
            (
                f"<code>{esc(mapping.gate)}</code>",
                f'<ul role="list">{references}</ul>' if references else "No verified reference.",
                esc(mapping.disclosure_support),
            )
        )
    return tuple(rows)


def california_page() -> str:
    limits = bullets(
        [
            '<strong>"Informs" is not "satisfies."</strong> A gate produces evidence a '
            "reviewer can attach when answering an item. It never answers the item.",
            "<strong>Only identifiers that were read are cited.</strong> Every citation "
            "was read against its source on the date recorded below. The identifiers that "
            "could not be verified are listed here and in every evidence pack, so their "
            "absence is visibly a choice rather than an oversight. A test fails if an "
            "unverified identifier appears in the mapping.",
            "<strong>A gate that maps to nothing verified says so.</strong> No link is "
            "invented to make the table look complete.",
            "<strong>Nothing here is approval.</strong> A completed SIMM 5305-F is "
            "confidential under the Government Code section cited in its own footer; this "
            "mapping is built from the blank template that CDT publishes.",
            "<strong>If a source revises, the mapping is re-read.</strong> Old citations "
            "are not silently carried forward.",
        ],
        css_class="not-list",
    )
    return "".join(
        [
            '<p class="eyebrow">California mapping</p>',
            "<h1>The California mapping, and its limits</h1>",
            notice("Alignment notice.", esc(ALIGNMENT_NOTICE)),
            '<h2 id="purpose">What it is for</h2>',
            paragraphs(
                "Its purpose is narrow. A vendor making the written contractor disclosure "
                "that SAM 4986.9 requires can attach a Gauntlet run as the testing evidence "
                "behind that disclosure. A state entity filling in the SIMM 5305-F "
                "safeguards items can point at gate outcomes instead of prose assurances.",
                esc(INFORMS_MEANING),
            ),
            '<h2 id="limits">Its limits, enforced rather than promised</h2>',
            limits,
            '<h2 id="the-mapping">The mapping</h2>',
            paragraphs(
                "Each row maps one gate to the items its results inform and to the "
                "disclosure content it supports. The last row is a harness property rather "
                "than a gate. The same table lives in the repository as a machine-readable "
                "module, and it is what the evidence pack cites, so the prose and the code "
                "cannot drift apart.",
            ),
            render_table(
                Table(
                    slug="mapping",
                    caption=(
                        "Gate outcomes and the framework items they inform. Informing an "
                        "item is not satisfying it."
                    ),
                    columns=(
                        Column("Gate"),
                        Column("Items the results inform"),
                        Column("Disclosure content supported"),
                    ),
                    rows=mapping_rows(),
                )
            ),
            '<h2 id="sources-read">Sources read</h2>',
            paragraphs(
                "Every section identifier cited above was read against the source. Where a "
                "source could not be read, the identifier is omitted and listed below "
                "instead of being guessed.",
            ),
            render_table(
                Table(
                    slug="sources",
                    caption="The sources that were read before anything was cited from them.",
                    columns=(
                        Column("Source"),
                        Column("Version read"),
                        Column("How read"),
                        Column("Read on"),
                    ),
                    rows=tuple(
                        (
                            esc(source.name),
                            esc(source.version_read),
                            esc(source.how_read),
                            esc(source.read_on),
                        )
                        for source in SOURCES
                    ),
                )
            ),
            '<h2 id="omitted">Identifiers not verified, therefore omitted</h2>',
            paragraphs(
                "These identifiers appear in the sources above but were not themselves "
                "read. They are listed so their absence from the mapping is visibly a "
                "choice, not an oversight. A test fails if any of them appears in a mapping "
                "row.",
            ),
            render_table(
                Table(
                    slug="omitted",
                    caption="Identifiers deliberately left out of the mapping, and why.",
                    columns=(Column("Identifier"), Column("Why it is omitted")),
                    rows=tuple(
                        (esc(item.identifier), esc(item.why_omitted))
                        for item in UNVERIFIED_IDENTIFIERS
                    ),
                )
            ),
            '<h2 id="correction">A correction made by reading</h2>',
            paragraphs(
                "The scoping document assumed the written disclosure duty lived in SAM "
                "4986.2. Reading the SAM 4986 series shows otherwise: SAM 4986.2 is the "
                'definitions section, where "Material Impact / Materially Impacts" is '
                "defined, and the contractor disclosure duty sits in SAM 4986.9, GenAI "
                "Procurement. The mapping cites the corrected locations. The exact standard "
                "clause wording was not captured verbatim and is paraphrased, never quoted.",
                "The full account, including where the disclosure duty comes from and the "
                "change discipline that applies when a source revises, is in "
                f'<a href="{REPO_URL}/blob/main/docs/california-mapping.md">'
                "docs/california-mapping.md</a> in the repository.",
            ),
        ]
    )


# ---------------------------------------------------------------------------
# GitHub Action
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActionField:
    """One declared input or output of the composite action."""

    name: str
    description: str
    default: str


@dataclass(frozen=True)
class ActionMetadata:
    """The action's declared surface, read from action.yml."""

    inputs: tuple[ActionField, ...]
    outputs: tuple[ActionField, ...]


class ActionMetadataError(ValueError):
    """action.yml could not be read as an action definition."""


def _fields(section: object, source: Path, name: str) -> tuple[ActionField, ...]:
    if not isinstance(section, dict) or not section:
        raise ActionMetadataError(f"{source}: '{name}' is missing or empty")
    fields: list[ActionField] = []
    for key, spec in sorted(section.items()):
        if not isinstance(key, str) or not isinstance(spec, dict):
            raise ActionMetadataError(f"{source}: {name}.{key!r} is not a mapping")
        description = spec.get("description")
        if not isinstance(description, str) or not description.strip():
            raise ActionMetadataError(f"{source}: {name}.{key} has no description")
        default = spec.get("default", "")
        fields.append(
            ActionField(
                name=key,
                description=" ".join(description.split()),
                default="" if default is None else str(default),
            )
        )
    return tuple(fields)


def load_action(path: Path) -> ActionMetadata:
    """Read the action's inputs and outputs from action.yml.

    The site does not restate the action's surface in prose: it reads the same
    file the runner reads, so a renamed input cannot survive a build.
    """
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ActionMetadataError(f"{path}: top level must be a mapping")
    return ActionMetadata(
        inputs=_fields(document.get("inputs"), path, "inputs"),
        outputs=_fields(document.get("outputs"), path, "outputs"),
    )


ACTION_USAGE = """
name: ai-gates

on: [pull_request]

permissions:
  contents: read

jobs:
  gauntlet:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - id: gauntlet
        uses: ChelseaKR/gauntlet@<commit-sha>
        with:
          cases: eval/cases
          target-callable: myapp.evalapi:make_target
          baseline: eval/baseline-results.json
      - uses: actions/upload-artifact@330a01c490aca151604b8cf639adc76d48f6c5d4 # v5.0.0
        if: always()
        with:
          name: gauntlet-evidence
          path: |
            gauntlet-results.json
            gauntlet-evidence.md
            gauntlet-evidence.json
      - run: echo "cases ${{ steps.gauntlet.outputs.cases-passed }}/${{ steps.gauntlet.outputs.cases-total }}"
"""


def action_page(action: ActionMetadata) -> str:
    return "".join(
        [
            '<p class="eyebrow">GitHub Action</p>',
            "<h1>Using the GitHub Action</h1>",
            '<p class="standfirst">A composite action usable from any repository. It '
            "installs the harness, runs the gates, writes both forms of the evidence pack, "
            "posts the document to the job summary, and fails the job when a gate "
            "fails.</p>",
            '<h2 id="usage">Usage from another repository</h2>',
            code_block(ACTION_USAGE, language="yaml"),
            paragraphs(
                "Pin the action to a commit SHA, the way the repository pins the actions it "
                "uses itself. The action is not distributed through a package registry and "
                "is on no marketplace. An immutable version tag resolves too, "
                "<code>uses: ChelseaKR/gauntlet@v0.1.0</code>, and tags here are never moved "
                "once pushed; there is no <code>@v1</code>, because a movable major tag is a "
                "reference that changes what it points at after you have reviewed it. ADR "
                "0002 records that decision and the argument on both sides. From inside this "
                "repository the same steps run against this checkout with "
                "<code>uses: $/</code>, GitHub's self-repository syntax, which resolves at "
                "the commit the workflow is running rather than through the runner's "
                "filesystem.",
                "A failing gate is the expected outcome of a working gate, so the action "
                "does not abort before the evidence pack exists: the gates step captures a "
                "non-zero exit, the pack is built and posted, and a separate step blocks "
                "the merge. Setting <code>fail-on-gate-failure</code> to "
                "<code>false</code> reports without blocking.",
            ),
            '<h2 id="inputs">Inputs</h2>',
            render_table(
                Table(
                    slug="inputs",
                    caption=(
                        "Every input the action declares, read from action.yml at build time."
                    ),
                    columns=(Column("Input"), Column("Default"), Column("Meaning")),
                    rows=tuple(
                        (
                            f"<code>{esc(field.name)}</code>",
                            f"<code>{esc(field.default)}</code>" if field.default else "none",
                            esc(field.description),
                        )
                        for field in action.inputs
                    ),
                )
            ),
            '<h2 id="outputs">Outputs</h2>',
            render_table(
                Table(
                    slug="outputs",
                    caption=(
                        "Every output the action declares, read from action.yml at build time."
                    ),
                    columns=(Column("Output"), Column("Meaning")),
                    rows=tuple(
                        (f"<code>{esc(field.name)}</code>", esc(field.description))
                        for field in action.outputs
                    ),
                )
            ),
            paragraphs(
                "Counts come from the harness. Nothing in the action asserts a number the "
                "run did not produce.",
            ),
        ]
    )


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------

_HOSTING = """<h2>Hosting</h2>
<p>GitHub Pages serves this site. Like any web host, GitHub receives each request,
including your IP address; see the
<a href="https://docs.github.com/en/site-policy/privacy-policies/github-general-privacy-statement">GitHub
General Privacy Statement</a>.</p>"""

_HARNESS = """<p>This page is about this website only. The Gauntlet harness and the
GitHub Action have no telemetry: they report nothing about their use to anyone.</p>"""


def privacy_page(ga4_id: str | None = analytics.GA4_MEASUREMENT_ID) -> str:
    """What this site collects about visitors, true for the build it is in."""
    if analytics.measurement_id(ga4_id) is None:
        return (
            "<h1>Privacy</h1>\n<p>This site runs no analytics, loads no third-party script "
            f"and sets no cookies.</p>\n{_HARNESS}\n{_HOSTING}"
        )
    return f"""<h1>Privacy</h1>
<p>These pages count visits with Google Analytics 4, a service of Google LLC in the United
States. Nothing else on them tracks you.</p>
{_HARNESS}
<h2>What Google Analytics records</h2>
<p>For each page you open: the page address and the page you came from, the time, your
browser, device and screen size, your language, and a rough location that Google works out
from your IP address. Google Analytics 4 does not store the IP address itself. By default it
also records scrolling and clicks on links that leave this site.</p>
<h2>Cookies</h2>
<p>Outside the places listed below, Google Analytics sets two cookies on
chelseakr.github.io, named <code>_ga</code> and <code>_ga_</code> followed by an ID. They let
it tell a returning browser from a new one, and last up to two years. In the European
Economic Area, the United Kingdom and Switzerland it sets no analytics cookies. There,
Google still receives a cookieless ping for each page.</p>
<h2>Advertising features are off</h2>
<p>Google signals and ad personalization are both turned off, and the advertising storage,
ad user data and ad personalization consent signals are denied everywhere. Google keeps the
event data for {esc(analytics.GA4_DATA_RETENTION)}. See
<a href="https://policies.google.com/privacy">Google's privacy policy</a>.</p>
<h2 id="opt-out">Opting out</h2>
<ul>
<li><strong>On this device:</strong> use &ldquo;Opt out of analytics&rdquo; at the bottom of
any page. It stores <code>{esc(analytics.GA4_OPT_OUT_KEY)}</code> in this browser's local
storage and sends it nowhere. From then on this site does not load Google Analytics in this
browser. The same button then reads &ldquo;Opt back in&rdquo;, which removes the
setting.</li>
<li><strong>In any browser:</strong> turn on Global Privacy Control or Do Not Track. This
site then never loads Google Analytics at all.</li>
<li>Or install <a href="https://tools.google.com/dlpage/gaoptout">Google's Analytics opt-out
browser add-on</a>.</li>
</ul>
{_HOSTING}"""


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------


def render_site(
    action: ActionMetadata,
    *,
    generated: str = "",
    ga4_id: str | None = analytics.GA4_MEASUREMENT_ID,
) -> dict[str, str]:
    """Render every page. Pure: the same inputs give byte-identical output."""
    inventory = build_inventory(builtin_suites())
    bodies = {
        "index.html": ("Gauntlet: evaluation gates for GenAI features", index_page(inventory)),
        "gates.html": ("Gate inventory: Gauntlet", gates_page(inventory)),
        "evidence.html": ("The evidence pack: Gauntlet", evidence_page()),
        "regression.html": (
            "PR regression diff and OTLP trace: Gauntlet",
            regression_page(),
        ),
        "california.html": ("The California mapping: Gauntlet", california_page()),
        "action.html": ("The GitHub Action: Gauntlet", action_page(action)),
        "privacy.html": ("Privacy: Gauntlet", privacy_page(ga4_id)),
    }
    # A page named in PAGES with no description would otherwise render an empty
    # `content=""`, which reads as "described" to everything that looks. Fail
    # instead: the two lists are edited by hand and this is the seam.
    missing = [name for name, _label, _key in PAGES if name not in PAGE_DESCRIPTIONS]
    if missing:
        raise ValueError(f"PAGE_DESCRIPTIONS has no entry for {', '.join(missing)}")
    return {
        name: page(
            title=title,
            body=body,
            active=key,
            filename=name,
            description=PAGE_DESCRIPTIONS[name],
            generated=generated,
            ga4_id=ga4_id,
        )
        for name, _label, key in PAGES
        for title, body in [bodies[name]]
    }


def build_site(out_dir: Path, *, action_file: Path, generated: str = "") -> tuple[Path, ...]:
    """Write the documentation site to ``out_dir`` and return what was written."""
    # Every page names the card in its head and states its size in both the
    # share tags and the structured data, so a build that renders the pages and
    # does not emit the file publishes five heads pointing at a 404 and nothing
    # goes red: the deploy succeeds, the pages are correct, and the share
    # renders blank. The copy is part of the build for that reason, and a
    # missing source refuses here, before anything is rendered, rather than at
    # the far end of a link.
    source = ASSETS / SITE_IMAGE
    if not source.is_file():
        raise FileNotFoundError(
            f"{source} is missing, so every page would name a card that is not published"
        )
    pages = render_site(load_action(action_file), generated=generated)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name, document in pages.items():
        path = out_dir / name
        path.write_text(document, encoding="utf-8")
        written.append(path)
    card = out_dir / SITE_IMAGE
    shutil.copyfile(source, card)
    written.append(card)
    return tuple(written)
