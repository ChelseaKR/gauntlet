"""What can be checked about the documentation site without a browser, checked.

Four things are gated here, none of them needing a renderer:

* **Structure.** The pages are parsed and the document facts a screen reader
  depends on are asserted: one ``h1``, no skipped heading level, every table
  header scoped, every table named, no repeated id, one main landmark, a
  language on the root element, a skip link that points at something.
  ``html-validate`` and ``axe-core`` cover the same ground more thoroughly in
  ``make pages``; these run inside ``make verify``, so the floor holds with no
  toolchain beyond Python.
* **Contrast.** WCAG 2.2 contrast is arithmetic over two palettes, and both
  palettes are data in :mod:`gauntlet.site`. Every pair the stylesheet actually
  puts together is measured here, in both themes. This is the one WCAG criterion
  a headless check settles completely and axe cannot: jsdom paints nothing.
* **Claims.** No page may claim state approval, endorsement, or compliance, and
  no page may imply a published package. The same rules the prose files live
  under, applied to what is published.
* **Counts.** The gate table on the site must equal what the harness loads, and
  the evidence excerpts must be real output from a run made while the site was
  built. A page that can print a number nothing counted is the failure this
  project exists to avoid.

What is deliberately not claimed: none of this looks at the pages. Layout,
reflow at small widths, focus visibility in practice, and reading order under a
real screen reader need a person.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections import Counter
from dataclasses import dataclass, replace
from email.message import Message
from html import escape
from html.parser import HTMLParser
from pathlib import Path
from unittest import mock

import pytest

from gauntlet import analytics
from gauntlet.cases import builtin_suites
from gauntlet.cli import main
from gauntlet.evidence import (
    ALIGNMENT_NOTICE,
    CLEAN_RUN_CAVEAT,
    NOT_ESTABLISHED,
    build_evidence_pack,
)
from gauntlet.inventory import build_inventory
from gauntlet.mapping import UNVERIFIED_IDENTIFIERS
from gauntlet.regression_demo import build_regression_bundle
from gauntlet.regression_html import extract_otel_spans
from gauntlet.report import render_markdown
from gauntlet.results import run_summary_lines
from gauntlet.site import (
    DARK,
    LIGHT,
    PAGES,
    SITE_NAME,
    SITE_URL,
    STYLESHEET,
    ActionMetadataError,
    Column,
    Table,
    broken_run,
    build_site,
    gates_page,
    healthy_run,
    load_action,
    markdown_section,
    render_site,
    render_table,
)

ROOT = Path(__file__).resolve().parents[1]
ACTION = ROOT / "action.yml"
PAGE_NAMES = tuple(name for name, _label, _key in PAGES)
HEADINGS = ("h1", "h2", "h3", "h4", "h5", "h6")


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("site")
    build_site(out, action_file=ACTION)
    return out


# ---------------------------------------------------------------------------
# A parser that records the document facts these checks are about
# ---------------------------------------------------------------------------


@dataclass
class TableFacts:
    """What a data table must carry: a name, and a header for every cell."""

    caption: bool = False
    headers: int = 0
    scoped: int = 0


class Document(HTMLParser):
    """Structural facts, gathered in one pass over the markup."""

    PROSE_TAGS = frozenset({"p", "li", "dd", "dt", "caption", *HEADINGS})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.headings: list[tuple[str, str]] = []
        self.ids: list[str] = []
        self.landmarks: Counter[str] = Counter()
        self.tables: list[TableFacts] = []
        self.th_scopes: list[str | None] = []
        self.hrefs: list[str] = []
        self.scripts = 0
        self.executable_scripts = 0
        self.inline_styles = 0
        self.lang: str | None = None
        self.title = ""
        self.metas: dict[str, str] = {}
        self.prose: list[str] = []
        self.cells: list[str] = []
        self._heading: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {key: (value or "") for key, value in attrs}
        self.stack.append(tag)
        if "id" in attr:
            self.ids.append(attr["id"])
        if "style" in attr:
            self.inline_styles += 1
        if tag == "a" and "href" in attr:
            self.hrefs.append(attr["href"])
        if tag in HEADINGS:
            self._heading = tag
            self._text = []
        elif tag in ("nav", "main", "footer", "header"):
            self.landmarks[tag] += 1
        elif tag == "script":
            self.scripts += 1
            # A `<script>` whose type is not a script type is a data block: the
            # HTML parser hands its contents to nothing and the browser never
            # prepares it, so it is markup rather than runtime. The count that
            # matters is the other one.
            if attr.get("type", "").strip() != "application/ld+json":
                self.executable_scripts += 1
        else:
            self._note_head(tag, attr)
            self._note_table(tag, attr)

    def _note_head(self, tag: str, attr: dict[str, str]) -> None:
        if tag == "html":
            self.lang = attr.get("lang")
        elif tag == "meta":
            key = attr.get("name") or ("charset" if "charset" in attr else "")
            if key:
                self.metas[key] = attr.get("content", attr.get("charset", ""))

    def _note_table(self, tag: str, attr: dict[str, str]) -> None:
        if tag == "table":
            self.tables.append(TableFacts())
        elif tag == "th" and self.tables:
            self.tables[-1].headers += 1
            self.th_scopes.append(attr.get("scope"))
            if attr.get("scope") in ("row", "col"):
                self.tables[-1].scoped += 1
        elif tag == "caption" and self.tables:
            self.tables[-1].caption = True

    def handle_endtag(self, tag: str) -> None:
        if tag in HEADINGS and self._heading == tag:
            self.headings.append((tag, "".join(self._text).strip()))
            self._heading = None
        while self.stack:
            if self.stack.pop() == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._heading is not None:
            self._text.append(data)
        if "style" in self.stack:
            return
        if "title" in self.stack:
            self.title += data
            return
        if self.stack and self.stack[-1] == "td":
            self.cells.append(data)
        if any(tag in self.PROSE_TAGS for tag in self.stack):
            self.prose.append(data)


def parse(path: Path) -> Document:
    doc = Document()
    doc.feed(path.read_text(encoding="utf-8"))
    return doc


# ---------------------------------------------------------------------------
# Structure
# ---------------------------------------------------------------------------


def test_the_build_writes_every_declared_page(built: Path) -> None:
    written = sorted(path.name for path in built.glob("*.html"))
    assert written == sorted(PAGE_NAMES)


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_declares_a_language_charset_and_viewport(built: Path, name: str) -> None:
    doc = parse(built / name)
    assert doc.lang == "en"
    assert doc.metas.get("charset") == "utf-8"
    assert "width=device-width" in doc.metas.get("viewport", "")


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_has_a_title_and_a_description(built: Path, name: str) -> None:
    doc = parse(built / name)
    assert doc.title.strip()
    assert doc.metas.get("description", "").strip()


# ---------------------------------------------------------------------------
# The head, and the shared origin it has to survive
#
# These pages are served at a path under chelseakr.github.io, which five
# sibling projects also publish under, and https://chelseakr.github.io/ is
# itself a 404. Nothing in a browser shows the difference between a canonical
# that names the project path and one that names the origin, because the
# browser already has the page. So it is checked here.
# ---------------------------------------------------------------------------


def head_of(path: Path) -> str:
    return path.read_text(encoding="utf-8").split("</head>", 1)[0]


def head_tag(path: Path, pattern: str) -> str | None:
    found = re.search(pattern, head_of(path))
    return found.group(1) if found else None


def canonical_of(path: Path) -> str | None:
    return head_tag(path, r'<link rel="canonical" href="([^"]*)"')


def og_of(path: Path, prop: str) -> str | None:
    return head_tag(path, rf'<meta property="{prop}" content="([^"]*)"')


# Spelled out rather than built from gauntlet.site.SITE_URL. Deriving the
# expected value from the constant under test is the shape of check that cannot
# fail: point SITE_URL at the bare origin and a derived assertion moves with it
# and stays green, which is precisely the mistake this file exists to catch.
# Written out, it fails.
PUBLISHED_AT = "https://chelseakr.github.io/gauntlet/"


def test_the_constant_the_pages_are_built_from_is_the_published_path() -> None:
    assert SITE_URL == PUBLISHED_AT


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_canonical_is_itself_and_keeps_the_project_path(built: Path, name: str) -> None:
    expected = PUBLISHED_AT if name == "index.html" else PUBLISHED_AT + name
    assert canonical_of(built / name) == expected
    assert og_of(built / name, "og:url") == expected


def test_every_page_claims_a_different_address(built: Path) -> None:
    # A canonical copied from one page to another silently merges the two.
    claimed = [canonical_of(built / name) for name in PAGE_NAMES]
    assert len(set(claimed)) == len(PAGE_NAMES), claimed
    assert all(url is not None and url.startswith(PUBLISHED_AT) for url in claimed), claimed


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_carries_a_share_card_that_agrees_with_the_page(built: Path, name: str) -> None:
    doc = parse(built / name)
    assert og_of(built / name, "og:type") == "website"
    assert og_of(built / name, "og:site_name") == SITE_NAME
    assert '<meta name="twitter:card" content="summary_large_image">' in head_of(built / name)
    # The card and the page are two statements about the same thing, so they
    # are held equal rather than each checked for being non-empty.
    assert og_of(built / name, "og:title") == escape(doc.title, quote=True)
    assert og_of(built / name, "og:description") == escape(doc.metas["description"], quote=True)
    # A card tag that exists and carries an empty string reads as "described"
    # to everything that looks and unfurls as nothing, which is the same
    # failure `content=""` is refused for at build time above.
    for prop in ("og:title", "og:description", "og:image", "og:image:alt"):
        value = og_of(built / name, prop)
        assert value is not None and value.strip(), prop


# Spelled out for the reason PUBLISHED_AT is: an expectation derived from the
# constant it is checking moves with the mistake and stays green.
PUBLISHED_CARD = "https://chelseakr.github.io/gauntlet/social-card.png"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_card_the_page_names_is_absolute_and_keeps_the_project_path(
    built: Path, name: str
) -> None:
    # A crawler unfurling a link has no document to resolve a relative
    # reference against, and the bare origin is five sibling projects and a
    # 404, so a card URL without /gauntlet/ in it is a card for nothing.
    assert og_of(built / name, "og:image") == PUBLISHED_CARD
    assert head_tag(built / name, r'<meta name="twitter:image" content="([^"]*)"') == PUBLISHED_CARD


def test_the_build_publishes_the_card_every_page_names(built: Path) -> None:
    # The head naming a card the build does not emit is the failure that hides:
    # the render succeeds, the deploy succeeds, every check stays green, and the
    # shared link renders blank against a 404. So the file is asserted to exist
    # beside the pages, non-empty, at the name the head points at.
    card = built / PUBLISHED_CARD.rsplit("/", 1)[-1]
    assert card.is_file(), sorted(path.name for path in built.iterdir())
    assert card.stat().st_size > 0


def test_a_build_with_no_card_to_publish_refuses(tmp_path: Path) -> None:
    # And it refuses at the build, where the message can say what is missing,
    # rather than at the far end of a shared link where nobody sees it.
    with (
        mock.patch("gauntlet.site.ASSETS", tmp_path / "not-here"),
        pytest.raises(FileNotFoundError, match=re.escape("social-card.png")),
    ):
        build_site(tmp_path / "site", action_file=ACTION)


def test_no_two_pages_share_a_description(built: Path) -> None:
    # Every page carried the same sentence until PAGE_DESCRIPTIONS existed, so
    # a result for the California mapping and one for the GitHub Action read
    # identically. This is the assertion that would have said so.
    descriptions = [parse(built / name).metas["description"] for name in PAGE_NAMES]
    assert len(set(descriptions)) == len(PAGE_NAMES), descriptions


def test_no_two_pages_share_a_title(built: Path) -> None:
    titles = [parse(built / name).title.strip() for name in PAGE_NAMES]
    assert len(set(titles)) == len(PAGE_NAMES), titles


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_makes_no_root_relative_reference(built: Path, name: str) -> None:
    # `href="/x"` resolves against chelseakr.github.io, not against
    # /gauntlet/, so it lands on another project or on nothing. Protocol-
    # relative `//host/x` is a different thing and is not caught here.
    text = (built / name).read_text(encoding="utf-8")
    rooted = re.findall(r'(?:href|src|content)="(/(?!/)[^"]*)"', text)
    assert rooted == [], f"{name} escapes /gauntlet/ via {rooted}"


def test_a_page_without_a_description_is_a_build_failure() -> None:
    # The empty-description case is the one worth naming: `content=""` reads as
    # "described" to everything that looks at it, so the build refuses rather
    # than rendering it.
    with mock.patch.dict("gauntlet.site.PAGE_DESCRIPTIONS", clear=False) as descriptions:
        del descriptions["gates.html"]
        with pytest.raises(ValueError, match=re.escape("gates.html")):
            render_site(load_action(ACTION))


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_there_is_exactly_one_first_level_heading(built: Path, name: str) -> None:
    levels = [tag for tag, _ in parse(built / name).headings]
    assert levels.count("h1") == 1, levels


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_heading_level_is_skipped(built: Path, name: str) -> None:
    """A jump from h1 to h3 tells a screen-reader user a section is missing."""
    previous = 0
    for tag, text in parse(built / name).headings:
        level = int(tag[1])
        assert level <= previous + 1, f"{name}: {tag} {text!r} follows h{previous}"
        previous = level


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_heading_has_text(built: Path, name: str) -> None:
    for tag, text in parse(built / name).headings:
        assert text, f"{name}: empty {tag}"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_id_is_used_twice(built: Path, name: str) -> None:
    repeated = [value for value, count in Counter(parse(built / name).ids).items() if count > 1]
    assert not repeated, f"{name}: {repeated}"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_has_the_landmarks_a_reader_navigates_by(built: Path, name: str) -> None:
    landmarks = parse(built / name).landmarks
    assert landmarks["main"] == 1
    assert landmarks["nav"] == 1
    assert landmarks["footer"] >= 1


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_skip_link_points_at_something_on_the_page(built: Path, name: str) -> None:
    doc = parse(built / name)
    fragments = [href[1:] for href in doc.hrefs if href.startswith("#")]
    assert fragments, f"{name}: no in-page link"
    for target in fragments:
        assert target in doc.ids, f"{name}: #{target} has no target"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_internal_link_resolves(built: Path, name: str) -> None:
    for href in parse(built / name).hrefs:
        if href.startswith(("#", "http://", "https://", "mailto:")):
            continue
        assert (built / href).exists(), f"{name}: {href} does not exist"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_table_is_named_and_every_header_scoped(built: Path, name: str) -> None:
    doc = parse(built / name)
    for index, table in enumerate(doc.tables):
        assert table.caption, f"{name}: table {index} has no caption"
        assert table.headers, f"{name}: table {index} has no header cells"
        assert table.scoped == table.headers, f"{name}: table {index} has a bare th"
    if doc.tables:
        # A column header alone leaves a cell unidentified in one of its two
        # directions, so every table is headed both ways.
        scopes = Counter(doc.th_scopes)
        assert scopes["row"] > 0 and scopes["col"] > 0


def test_the_pages_that_carry_tables_carry_them(built: Path) -> None:
    """Guard the check above against a build that emits no table at all."""
    with_tables = {name for name in PAGE_NAMES if parse(built / name).tables}
    assert with_tables == {
        "index.html",
        "gates.html",
        "regression.html",
        "california.html",
        "action.html",
    }


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_ships_only_the_ga4_loader_and_no_inline_style(built: Path, name: str) -> None:
    """Static pages whose one executable script is the Google Analytics 4 loader.

    Owner decision 2026-09-17: GA4 on every public site. The loader is matched by its whole
    text and taken out before anything else is counted, so a second executable script, or the
    loader edited by one byte, still fails here. tests/test_analytics.py holds what it does.

    The other script element each page carries is an `application/ld+json` block saying what
    the page is about. A script element whose type is not a script type is a *data block*,
    which the HTML spec never prepares and never executes, and which `script-src` therefore
    has no say over. So what is counted is the executable scripts, which goes red for an
    inline script, a `src`, a `type="module"` and a `type="text/javascript"` alike. The
    structured-data section below asserts the one data block is there, is exactly one, and
    says what the rest of the head says.
    """
    text = (built / name).read_text(encoding="utf-8")
    loader = analytics.head_snippet(analytics.GA4_MEASUREMENT_ID)
    assert loader
    assert text.count(loader) == 1, "the page does not carry the loader exactly once"
    doc = parse(built / name)
    assert doc.executable_scripts == 1
    rest = Document()
    rest.feed(text.replace(loader, ""))
    assert rest.executable_scripts == 0
    assert rest.scripts == 1, "the one script left once the loader is out is the data block"
    assert doc.inline_styles == 0


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_carries_no_em_dash_or_en_dash(built: Path, name: str) -> None:
    text = (built / name).read_text(encoding="utf-8")
    assert chr(0x2014) not in text
    assert chr(0x2013) not in text


# ---------------------------------------------------------------------------
# What the page says it is about
#
# Each page states what it is twice: once in tags a person's browser renders,
# and once in a schema.org graph only a crawler reads. The second is the half
# nobody looks at, which makes it the half that rots -- a title changed in the
# template and not in the node publishes two different answers to "what is this
# page", and the wrong one is the one a search result shows.
#
# So nothing below asserts a literal. Each check reads a value out of the graph
# and holds it against the tag, the file or the packaging metadata the value is
# supposed to have come from. A node that stopped being derived fails here even
# while it still says something plausible, which is the only failure worth
# catching: a node that is merely wrong is rare, and a node that is quietly
# stale is the normal outcome.
#
# Nothing in this section reads `gauntlet.site` for an expected value either.
# Asking the generator what the answer is cannot catch a generator that
# fabricates. `PAGE_NAMES` is used to enumerate the pages, and only because
# `test_the_build_writes_every_declared_page` holds it equal to what was built.
# ---------------------------------------------------------------------------


class Head(HTMLParser):
    """The head, read as elements rather than as a string.

    Every value the structured data claims is also stated in an ordinary tag,
    so each check is an equality between the two. Reading them with a parser
    rather than a regular expression is not fastidiousness: the portfolio audit
    that asked for this markup scored a sibling project as carrying structured
    data because the string `application/ld+json` occurred on its page, and the
    one occurrence turned out to be the `accept` attribute of a file picker. A
    count of a string scores an upload widget as a schema.org node and misses a
    real one written with unusual spacing. This matches on the element and its
    `type` attribute, and on nothing else.
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lang = ""
        self.title = ""
        self.canonical = ""
        self.meta: dict[str, str] = {}
        self.ld_blocks: list[str] = []
        self._in_title = False
        self._in_ld = False
        self._buffer: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        at = {key.lower(): (value or "") for key, value in attrs}
        if tag == "html":
            self.lang = at.get("lang", "")
        elif tag == "title":
            self._in_title = True
            self._buffer = []
        elif tag == "meta":
            key = at.get("name") or at.get("property")
            if key:
                self.meta[key] = at.get("content", "")
        elif tag == "link" and at.get("rel") == "canonical":
            self.canonical = at.get("href", "")
        elif tag == "script" and at.get("type", "").strip() == "application/ld+json":
            self._in_ld = True
            self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self.title = "".join(self._buffer)
            self._in_title = False
        elif tag == "script" and self._in_ld:
            self.ld_blocks.append("".join(self._buffer))
            self._in_ld = False

    def handle_data(self, data: str) -> None:
        if self._in_title or self._in_ld:
            self._buffer.append(data)


PYPROJECT = ROOT / "pyproject.toml"

# The nodes a page of this site must carry. A page describing itself and not
# what it is about, or the other way round, is the half-done case this names.
DESCRIBED_AS = frozenset({"WebSite", "WebPage", "ImageObject", "SoftwareApplication"})

# Harvest vocabulary. See test_it_solicits_no_dataset_harvest for why none of
# it may appear, and test_the_harvest_scan_rejects_the_vocabulary_it_names for
# the demonstration that the scan bites.
HARVEST_TYPES = frozenset({"Dataset", "DataCatalog", "DataDownload", "DataFeed"})
HARVEST_WORDS = ("dcat:", "dct:", "void:", "distribution", "dataset")


@pytest.fixture(scope="module")
def heads(built: Path) -> dict[str, Head]:
    parsed: dict[str, Head] = {}
    for name in PAGE_NAMES:
        head = Head()
        head.feed((built / name).read_text(encoding="utf-8"))
        parsed[name] = head
    return parsed


@pytest.fixture(scope="module")
def project() -> dict[str, object]:
    """The `[project]` table, read from the file the packaging metadata is built from.

    The generator reads the *installed* distribution's metadata, because
    `gauntlet site` has to work from a wheel. Reading the source table here
    rather than the same installed metadata is the point: the two agree only
    when the environment was synced from this tree, so a stale install shows up
    as a failing comparison instead of an older sentence on a published page.
    """
    table = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    assert isinstance(table, dict)
    return table


def graph_of(heads: dict[str, Head], name: str) -> dict[str, dict[str, object]]:
    """Every node of one page's single JSON-LD block, keyed by `@id`."""
    blocks = heads[name].ld_blocks
    assert len(blocks) == 1, f"{name} carries {len(blocks)} ld+json blocks, expected 1"
    payload = json.loads(blocks[0])
    assert payload.get("@context") == "https://schema.org", name
    nodes = payload.get("@graph")
    assert isinstance(nodes, list) and nodes, name
    by_id: dict[str, dict[str, object]] = {}
    for node in nodes:
        assert isinstance(node, dict), name
        assert node.get("@id"), f"{name}: a node with no @id cannot be referred to"
        assert node.get("@type"), f"{name}: a node with no @type describes nothing"
        by_id[str(node["@id"])] = node
    assert len(by_id) == len(nodes), f"{name}: two nodes share an @id"
    return by_id


def node_of(heads: dict[str, Head], name: str, type_: str) -> dict[str, object]:
    found = [node for node in graph_of(heads, name).values() if node["@type"] == type_]
    assert len(found) == 1, f"{name} carries {len(found)} {type_} nodes, expected 1"
    return found[0]


def test_there_are_pages_to_examine(built: Path, heads: dict[str, Head]) -> None:
    """The examinable set, named so it cannot silently go empty.

    Every check below is parametrized over `PAGE_NAMES`. If that tuple ever
    emptied, or if the build stopped writing the files it names, each of them
    would pass having read nothing at all -- a gate that cannot fail, which is
    the defect this repository spends most of its effort on elsewhere.
    """
    on_disk = sorted(path.name for path in built.glob("*.html"))
    assert on_disk, "the build wrote no HTML, so there is nothing to examine"
    assert on_disk == sorted(PAGE_NAMES)
    assert sorted(heads) == sorted(PAGE_NAMES)


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_published_page_says_what_it_is(heads: dict[str, Head], name: str) -> None:
    """The point of the gate: a page that should describe itself and does not."""
    assert len(heads[name].ld_blocks) == 1


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_graph_describes_the_page_the_site_and_the_software(
    heads: dict[str, Head], name: str
) -> None:
    types = {str(node["@type"]) for node in graph_of(heads, name).values()}
    assert types == set(DESCRIBED_AS)


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_node_points_at_an_id_the_graph_does_not_define(
    heads: dict[str, Head], name: str
) -> None:
    """A reference to nothing reads as a described page and is an empty one.

    `"about": {"@id": ...}` naming a node the graph does not carry is dropped
    by every consumer silently rather than complained about, so the page goes
    on looking described while saying nothing about what it is about.
    """
    nodes = graph_of(heads, name)
    for node in nodes.values():
        for key, value in node.items():
            if isinstance(value, dict) and "@id" in value:
                assert value["@id"] in nodes, (
                    f"{name}: {node['@type']}.{key} points at an undefined @id"
                )


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_property_is_empty(heads: dict[str, Head], name: str) -> None:
    """An empty string reads as "stated" to everything that looks at it."""
    for node in graph_of(heads, name).values():
        for key, value in node.items():
            assert value != "", f"{name}: {node['@type']}.{key} is an empty string"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_page_node_repeats_the_pages_own_head(heads: dict[str, Head], name: str) -> None:
    head = heads[name]
    webpage = node_of(heads, name, "WebPage")
    assert webpage["name"] == head.title
    assert webpage["description"] == head.meta["description"]
    assert webpage["url"] == head.canonical
    assert webpage["url"] == head.meta["og:url"]
    assert webpage["inLanguage"] == head.lang


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_site_node_repeats_what_the_head_calls_the_site(
    heads: dict[str, Head], name: str
) -> None:
    head = heads[name]
    website = node_of(heads, name, "WebSite")
    assert website["name"] == head.meta["og:site_name"]
    assert website["inLanguage"] == head.lang
    # Every page's site node names the site, not the page, so all five agree
    # and none of them is the page's own canonical except the front page's.
    assert website["url"] == PUBLISHED_AT
    assert node_of(heads, name, "WebPage")["isPartOf"] == {"@id": website["@id"]}


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_image_node_repeats_the_card_the_head_names(heads: dict[str, Head], name: str) -> None:
    head = heads[name]
    image = node_of(heads, name, "ImageObject")
    assert image["url"] == head.meta["og:image"]
    assert image["caption"] == head.meta["og:image:alt"]
    assert str(image["width"]) == head.meta["og:image:width"]
    assert str(image["height"]) == head.meta["og:image:height"]


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_image_nodes_dimensions_are_the_published_pngs_own(
    built: Path, heads: dict[str, Head], name: str
) -> None:
    """The other half of the same claim.

    The tags and the node can agree with each other and both be wrong about the
    file, which is what they were while 1200 and 630 were typed into the
    template: re-render the card at another size and every page would have gone
    on announcing the old one with nothing red. IHDR is the first chunk of
    every PNG; its width and height are big-endian 32-bit fields at offsets 16
    and 20.
    """
    header = (built / heads[name].meta["og:image"].rsplit("/", 1)[-1]).read_bytes()[:24]
    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    image = node_of(heads, name, "ImageObject")
    assert (image["width"], image["height"]) == (
        int.from_bytes(header[16:20], "big"),
        int.from_bytes(header[20:24], "big"),
    )


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_software_node_repeats_the_packaging_metadata(
    heads: dict[str, Head], project: dict[str, object], name: str
) -> None:
    urls = project["urls"]
    assert isinstance(urls, dict)
    software = node_of(heads, name, "SoftwareApplication")
    assert software["alternateName"] == project["name"]
    assert software["description"] == project["description"]
    assert software["url"] == urls["Homepage"]
    assert software["codeRepository"] == urls["Repository"]
    assert node_of(heads, name, "WebPage")["about"] == {"@id": software["@id"]}


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_the_software_node_states_no_version(heads: dict[str, Head], name: str) -> None:
    """Deliberate, and the reason is on the record rather than in a commit.

    These pages are built from `main`, which carries the version being
    prepared; the index carries the last one released, and the two have
    differed for most of this project's life. A `softwareVersion` here would
    announce a release that does not exist yet, to consumers that read
    structured data and to nobody in a position to see it was wrong. A number
    published where the real one was unavailable is the defect this harness
    exists to catch in other people's features.
    """
    assert "softwareVersion" not in node_of(heads, name, "SoftwareApplication")


def test_the_page_and_the_packaging_agree_on_where_this_project_lives(
    heads: dict[str, Head], project: dict[str, object]
) -> None:
    """Three files now state this project's two addresses; they are held equal.

    `pyproject.toml` states them for the PyPI page, the generator states them
    for the canonical and the footer link, and the graph states them again.
    They were already two copies before any of this, so the node is not what
    made them capable of drifting -- but it is the occasion to stop them.
    """
    urls = project["urls"]
    assert isinstance(urls, dict)
    assert heads["index.html"].canonical == urls["Homepage"]
    for name in PAGE_NAMES:
        assert heads[name].canonical.startswith(str(urls["Homepage"]))


def _assert_no_harvest(blocks: str, types: set[str], where: str) -> None:
    lowered = blocks.casefold()
    for word in HARVEST_WORDS:
        assert word not in lowered, f"{where} carries the harvest term {word!r}"
    solicited = types & set(HARVEST_TYPES)
    assert not solicited, f"{where} carries the harvest node type {sorted(solicited)}"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_it_solicits_no_dataset_harvest(heads: dict[str, Head], name: str) -> None:
    """Deliberate and permanent, not an oversight to be filled in later.

    A `Dataset` node, or DCAT beside it, is not a description: it is an
    invitation. It exists so that dataset search engines and state open-data
    catalogs harvest the thing it names and list it as a dataset of record, and
    a catalog listing is far easier to acquire than to withdraw. This project
    emits evaluation packs about somebody's deployed feature and cross-
    references them to a published state framework; whether any of that should
    solicit that indexing is an open question with an owner's name on it, and
    the answer is not "whatever the last person to edit the template assumed".

    Saying "this page is about a piece of software" asks for none of it. This
    test is here so the difference stays a decision somebody makes rather than
    a line somebody adds.
    """
    types = {str(node["@type"]) for node in graph_of(heads, name).values()}
    _assert_no_harvest("".join(heads[name].ld_blocks), types, name)


@pytest.mark.parametrize("term", HARVEST_WORDS + tuple(sorted(HARVEST_TYPES)))
def test_the_harvest_scan_rejects_the_vocabulary_it_names(term: str) -> None:
    """The demonstration the scan above would otherwise never get.

    It passes because the words are simply not in the graph, and it would go on
    passing if `HARVEST_WORDS` were emptied, if the `casefold()` were dropped,
    or if `PAGE_NAMES` went stale. This is the rule with the most at stake on
    the page, so each term is run through the same scanner in the shape a real
    node would carry it.
    """
    with pytest.raises(AssertionError, match="harvest"):
        _assert_no_harvest(json.dumps({"@type": term, term: term}), {term}, "synthetic.html")


def _installed(name: str = "", summary: str = "", urls: tuple[str, ...] = ()) -> Message:
    """A stand-in for the installed distribution's metadata.

    `importlib.metadata` hands back an `email.message.Message`, whose
    `__getitem__` answers `None` for a header that is not there rather than
    raising. That is the whole reason the generator guards these reads, so the
    stand-in has to behave the same way: a dict would raise and the tests below
    would be checking a failure mode the real thing does not have.
    """
    message = Message()
    if name:
        message["Name"] = name
    if summary:
        message["Summary"] = summary
    for url in urls:
        message["Project-URL"] = url
    return message


LIVE_URLS = (
    "Homepage, https://chelseakr.github.io/gauntlet/",
    "Repository, https://github.com/ChelseaKR/gauntlet",
)


@pytest.mark.parametrize(
    ("installed", "missing"),
    [
        (_installed(summary="A sentence.", urls=LIVE_URLS), "Name"),
        (_installed(name="gauntlet-evals", urls=LIVE_URLS), "Summary"),
        (_installed(name="gauntlet-evals", summary="A sentence.", urls=LIVE_URLS[1:]), "Homepage"),
        (
            _installed(name="gauntlet-evals", summary="A sentence.", urls=LIVE_URLS[:1]),
            "Repository",
        ),
    ],
)
def test_packaging_metadata_that_states_nothing_is_refused(
    installed: Message, missing: str
) -> None:
    """A field that is not there must stop the build, not become the word "None".

    `Message.__getitem__` answers `None` for an absent header, so an unguarded
    read renders the string "None" into the page as this project's description
    or its address: a value invented because the real one was unavailable,
    which is the defect class this harness exists to catch elsewhere. The
    refusal names the field and says how to fix the environment.
    """
    with (
        mock.patch("gauntlet.site.distribution_metadata", return_value=installed),
        pytest.raises(LookupError, match=missing),
    ):
        render_site(load_action(ACTION))


def test_a_render_with_no_card_to_read_refuses(tmp_path: Path) -> None:
    """The head cannot state a size it could not read.

    `build_site` refuses a missing card before it renders anything, but
    `render_site` is a public entry point of its own and would otherwise reach
    the PNG read with nothing to read.
    """
    with (
        mock.patch("gauntlet.site.ASSETS", tmp_path / "not-here"),
        pytest.raises(FileNotFoundError, match=re.escape("social-card.png")),
    ):
        render_site(load_action(ACTION))


def test_a_card_that_is_not_a_png_refuses(tmp_path: Path) -> None:
    """The offsets IHDR is read at mean nothing in another format.

    Reading bytes 16 to 24 of an arbitrary file yields two plausible integers
    rather than an error, so the pages would announce a size that is not a size
    at all. The signature is checked first for that reason.
    """
    (tmp_path / "social-card.png").write_bytes(b"GIF89a" + bytes(64))
    with (
        mock.patch("gauntlet.site.ASSETS", tmp_path),
        pytest.raises(ValueError, match=re.escape("is not a PNG")),
    ):
        render_site(load_action(ACTION))


# ---------------------------------------------------------------------------
# Claims
# ---------------------------------------------------------------------------

FORBIDDEN_CLAIMS = (
    "approved by the state",
    "endorsed by the state of california.",
    "certified by cdt",
    "california-compliant",
    "simm 5305-f compliant",
    "state-approved",
    "officially recognized",
)

PACKAGE_BADGES = ("img.shields.io", "pypi.org/project", "badge.fury.io", "pypi version")


def _assert_no_claim(text: str, where: str, phrases: tuple[str, ...], verb: str) -> None:
    for phrase in phrases:
        assert phrase not in text, f"{where} {verb} {phrase!r}"


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_page_claims_state_approval_or_endorsement(built: Path, name: str) -> None:
    text = (built / name).read_text(encoding="utf-8").casefold()
    _assert_no_claim(text, name, FORBIDDEN_CLAIMS, "claims")


@pytest.mark.parametrize("phrase", FORBIDDEN_CLAIMS + PACKAGE_BADGES)
def test_the_page_claim_rules_reject_the_phrases_they_name(phrase: str) -> None:
    """The negative control the page scans never had.

    Both page scans pass because the phrases are simply not in the rendered
    HTML, and both would keep passing if their tuples were emptied, if the
    ``casefold()`` were dropped, or if ``PAGE_NAMES`` went stale. These are the
    highest stakes rules on the site and were the only ones with no
    demonstration that they bite. Each phrase is run through the same scanner
    here, in the casing a real page would carry.
    """
    phrases = FORBIDDEN_CLAIMS if phrase in FORBIDDEN_CLAIMS else PACKAGE_BADGES
    doctored = f"<p>See {phrase.upper()} for details.</p>".casefold()
    with pytest.raises(AssertionError, match=r"claims|implies"):
        _assert_no_claim(doctored, "synthetic.html", phrases, "claims")


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_no_page_implies_a_published_package(built: Path, name: str) -> None:
    text = (built / name).read_text(encoding="utf-8").casefold()
    _assert_no_claim(text, name, PACKAGE_BADGES, "implies a published package via")
    # PyPI may be named, but only by the notice that says what is on it: the
    # harness, as gauntlet-evals, and never the action.
    assert text.count("pypi") == text.count("published to pypi as gauntlet-evals")


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_page_carries_the_alignment_notice(built: Path, name: str) -> None:
    """The notice is the harness's own constant, so it cannot drift from the pack.

    Previously this asserted only ``ALIGNMENT_NOTICE.split(". ")[0]``, the first
    sentence, while the docstring promised the whole notice could not drift. The
    middle of it could have been rewritten or dropped with this test green. The
    page escapes the text for HTML, so the whole notice is compared in its
    escaped form rather than shortened to fit.
    """
    text = (built / name).read_text(encoding="utf-8")
    assert escape(ALIGNMENT_NOTICE, quote=False) in text
    assert "have not reviewed, approved, endorsed, or certified" in text


def test_the_front_page_says_what_it_is_not_before_the_quickstart() -> None:
    """The framing is load-bearing. Buried, it is not doing its job."""
    page = render_site(load_action(ACTION))["index.html"]
    not_a_certification = page.index("Not a compliance certification")
    assert not_a_certification < page.index("Quickstart")
    assert not_a_certification < page.index("git clone")
    for phrase in ("Not a model benchmark", "Not a red-team service"):
        assert phrase in page


def test_the_california_page_leads_with_the_alignment_notice() -> None:
    page = render_site(load_action(ACTION))["california.html"]
    body = page.split('<main id="content">')[1]
    assert body.index("Aligned to, not approved or endorsed by") < body.index("What it is for")


def test_the_california_page_omits_every_unverified_identifier_from_the_mapping() -> None:
    """The omitted list stays omitted: named as omitted, never cited as support."""
    page = render_site(load_action(ACTION))["california.html"]
    mapping_table = page.split('id="cap-mapping"')[1].split("</table>")[0]
    for item in UNVERIFIED_IDENTIFIERS:
        head = item.identifier.split(":")[0].split(",")[0].strip()
        assert head not in mapping_table, f"{head} is cited in the mapping table"
        assert item.identifier in page, f"{item.identifier} is not listed as omitted"


# ---------------------------------------------------------------------------
# Counts: counted by the harness, never typed
# ---------------------------------------------------------------------------


def test_the_gate_table_matches_what_the_harness_loads(built: Path) -> None:
    """The site's inventory is rendered from the same function make inventory uses."""
    inventory = build_inventory(builtin_suites())
    text = (built / "gates.html").read_text(encoding="utf-8")
    table = text.split('id="cap-inventory"')[1].split("</table>")[0]
    for gate in inventory.gates:
        cells = "".join(
            f'<td class="num">{gate.counts_by_language[code]}</td>' for code in inventory.languages
        )
        row = (
            f'<th scope="row"><code>{gate.gate}</code></th>'
            f"<td><code>{gate.suite}</code></td>"
            f'<td class="num">{gate.threshold * 100:g}%</td>'
            f'{cells}<td class="num">{gate.total}</td>'
        )
        assert row in table, f"the site's row for {gate.gate} is not the harness's row"
    assert f"{len(inventory.gates)} gates, {inventory.total_cases} cases." in text


def test_the_gate_table_moves_when_a_case_is_added() -> None:
    """The counts are computed, not copied. Prove it by changing the input.

    The previous version of this test changed nothing. It rendered the page
    once and asserted that ``total_cases`` appeared and ``total_cases + 1`` did
    not, which cannot fail: ``total_cases`` is the sum of every count in the
    table, so it is the largest number the table can hold and no cell can ever
    carry one more than it. The docstring promised a mutation experiment the
    body never performed.
    """
    suites = builtin_suites()
    baseline_inventory = build_inventory(suites)
    baseline = gates_page(baseline_inventory)

    # Change the input: one more Spanish grounding case, nothing else touched.
    grounding = next(suite for suite in suites if suite.gate == "grounding")
    with_extra = replace(
        grounding,
        cases=(*grounding.cases, replace(grounding.cases[0], id="gnd-es-added", language="es")),
    )
    moved_inventory = build_inventory(
        tuple(with_extra if suite is grounding else suite for suite in suites)
    )
    moved = gates_page(moved_inventory)

    # The counts moved by exactly one, in the total and in the Spanish column.
    assert moved_inventory.total_cases == baseline_inventory.total_cases + 1
    moved_gate = next(gate for gate in moved_inventory.gates if gate.gate == "grounding")
    base_gate = next(gate for gate in baseline_inventory.gates if gate.gate == "grounding")
    assert moved_gate.counts_by_language["es"] == base_gate.counts_by_language["es"] + 1
    assert moved_gate.counts_by_language["en"] == base_gate.counts_by_language["en"]

    # And the rendered page moved with them, which is the claim being tested.
    assert moved != baseline
    assert (
        f"{len(baseline_inventory.gates)} gates, {baseline_inventory.total_cases} cases."
        in baseline
    )
    assert (
        f"{len(baseline_inventory.gates)} gates, {baseline_inventory.total_cases} cases."
        not in moved
    )
    assert f"{len(moved_inventory.gates)} gates, {moved_inventory.total_cases} cases." in moved


def test_the_published_page_carries_the_harness_count() -> None:
    """The page the build publishes, not one rendered from a doctored inventory."""
    inventory = build_inventory(builtin_suites())
    page = render_site(load_action(ACTION))["gates.html"]
    assert f"{len(inventory.gates)} gates, {inventory.total_cases} cases." in page


def test_the_evidence_excerpts_are_real_output(built: Path) -> None:
    """Rebuild the same runs here and require the page to carry them in full.

    Not a substring of an excerpt, and not a paraphrase: the whole section, as
    the reporter rendered it, escaped for HTML and nothing else.
    """
    healthy = healthy_run()
    broken = broken_run()
    clean_document = render_markdown(build_evidence_pack(healthy.to_dict()))
    broken_document = render_markdown(build_evidence_pack(broken.to_dict(), healthy.to_dict()))
    text = (built / "evidence.html").read_text(encoding="utf-8")
    for document, heading in (
        (clean_document, "## What failed"),
        (broken_document, "## What failed"),
        (broken_document, "## Run-to-run drift"),
    ):
        excerpt = escape(markdown_section(document, heading), quote=True)
        assert excerpt in text, f"the page does not carry the {heading!r} section verbatim"
    assert "uncited answer" in text, "the failing excerpt does not show why a case failed"


def test_the_evidence_page_carries_the_clean_run_caveat(built: Path) -> None:
    text = (built / "evidence.html").read_text(encoding="utf-8")
    assert CLEAN_RUN_CAVEAT in text
    for item in NOT_ESTABLISHED:
        assert item.replace("'", "&#x27;") in text or item in text


def test_the_healthy_run_the_site_shows_is_a_passing_run() -> None:
    run = healthy_run()
    assert run.passed
    assert run.gates


def test_the_broken_run_the_site_shows_actually_fails() -> None:
    run = broken_run()
    assert not run.passed
    assert any(not gate.passed for gate in run.gates)


def test_the_overview_prints_the_command_output_it_says_it_prints(built: Path) -> None:
    """The quickstart's sample output is generated, not transcribed."""
    text = (built / "index.html").read_text(encoding="utf-8")
    for line in run_summary_lines(healthy_run()):
        assert line.strip() in text


# A whole number standing on its own in a sentence. Identifiers keep their shape and
# are not matched: "SIMM 5305-F", "SAM 4986.9", "Apache-2.0" and "sha256" all have a
# letter, a hyphen or a dot against the digits.
STANDALONE_NUMBER = re.compile(r"(?<![\w.\-/])\d+(?![\w.\-/])")

# Standalone numbers that no run produced. Each is here because it was checked, and a
# new one has to be added deliberately rather than slipping in.
REVIEWED_NUMBERS: dict[str, str] = {
    "1": "the exit code gauntlet run uses for a failed gate",
    "2": "the exit code gauntlet run uses when the harness itself could not run",
    "4": (
        "the exit code gauntlet run uses when the run cannot be scored, and the 4 in "
        "Google Analytics 4, the product privacy.html names"
    ),
    "14": "the event-data retention in months privacy.html states, analytics.GA4_DATA_RETENTION",
    "4986": "the SAM 4986 series, named while explaining the correction made by reading",
    "0002": "the ADR number the action page cites for how the action is meant to be pinned",
}


@pytest.mark.parametrize("name", PAGE_NAMES)
def test_every_number_in_prose_was_counted_or_reviewed(built: Path, name: str) -> None:
    """A page that can print a figure nothing counted is what this project avoids."""
    inventory = build_inventory(builtin_suites())
    regression = build_regression_bundle()
    otel_spans = extract_otel_spans(regression.candidate_otel)
    counted = {
        str(inventory.total_cases),
        str(len(inventory.gates)),
        str(len(inventory.defined_gates)),
        str(len(regression.suites)),
        str(regression.candidate_vital_signs.total_cases),
        str(regression.candidate_vital_signs.passed_cases),
        str(regression.candidate_vital_signs.failed_cases),
        str(regression.candidate_vital_signs.harmful_action_count),
        str(len(otel_spans)),
    }
    counted |= {str(value) for value in inventory.totals_by_language.values()}
    counted |= {str(gate.total) for gate in inventory.gates}
    counted |= {
        str(count) for gate in inventory.gates for count in gate.counts_by_language.values()
    }
    for chunk in parse(built / name).prose:
        for match in STANDALONE_NUMBER.findall(chunk):
            assert match in counted or match in REVIEWED_NUMBERS, (
                f"{name}: {match!r} in prose is neither counted nor on the reviewed list"
            )


def test_the_reviewed_number_list_has_no_stale_entries(built: Path) -> None:
    """A reviewed number nothing prints any more is a rule nobody is following."""
    printed = {
        match
        for name in PAGE_NAMES
        for chunk in parse(built / name).prose
        for match in STANDALONE_NUMBER.findall(chunk)
    }
    assert set(REVIEWED_NUMBERS) <= printed, set(REVIEWED_NUMBERS) - printed


# ---------------------------------------------------------------------------
# Determinism
# ---------------------------------------------------------------------------


def test_the_build_is_byte_identical_twice(tmp_path: Path) -> None:
    first = render_site(load_action(ACTION))
    second = render_site(load_action(ACTION))
    assert first == second
    out = tmp_path / "site"
    build_site(out, action_file=ACTION)
    written = {path.name: path.read_text(encoding="utf-8") for path in out.glob("*.html")}
    assert written == first


def test_a_generated_date_appears_only_when_one_is_given(tmp_path: Path) -> None:
    without = render_site(load_action(ACTION))["index.html"]
    assert "Built on" not in without
    with_date = render_site(load_action(ACTION), generated="2026-08-07")["index.html"]
    assert "Built on 2026-08-07" in with_date


# ---------------------------------------------------------------------------
# Contrast. WCAG 2.2: 1.4.3 for text, 1.4.11 for the non-text boundaries.
# ---------------------------------------------------------------------------


def relative_luminance(color: str) -> float:
    """WCAG relative luminance of an sRGB hex color."""
    raw = color.lstrip("#")
    channels = [int(raw[index : index + 2], 16) / 255 for index in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    """WCAG contrast ratio, at least 1.0 whichever way round the pair is given."""
    lighter, darker = sorted((relative_luminance(first), relative_luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


TEXT_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("ink", "surface", "body copy on the page background"),
    ("ink", "surface-raised", "table body text and the nav bar"),
    ("ink", "notice-bg", "the notice text"),
    ("ink", "code-bg", "code samples and inline code"),
    ("ink", "ok-bg", "text inside a passing status fill"),
    ("ink", "danger-bg", "text inside a failing status fill"),
    ("ink-2", "surface", "the standfirst and the footer"),
    ("ink-2", "surface-raised", "definition-list descriptions in a card"),
    ("ink-2", "notice-bg", "a second paragraph inside a notice"),
    ("ink-2", "code-bg", "inline code inside secondary text"),
    ("ink-3", "surface", "the eyebrow above each h1"),
    ("ink-3", "surface-raised", "column headers and table captions"),
    ("accent", "surface", "links in body copy"),
    ("accent", "surface-raised", "links in the nav bar and in cards"),
    ("accent", "notice-bg", "the link inside the alignment notice"),
    ("ok", "ok-bg", "passing badge foreground on passing badge fill"),
    ("ok", "surface-raised", "passing OTLP waterfall status label"),
    ("ok", "surface", "passing status text on page background"),
    ("danger", "danger-bg", "failing badge foreground on failing badge fill"),
    ("danger", "surface-raised", "failing OTLP waterfall status label"),
    ("danger", "surface", "failing status text on page background"),
)
"""Every foreground and background the stylesheet puts together. All of this text is
under 24px and none of it is bold at 19px or more, so 4.5:1 applies throughout."""

BOUNDARY_PAIRS: tuple[tuple[str, str, str], ...] = (
    ("rule-strong", "surface", "the notice border against the page"),
    ("rule-strong", "notice-bg", "the notice border against its own fill"),
    ("rule-strong", "surface-raised", "the skip link's border when it is focused"),
    ("accent", "surface", "the focus outline on a link"),
    ("accent", "surface-raised", "the focus outline inside the nav bar"),
    ("ok", "surface-raised", "passing badge and OTLP bar border on raised surface"),
    ("danger", "surface-raised", "regressed card border and OTLP bar border on raised surface"),
    ("danger", "surface", "regressed card border against page surface"),
)
"""Boundaries that carry meaning or mark a control, held to 1.4.11's 3:1."""

TEXT_MINIMUM = 4.5
BOUNDARY_MINIMUM = 3.0
PALETTES = {"light": LIGHT, "dark": DARK}


@pytest.mark.parametrize("theme", sorted(PALETTES))
@pytest.mark.parametrize("pair", TEXT_PAIRS, ids=lambda pair: f"{pair[0]}-on-{pair[1]}")
def test_text_meets_wcag_contrast(theme: str, pair: tuple[str, str, str]) -> None:
    foreground, background, where = pair
    ratio = contrast(PALETTES[theme][foreground], PALETTES[theme][background])
    assert ratio >= TEXT_MINIMUM, f"{theme}: {where} is {ratio:.2f}:1, below {TEXT_MINIMUM}:1"


@pytest.mark.parametrize("theme", sorted(PALETTES))
@pytest.mark.parametrize("pair", BOUNDARY_PAIRS, ids=lambda pair: f"{pair[0]}-on-{pair[1]}")
def test_boundaries_meet_wcag_non_text_contrast(theme: str, pair: tuple[str, str, str]) -> None:
    foreground, background, where = pair
    ratio = contrast(PALETTES[theme][foreground], PALETTES[theme][background])
    assert ratio >= BOUNDARY_MINIMUM, (
        f"{theme}: {where} is {ratio:.2f}:1, below {BOUNDARY_MINIMUM}:1"
    )


def test_both_palettes_define_exactly_the_same_tokens() -> None:
    """A token defined in one theme only leaves a color inherited from the host."""
    assert set(LIGHT) == set(DARK)


def test_every_token_is_used_by_the_stylesheet() -> None:
    for token in LIGHT:
        assert f"var(--{token})" in STYLESHEET, f"--{token} is defined but never used"


# Tokens the stylesheet uses only as a decorative boundary. WCAG 1.4.11 applies
# to a boundary that carries meaning or marks a control; a hairline that only
# separates does not. Naming them here makes that a recorded decision rather
# than an omission, and the test below turns red if a new token appears in the
# stylesheet without landing in one list or the other.
DECORATIVE_TOKENS = frozenset({"rule"})

_FOREGROUND_IN_CSS = re.compile(r"(?<!-)\bcolor:\s*var\(--([a-z0-9-]+)\)")
_BACKGROUND_IN_CSS = re.compile(r"background(?:-color)?:\s*var\(--([a-z0-9-]+)\)")


def test_every_color_the_stylesheet_pairs_is_actually_measured() -> None:
    """Close the loop the other way: from the stylesheet back to the pair lists.

    ``TEXT_PAIRS`` says it is "every foreground and background the stylesheet
    puts together", but the tuple is written by hand and nothing checked it
    against the stylesheet, so a new color pairing added to the CSS was
    silently unmeasured and no test went red. ``test_every_token_is_used_by_the
    _stylesheet`` already closes this loop for the token definitions; this does
    it for the pairings.

    What this settles is that no color the stylesheet paints text with, and no
    color it paints behind text, is missing from the measured set. What it
    cannot settle is whether the specific pairings are the ones the cascade
    actually produces: that needs a renderer, and README.md says so.
    """
    measured_foregrounds = {pair[0] for pair in TEXT_PAIRS} | {pair[0] for pair in BOUNDARY_PAIRS}
    measured_backgrounds = {pair[1] for pair in TEXT_PAIRS} | {pair[1] for pair in BOUNDARY_PAIRS}

    foregrounds = set(_FOREGROUND_IN_CSS.findall(STYLESHEET))
    backgrounds = set(_BACKGROUND_IN_CSS.findall(STYLESHEET))
    assert foregrounds, "no text color was found in the stylesheet; the rule would be vacuous"
    assert backgrounds, "no background was found in the stylesheet; the rule would be vacuous"

    assert foregrounds <= measured_foregrounds, (
        f"the stylesheet paints text in {sorted(foregrounds - measured_foregrounds)}, "
        "which no contrast pair measures"
    )
    assert backgrounds <= measured_backgrounds, (
        f"the stylesheet paints backgrounds in {sorted(backgrounds - measured_backgrounds)}, "
        "which no contrast pair measures"
    )

    # And nothing measured has dropped out of the stylesheet, so a pair list
    # cannot quietly accumulate colors the site no longer uses.
    for token in measured_foregrounds | measured_backgrounds:
        assert f"var(--{token})" in STYLESHEET, f"--{token} is measured but no longer used"

    # Every defined token is either painted, measured, or recorded as decorative.
    unaccounted = set(LIGHT) - foregrounds - backgrounds - DECORATIVE_TOKENS
    unaccounted -= measured_foregrounds | measured_backgrounds
    assert not unaccounted, f"{sorted(unaccounted)} is neither measured nor recorded as decorative"


def test_the_stylesheet_defines_both_themes_and_honors_an_explicit_choice() -> None:
    assert "@media (prefers-color-scheme: dark)" in STYLESHEET
    assert ':root:not([data-theme="light"])' in STYLESHEET
    assert ':root[data-theme="dark"]' in STYLESHEET
    assert "background: var(--surface)" in STYLESHEET


def test_a_known_contrast_is_computed_correctly() -> None:
    """Anchor the arithmetic: black on white is 21:1, and a color on itself is 1:1."""
    assert round(contrast("#000000", "#ffffff"), 2) == 21.0
    assert round(contrast("#14509c", "#14509c"), 2) == 1.0


# ---------------------------------------------------------------------------
# The action metadata the site reads, and the CLI entry point
# ---------------------------------------------------------------------------


def test_the_action_tables_are_read_from_the_action_definition() -> None:
    action = load_action(ACTION)
    names = {field.name for field in action.inputs}
    assert {"cases", "target-url", "target-callable", "baseline"} <= names
    outputs = {field.name for field in action.outputs}
    assert {"passed", "gates-failed", "cases-total", "results-digest"} <= outputs
    page = render_site(action)["action.html"]
    for field in action.inputs:
        assert f"<code>{field.name}</code>" in page
    for field in action.outputs:
        assert f"<code>{field.name}</code>" in page


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("[]", "top level must be a mapping"),
        ("inputs: {}\noutputs: {a: {description: x}}", "'inputs' is missing or empty"),
        ("inputs: {a: {description: x}}\noutputs: {}", "'outputs' is missing or empty"),
        ("inputs: {a: []}\noutputs: {b: {description: x}}", "is not a mapping"),
        ("inputs: {a: {description: '  '}}\noutputs: {b: {description: x}}", "no description"),
    ],
)
def test_a_malformed_action_definition_is_rejected(
    tmp_path: Path, document: str, message: str
) -> None:
    path = tmp_path / "action.yml"
    path.write_text(document, encoding="utf-8")
    with pytest.raises(ActionMetadataError, match=re.escape(message)):
        load_action(path)


def test_an_action_default_of_none_reads_as_empty(tmp_path: Path) -> None:
    path = tmp_path / "action.yml"
    path.write_text(
        "inputs:\n  a:\n    description: does a thing\n    default: null\n"
        "outputs:\n  b:\n    description: reports a thing\n",
        encoding="utf-8",
    )
    assert load_action(path).inputs[0].default == ""


def test_markdown_section_refuses_a_heading_that_is_not_there() -> None:
    with pytest.raises(ValueError, match="no section"):
        markdown_section("# doc\n\n## Present\n\ntext\n", "## Absent")


def test_markdown_section_stops_at_the_next_section() -> None:
    document = "## One\n\nfirst\n\n## Two\n\nsecond\n"
    assert markdown_section(document, "## One") == "## One\n\nfirst"
    assert markdown_section(document, "## Two") == "## Two\n\nsecond"


def test_a_table_row_of_the_wrong_width_is_a_build_error() -> None:
    table = Table(
        slug="broken",
        caption="A table whose row does not match its columns.",
        columns=(Column("One"), Column("Two")),
        rows=(("only",),),
    )
    with pytest.raises(ValueError, match="argument 2 is shorter"):
        render_table(table)


def test_the_cli_writes_the_site(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "site"
    code = main(["site", "--out", str(out), "--action-file", str(ACTION)])
    assert code == 0
    assert (out / "index.html").exists()
    assert "wrote" in capsys.readouterr().out


def test_the_cli_reports_a_missing_action_definition(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["site", "--out", str(tmp_path / "site"), "--action-file", str(tmp_path / "nope.yml")]
    )
    assert code == 2
    assert "error:" in capsys.readouterr().err


def test_regression_page_renders_real_evidence_diff_vital_signs_and_otlp_spans(
    built: Path,
) -> None:
    """regression.html renders real build-time evidence digests, deltas, and OTLP spans."""
    bundle = build_regression_bundle()
    text = (built / "regression.html").read_text(encoding="utf-8")
    assert str(bundle.baseline_pack["results_digest"]) in text
    assert str(bundle.candidate_pack["results_digest"]) in text
    for dim in ("Grounding", "Tool Discipline", "Refusal Honesty", "Budget Compliance"):
        assert dim in text
    for filter_id in ("filter-all", "filter-regressions", "filter-unchanged"):
        assert f'id="{filter_id}"' in text
        assert f'for="{filter_id}"' in text
    assert "estimate_unverified_bill" in text
    assert "OWASP-LLM06" in text
    spans = extract_otel_spans(bundle.candidate_otel)
    assert len(spans) > 10
    for span in spans[:6]:
        assert str(span["spanId"]) in text


def test_index_and_readme_document_cross_portfolio_dogfooding(built: Path) -> None:
    """Both index.html and README.md document the three portfolio targets and workflow."""
    index_html = (built / "index.html").read_text(encoding="utf-8")
    readme_text = (ROOT / "README.md").read_text(encoding="utf-8")
    for target in (
        "ChelseaKR/ca-tariff-parse",
        "ChelseaKR/fhir-scorecard",
        "ChelseaKR/fare-policy-assistant",
        "evals.chelseakr.com",
    ):
        assert target in index_html, f"{target} missing from index.html"
        assert target in readme_text, f"{target} missing from README.md"
    assert 'href="regression.html"' in index_html
    assert "## Field findings" in readme_text
    assert "## Architecture and operational scale" in readme_text
    assert "flowchart LR" in readme_text
