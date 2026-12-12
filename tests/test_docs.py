"""The public Markdown pages: a long page's table of contents lists its ## and ###
headings, linked to the anchors GitHub gives them, between <!-- toc --> and <!-- /toc -->
(on a failure, paste the block the message shows); and every link into the repository
names a file that exists and, in a page, a heading it has."""

import re
import subprocess
import unicodedata
from itertools import pairwise
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

import pytest
from markdown_it import MarkdownIt
from markdown_it.common.utils import escapeHtml

ROOT = Path(__file__).parent.parent
START, END = "<!-- toc -->", "<!-- /toc -->"
# A page longer than this needs a table of contents; a shorter one may have one.
TOC_LINES = 200
# The repository's own pages and images on GitHub, which the PyPI pages link to by
# absolute URL.
REPO_URL = re.compile(
    r"https://(?:github\.com/placheckij/claude-remote-mcp/(?:blob|tree)/main"
    r"|raw\.githubusercontent\.com/placheckij/claude-remote-mcp/main)/(?P<path>[^?#]*)"
)
# Links inside raw HTML, such as the diagram's <picture>.
HTML_LINK = re.compile(r"""\b(?:href|src|srcset)\s*=\s*["']([^"']*)["']""")
# CommonMark, plus the GitHub tables these pages use.
MARKDOWN = MarkdownIt("commonmark").enable(["table", "strikethrough"])


def _public_files() -> set[str]:
    """Tracked or addable files: the local-only ones are ignored, so they're not here.
    Outside a git checkout, none: test_the_public_pages_are_found fails, and the rest of
    the suite still runs."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {path for path in listed.split("\0") if path}


PUBLIC = _public_files()
PAGES = sorted(path for path in PUBLIC if path.endswith(".md"))


def _label_and_text(inline) -> tuple[str, str]:
    """A heading as the TOC shows it (its source, so it renders the same) and as rendered
    text, which GitHub makes the anchor from."""
    # A line break in an underlined heading renders as "\n", which GitHub's slugger drops
    # with the other control characters.
    text = "".join(
        child.content
        for child in inline.children or []
        if child.type in ("text", "code_inline")
    )
    # An underlined heading's lines become one.
    label = " ".join(line.strip() for line in inline.content.splitlines())
    return label, text.strip()


def _slug(text: str) -> str:
    """GitHub's: lowercase, letters (with their accents), numbers, "-" and "_" kept, other
    punctuation and symbols dropped, spaces to "-"."""
    kept = (
        c for c in text.lower() if c in "-_ " or unicodedata.category(c)[0] in "LMN"
    )
    return "".join(kept).replace(" ", "-")


def headings(markdown: str) -> list[tuple[int, str, str]]:
    """(level, TOC label, anchor) of every heading, in order."""
    found = []
    # GitHub's slugger: a taken slug gets the next free -1, -2, …, counted per original.
    taken: dict[str, int] = {}
    tokens = MARKDOWN.parse(markdown)
    for opening, inline in pairwise(tokens):
        if opening.type != "heading_open":
            continue
        label, text = _label_and_text(inline)
        original = slug = _slug(text)
        while slug in taken:
            taken[original] += 1
            slug = f"{original}-{taken[original]}"
        taken[slug] = 0
        found.append((int(opening.tag[1]), label, slug))
    return found


def toc(markdown: str) -> str:
    # The README's link reference definitions: "[docs]" in a heading is a link if one names it.
    env: dict = {}
    MARKDOWN.parse(markdown, env)
    entries = []
    for level, label, anchor in headings(markdown):
        if level not in (2, 3):
            continue
        shown = MARKDOWN.renderInline(label, env)
        # A link, autolink or <a> (any case) would be a link inside the entry's own.
        if re.search(r"<a[\s/>]", shown, re.IGNORECASE):
            raise ValueError(
                f"heading {label!r} has a link; move the link out of the heading"
            )
        link = f"[{label}](#{anchor})"
        # The entry must render as one link to the heading, showing its text (an unbalanced
        # "[" would end it early), with the href as the renderer writes it.
        href = escapeHtml(MARKDOWN.normalizeLink(f"#{anchor}"))
        if MARKDOWN.renderInline(link, env) != f'<a href="{href}">{shown}</a>':
            raise ValueError(
                f"heading {label!r} breaks its TOC link; escape its [ and ] as \\[ and \\]"
            )
        entries.append(f"{'  ' * (level - 2)}- {link}")
    return "\n".join([START, "**Contents**", "", *entries, END])


def test_anchors_are_githubs() -> None:
    markdown = "\n".join(
        [
            "# Title",
            "## Optional: Cloudflare Access with a service token",
            "### When it's stopped or removed",
            "## As a service on macOS (launchd)",
            "```sh",
            "# a comment, not a heading",
            "```",
            "#### Restart, stop, uninstall",
            "#### Restart, stop, uninstall",
            "## Install with mcp-gateway setup",
            "## Step",
            "## Step 1",
            "## Step",
            "## *Emphasis* and `code`",
            "## __init__ files",
        ]
    )

    assert [anchor for _, _, anchor in headings(markdown)] == [
        "title",
        "optional-cloudflare-access-with-a-service-token",
        "when-its-stopped-or-removed",
        "as-a-service-on-macos-launchd",
        "restart-stop-uninstall",
        "restart-stop-uninstall-1",
        "install-with-mcp-gateway-setup",
        "step",
        "step-1",
        "step-2",
        "emphasis-and-code",
        "init-files",
    ]


def test_headings_are_read_as_commonmark_reads_them() -> None:
    markdown = "\n".join(
        [
            "   ## Indented",
            "## Closed ##",
            "Underlined",
            "----------",
            "````md",
            "```sh",
            "## inside the outer block",
            "```",
            "````",
            "```inline``` code starts this paragraph",
            "",
            "## After the blocks",
            "",
            "- an item",
            "  that goes on",
            "---",
            "> a quote",
            "---",
            "    ## indented four: code",
            "",
            "| a | b |",
            "|---|---|",
        ]
    )

    assert [(level, label) for level, label, _ in headings(markdown)] == [
        (2, "Indented"),
        (2, "Closed"),
        (2, "Underlined"),
        (2, "After the blocks"),
    ]


def test_the_toc_shows_headings_as_written() -> None:
    markdown = "\n".join(
        [
            "# Title",
            "## One `code`",
            "### One a",
            "#### One a i",
            "## Use `` a`b `` *quickly* ##",
            "Two",
            "lines",
            "---",
        ]
    )

    assert toc(markdown) == "\n".join(
        [
            START,
            "**Contents**",
            "",
            "- [One `code`](#one-code)",
            "  - [One a](#one-a)",
            "- [Use `` a`b `` *quickly*](#use-ab-quickly)",
            "- [Two lines](#twolines)",
            END,
        ]
    )


@pytest.mark.parametrize(
    "heading",
    [
        "Use `` a`b `` and ``` ``c ``` *quickly* __now__ ~~old~~ \\*literal\\*",
        "Use `  x  ` here",
        "AT\\&amp;T",
        "a_b_ and *x*y",
    ],
)
def test_a_toc_label_reads_back_as_its_heading(heading: str) -> None:
    # Pasted into the README, the entry must render the heading's own text.
    ((_, label, _),) = headings(f"## {heading}\n")

    assert MARKDOWN.render(label) == MARKDOWN.render(heading)


def test_a_heading_that_would_break_its_toc_link_is_refused() -> None:
    with pytest.raises(ValueError, match=r"escape its \[ and \]"):
        toc("## Ranges [0, 1)\n")
    # Escaped, or balanced, it fits.
    assert "- [Ranges \\[0, 1)](#ranges-0-1)" in toc("## Ranges \\[0, 1)\n")
    assert "- [[x] done](#x-done)" in toc("## [x] done\n")
    # Not ASCII: the renderer percent-encodes the href, which is still the same link.
    assert "- [Café setup](#café-setup)" in toc("## Café setup\n")


@pytest.mark.parametrize(
    "heading",
    [
        "[Linked](https://example.com)",
        "See <https://example.com>",
        'Foo <a href="https://x">y</a>',
        'Foo <A HREF="https://x">y</A>',
        "Foo <a>y</a>",
        "Foo <a/>",
        "See [docs]",
    ],
)
def test_a_link_in_a_toc_heading_is_refused(heading: str) -> None:
    # "[docs]" is a link because the README defines it.
    with pytest.raises(ValueError, match="move the link out of the heading"):
        toc(f"## {heading}\n\n[docs]: https://example.com\n")


def test_a_link_in_a_heading_without_an_entry_is_fine() -> None:
    assert toc("# [proj](https://x)\n## One\n#### See <https://x>\n").count("](#") == 1


def test_an_anchor_keeps_accents() -> None:
    # A decomposed "é": e and a combining acute accent, which GitHub keeps.
    ((_, _, anchor),) = headings("## éte\n")

    assert anchor == "éte"


def test_the_public_pages_are_found() -> None:
    assert "README.md" in PAGES and "agent-bridge/README.md" in PAGES, (
        "git ls-files found no pages: run the tests in a git checkout"
    )
    # Local-only pages are ignored, so the checks never see them.
    assert not any(page.startswith(("docs/agents/", "docs/adr/")) for page in PAGES)


def toc_problem(page: str, markdown: str) -> str | None:
    """What is wrong with the page's table of contents, if anything."""
    if START not in markdown and len(markdown.splitlines()) <= TOC_LINES:
        return None
    if markdown.count(START) != 1 or markdown.count(END) != 1:
        return f"{page} needs one {START} … {END} block (pages over {TOC_LINES} lines have one)"
    current = markdown[markdown.index(START) : markdown.index(END) + len(END)]
    expected = toc(markdown)
    if current != expected:
        return f"{page}'s table of contents is out of date; replace it with:\n\n{expected}\n"
    return None


def test_only_a_long_page_needs_a_toc() -> None:
    short = "## One\n" * TOC_LINES
    long = short + "## Two\n"
    stale = f"{START}\n{END}\n## One\n"

    assert toc_problem("a.md", short) is None
    assert "needs one" in (toc_problem("a.md", long) or "")
    assert toc_problem("a.md", f"{toc(long)}\n{long}") is None
    # A short page may have one, but then it must be current.
    assert "out of date" in (toc_problem("a.md", stale) or "")


@pytest.mark.parametrize("page", PAGES)
def test_a_pages_toc_matches_its_headings(page: str) -> None:
    problem = toc_problem(page, (ROOT / page).read_text(encoding="utf-8"))

    assert problem is None, problem


def links(markdown: str) -> list[str]:
    """Every link and image target, in Markdown or in raw HTML, outside code."""
    found = []
    for token in MARKDOWN.parse(markdown):
        for child in [token, *(token.children or [])]:
            if child.type in ("link_open", "image"):
                found.append(
                    str(child.attrs["href" if child.type == "link_open" else "src"])
                )
            elif child.type in ("html_block", "html_inline"):
                for value in HTML_LINK.findall(child.content):
                    # srcset: "url 2x, url 3x".
                    found += [
                        part.split()[0] for part in value.split(",") if part.strip()
                    ]
    return found


def broken_links(page: str, markdown: str, read=None) -> list[str]:
    """The links in page (a path from the repository root) that name a missing file, or a
    heading its page lacks. read(path) gives a page's text, or None if there's no file."""

    def read_file(path: str) -> str | None:
        # Only a public file or folder: an ignored local one isn't on GitHub.
        if path == "." or any(public.startswith(f"{path}/") for public in PUBLIC):
            return ""
        file = ROOT / path
        if path not in PUBLIC or not file.is_file():
            return None
        # Only a page's text is used, for its headings; an image may not be UTF-8.
        return file.read_text(encoding="utf-8") if path.endswith(".md") else ""

    read = read or read_file
    broken = []
    for link in links(markdown):
        if match := REPO_URL.match(link):
            target = match["path"].rstrip("/")
        elif urlsplit(link).scheme or link.startswith("//"):
            continue
        else:
            target = urlsplit(link).path
            if target.startswith("/"):
                target = target.lstrip("/")
            elif target:
                target = str(PurePosixPath(page).parent / target)
            else:
                target = page
        # "a/../b" as GitHub resolves it; a link above the repository is broken.
        parts: list[str] = []
        for part in PurePosixPath(unquote(target)).parts:
            if part == "..":
                if not parts:
                    parts = ["<outside the repository>"]
                    break
                parts.pop()
            elif part != ".":
                parts.append(part)
        target = "/".join(parts) or "."
        text = read(target)
        if text is None:
            broken.append(f"{link}: no file {target}")
            continue
        anchor = unquote(urlsplit(link).fragment)
        # Only a page's headings are checked; a folder's "#readme" and a file's "#L10" aren't.
        checked = anchor and target.endswith(".md")
        if checked and anchor not in {slug for _, _, slug in headings(text)}:
            broken.append(f"{link}: {target} has no heading #{anchor}")
    return broken


def test_a_link_to_a_missing_file_or_heading_is_broken() -> None:
    pages = {
        "README.md": "## Install\n",
        "docs/a.md": "## Step one\n",
        "docs/assets/x.svg": "",
        "docs": "",
    }
    markdown = "\n".join(
        [
            "## Here",
            "[ok](b.md) [ok](../README.md#install) [ok](#here) [ok](a.md#step-one)",
            "[ok](assets/x.svg) ![ok](./assets/x.svg) [ok](/docs#readme)",
            "[ok](https://example.com/missing.md) [ok](mailto:x@example.com)",
            "[ok](https://github.com/placheckij/claude-remote-mcp/tree/main/docs/)",
            "[ok](https://github.com/placheckij/claude-remote-mcp/blob/main/README.md#install)",
            '<picture><source srcset="assets/x.svg 2x, assets/x.svg"><img src="assets/x.svg"></picture>',
            "`[not a link](gone.md)`",
            "",
            "[gone](c.md) [gone](a.md#step-two) [gone](#there) [gone](../../README.md)",
            "[gone](https://github.com/placheckij/claude-remote-mcp/blob/main/docs/c.md)",
            '<img src="assets/y.svg">',
            '<img src="https://raw.githubusercontent.com/placheckij/claude-remote-mcp/main/docs/assets/x.svg">',
            '<img src="https://raw.githubusercontent.com/placheckij/claude-remote-mcp/main/docs/assets/y.svg">',
        ]
    )
    pages["docs/b.md"] = markdown

    assert broken_links("docs/b.md", markdown, pages.get) == [
        "c.md: no file docs/c.md",
        "a.md#step-two: docs/a.md has no heading #step-two",
        "#there: docs/b.md has no heading #there",
        "../../README.md: no file <outside the repository>",
        "https://github.com/placheckij/claude-remote-mcp/blob/main/docs/c.md: no file docs/c.md",
        "assets/y.svg: no file docs/assets/y.svg",
        "https://raw.githubusercontent.com/placheckij/claude-remote-mcp/main/docs/assets/y.svg: no file docs/assets/y.svg",
    ]


def test_a_link_to_a_local_only_file_is_broken() -> None:
    # Ignored, so not on GitHub, even in a checkout that has them.
    markdown = "[x](docs/agents/fixing.md) [x](docs/agents/) [x](memory/MEMORY.md)"

    assert broken_links("README.md", markdown) == [
        "docs/agents/fixing.md: no file docs/agents/fixing.md",
        "docs/agents/: no file docs/agents",
        "memory/MEMORY.md: no file memory/MEMORY.md",
    ]


def test_a_link_to_an_image_is_not_read_as_text() -> None:
    image = next(path for path in sorted(PUBLIC) if path.endswith((".png", ".svg")))

    assert broken_links("README.md", f"![x]({image})") == []


@pytest.mark.parametrize("page", PAGES)
def test_a_pages_links_resolve(page: str) -> None:
    markdown = (ROOT / page).read_text(encoding="utf-8")

    assert broken_links(page, markdown) == []
