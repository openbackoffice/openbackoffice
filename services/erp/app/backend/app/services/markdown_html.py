"""Markdown → a small, known set of HTML tags. Escape first, then re-introduce.

WHY THIS IS ITS OWN MODULE (BLOG-4)
------------------------------------
It lived in `content_wordpress` until BLOG-4, and there it was correct: the
generator writes Markdown, Divi wants HTML, one converter between them. Then the
newsletter needed the same conversion, and importing `content_wordpress` to
build an e-mail would have been a lie about what the code is — the WordPress
module carries a site credential, Divi constants and an HTTP client, none of
which a mail has any business touching.

⚠️ **The security argument is the reason this is shared rather than duplicated,
and it is worth stating in full**, because the newsletter half of BLOG-4 depends
on it entirely. `templates/newsletter_email.html.jinja:88-102` inserts the
campaign body with `| safe`, and says why that is defensible: the body comes out
of a rich-text composer driven by a user holding `marketing: manage`. It then
names its own limit:

    "A body from a foreign source would need sanitising that does not exist
    here today."

**A generated body IS that foreign source.** Nobody typed it, and a model can
emit `<script>` as readily as `<p>` — asking it not to is a request, not a
control (`docs/ai-routing.md` §4b). So the generated text never becomes campaign
HTML by any route except this one, where `_inline` escapes EVERYTHING first and
only four constructs are put back deliberately. That ordering is the whole
safety argument: a converter that escaped afterwards would escape its own tags.

WHAT IT HANDLES, AND WHY NOT MORE
----------------------------------
`content_ai.build_system_prompt` asks for exactly two things — level-2 headings
and blank-line-separated paragraphs — so those are what this handles, plus
bullet lists and inline emphasis because a model produces them whether or not it
was asked. Anything else survives as escaped text in a paragraph, which is
legible and wrong-looking rather than invisible.
"""
import html
import re

_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_RE = re.compile(r"\*\*([^*]+)\*\*")
_ITALIC_RE = re.compile(r"(?<![*\w])\*([^*\n]+)\*(?!\*)")
_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
#: BLOG-STREAMLINE: a bare address is a link too. the operator’s reels link went out
#: as plain text because only `[text](url)` was ever recognised. ONE pass over
#: both shapes, so the address inside a Markdown link is never linked twice.
#: Runs on escaped text, hence `<` and `"` cannot occur inside the match.
_LINK_OR_URL_RE = re.compile(
    r"\[([^\]]+)\]\((https?://[^)\s]+)\)|(?<![\w/=\"'])(https?://[^\s<]+)"
)
#: Sentence punctuation that follows an address rather than belonging to it.
_URL_TAIL = ".,;:!?"


def _anchor(href: str, label: str) -> str:
    return (
        f'<a href="{html.escape(html.unescape(href), quote=True)}" target="_blank" '
        f'rel="noopener noreferrer">{label}</a>'
    )


def _link(m: "re.Match[str]") -> str:
    if m.group(1) is not None:
        return _anchor(m.group(2), m.group(1))
    url = m.group(3)
    tail = ""
    # "(see https://x.y/z)." keeps its own closing bracket and full stop.
    while url and (url[-1] in _URL_TAIL or (url[-1] == ")" and url.count("(") < url.count(")"))):
        tail = url[-1] + tail
        url = url[:-1]
    return _anchor(url, url) + tail

#: Where a `#` heading lands for a Divi article. **`<h4>`, not `<h2>`**: the post
#: title is the page's heading on tenant B, so an `<h2>` inside the body renders at
#: title size and the article reads as a stack of titles. The bot made the same
#: choice for the same reason (`_wp_generate_section_intros_bilingual` asks for
#: `<h4>`).
HEADING_BASE_ARTICLE = 4

#: Where a `#` heading lands in a newsletter, and it is a DIFFERENT number for a
#: measured reason rather than a preference: `newsletter_email.html.jinja:45-48`
#: styles `h1` and `h2` and nothing else, with the comment *"The bodies may use
#: h2/ul/ol/blockquote"*. An `<h4>` there is an unstyled tag — it would render at
#: the browser's default, which in a mail client is smaller than the body text
#: around it, so a section heading would look like a mistake.
HEADING_BASE_NEWSLETTER = 2


def _inline(text: str) -> str:
    """Escape first, then re-introduce the few tags we mean.

    Order is the whole safety argument: everything is HTML-escaped, so nothing
    the model wrote can become a tag, and only the four constructs below are put
    back deliberately. A converter that escaped afterwards would escape its own
    output.
    """
    out = html.escape(text, quote=False)
    out = _LINK_OR_URL_RE.sub(_link, out)
    out = _BOLD_RE.sub(r"<strong>\1</strong>", out)
    out = _ITALIC_RE.sub(r"<em>\1</em>", out)
    out = _INLINE_CODE_RE.sub(r"<code>\1</code>", out)
    return out


def markdown_to_html(text: str, *, heading_base: int = HEADING_BASE_ARTICLE) -> str:
    """The subset the generator is asked to produce, and nothing more.

    `heading_base` is where a single `#` lands; deeper levels step down from
    there and stop at `h6`. It is a parameter rather than a constant because the
    two destinations disagree for reasons that belong to them and not here — see
    the two constants above, each of which names the file that decides it.
    """
    blocks: list[str] = []
    paragraph: list[str] = []
    bullets: list[str] = []

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(f"<p>{_inline(' '.join(paragraph))}</p>")
            paragraph.clear()

    def flush_bullets() -> None:
        if bullets:
            items = "".join(f"<li>{_inline(b)}</li>" for b in bullets)
            blocks.append(f"<ul>{items}</ul>")
            bullets.clear()

    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            flush_paragraph()
            flush_bullets()
            continue
        heading = re.match(r"^(#{1,6})\s+(.*)$", line)
        if heading:
            flush_paragraph()
            flush_bullets()
            # h1/h2 both land on the base — one `#` and two `#` are the same
            # size, which is what keeps a model's inconsistent heading level
            # from changing how the page looks. Deeper levels step down so a
            # nested structure keeps its shape.
            level = min(6, max(heading_base, len(heading.group(1)) + heading_base - 2))
            blocks.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            continue
        bullet = re.match(r"^[-*+]\s+(.*)$", line)
        if bullet:
            flush_paragraph()
            bullets.append(bullet.group(1))
            continue
        flush_bullets()
        paragraph.append(line)

    flush_paragraph()
    flush_bullets()
    return "".join(blocks)
