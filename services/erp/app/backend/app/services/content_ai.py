"""Article drafts for the marketing composer (BLOG-2).

WHAT THIS REPLACES, AND WHAT IT DELIBERATELY DOES NOT
-----------------------------------------------------
The bot's `/blog draft` has done this for months in `_blog_build_prompt`
(`the bot-telegram-bot.py`). SO-2 Teil A recorded the debt this pays off: moving
the composer into the ERP meant *"Die Stimm-Spezifikation existiert ab jetzt
zweimal"*. Here the specification is a row (`ContentVoiceSpec`) rather than a
string literal, so the bot's copy can be retired instead of quietly drifting.

⚠️ **This module holds NO default voice text.** A company without a spec cannot
generate and is told so. A fallback constant would recreate the second copy in
one commit — and it would be the copy nobody ever edits, because nothing would
look broken.

ONE DRAFT, NOT THREE (the operator, Durchspielrunde 2026-08-28)
---------------------------------------------------------
The first cut offered three variants from three angles. Measured on production
that worked and cost 11 US cents a press — and the operator’s answer after using it was
that it is the wrong shape: *"drei drafts sind zu viel. immer nur einen ... da
ich ja eh den feinschliff mache, reicht das bei blogs."* He picked `practical`
out of the three on real material, so its wording survives as `ARTICLE_SHAPE`
and the other two are deleted rather than parked.

What went with them is worth naming, because it was not dead weight — it was
weight for a feature nobody wanted: the concurrent `gather`, the partial-result
handling, the per-variant failure reporting, the tab strip, and two test gates.
A single call cannot be partial, so all of it collapses into one round trip.

THE TWO AXES, KEPT APART ON PURPOSE
-----------------------------------
The voice specification says **how this company sounds** and lives in the
database, because it is editorial and changes without a deploy. `ARTICLE_SHAPE`
says what SHAPE the answer takes, and stays in code on the same line the output
rules sit on. Nothing stops the operator from steering the shape from the voice text
as well — the model reads both, and his line comes second.

WHAT THE MODEL ACTUALLY SEES, MEASURED RATHER THAN ASSUMED
----------------------------------------------------------
Measured on production, 2026-08-28, and it decided the shape of the prompt:

  * the nine `idea` rows carry a body of **37 characters on average** — the
    one-line caption the bot recorded;
  * their seventeen pictures carry an alt text of **~110 characters each**, and
    those are real descriptions ("branded white Toyota Hilux ... Garden Route
    mountains in background").

So the pictures hold roughly three times the concrete detail the captions do,
and the bot's own prompt throws that away — it prints "📷 Foto" and nothing
else. `PICTURES` in the user prompt is the correction, and it is the single
biggest difference between this prompt and the one it replaces.

The style corpus is the other half. The bot reads six posts off
`~/knowledge/raw/website/tenant-b.example/blog` on the box; this reads the same
articles out of `content_items`, where the WordPress importer already put them
(eight published rows, ~2,400 characters each). Same corpus, no host folder, no
new mount to forget — the failure mode a mount brings is exactly the one that
kept the receipt intake dead for eleven days in Session 15-B.
"""
import logging
import random
import re
from dataclasses import dataclass
from typing import Optional

from app.services import ai_client, content_sections
from app.services.ai_provider import AiProviderConfig

logger = logging.getLogger(__name__)

# Aliases, not subclasses — the same shape `mail_ai` uses, and for the reason
# recorded there: Session 22-A found an `except` on a subclass nobody raised,
# which let every real provider failure through.
ContentAiNotConfigured = ai_client.AiNotConfigured
ContentAiProviderError = ai_client.AiProviderError


class VoiceSpecMissing(RuntimeError):
    """This company has no voice specification yet. Off, not broken."""


#: How many published articles are offered as style anchors, and how much of
#: each. Both numbers are the bot's (`BLOG_STYLE_REF_LIMIT`, and the 2,500
#: character trim in `_blog_collect_style_refs`) and they are kept rather than
#: re-chosen: that pairing is what months of calibration were done against, and
#: a corpus of a different size is a different corpus.
STYLE_ANCHOR_LIMIT = 6
STYLE_ANCHOR_CHARS = 2_500

#: The material's own text is clipped too. Generous, because this is the thing
#: the article is actually about — it is a guard against a paste of a whole
#: book, not an editorial opinion.
MAX_MATERIAL_CHARS = 12_000

#: How long an article may get. Above `ai_client.MAX_OUTPUT_TOKENS` (2,000),
#: and the difference is measured rather than chosen: generating this article
#: against the richer style corpus produced **exactly 2,000** completion tokens
#: on production and stopped mid-word, which cost the draft its final gallery
#: marker. The corpus that carries the voice is long-form travel writing, and
#: the model matches its length.
#:
#: ⚠️ **This is a ceiling, not a target.** The voice specification asks for
#: 500–1000 words (~1,300–1,500 tokens), and the two drafts that finished came
#: back at 1,299 and 1,693. Hitting 3,000 means something is wrong with the
#: request, not that the article needed the room — and unlike 2,000 it is far
#: enough away that the difference is legible.
ARTICLE_MAX_OUTPUT_TOKENS = 3_000


@dataclass(frozen=True)
class StyleAnchor:
    """One published article, offered as evidence of how this company sounds."""

    title: str
    text: str


#: How an article is shaped. **One shape, not three** (the operator, Durchspielrunde
#: 2026-08-28): *"drei drafts sind zu viel. immer nur einen — practical hat mir
#: am besten gefallen ... da ich ja eh den feinschliff mache, reicht das bei
#: blogs."*
#:
#: This is the wording that used to be the `practical` angle, kept verbatim
#: because it is the one he picked out of three on real material. The other two
#: are gone rather than parked: an `ANGLES` tuple with one member is an
#: abstraction that costs a reader something and buys nothing.
#:
#: ⚠️ **It stays in CODE and not in the voice specification**, which is the same
#: line the output rules sit on: this says what SHAPE the answer takes, the
#: specification says how the company SOUNDS. Nothing stops the operator from steering
#: the shape from the voice text as well — the model reads both, and his line
#: comes second, which is where a reader looks hardest.
ARTICLE_SHAPE = (
    "Lead with what happened and what it changes. Stay concrete throughout, "
    "use subheadings to separate the parts, and prefer a specific detail over "
    "a general statement wherever both would fit."
)

#: What a newsletter is, as opposed to an article (BLOG-4). Its own constant
#: rather than a second entry in the voice specification, and the line between
#: them is the one `ARTICLE_SHAPE` already draws: **the specification is per
#: COMPANY, this is per GATTUNG.** A company sounds the same in a mail as on its
#: blog; it does not write the same length, and it is not talking to the same
#: people. Folding the genre into the spec would mean tenant B needs two specs and
#: the second one drifts.
#:
#: ⚠️ **No placeholders, and it says so in words rather than by example.**
#: `newsletter.KNOWN_PLACEHOLDERS` is deliberately two names long, and
#: `_validate_placeholders` answers 422 for anything else — a model that writes
#: a friendly `{{name}}` would produce a draft that cannot be saved as a
#: campaign. The instruction avoids writing a specimen because a model asked not
#: to do a thing, shown the thing, does it.
NEWSLETTER_SHAPE = (
    "Write a short newsletter to people who already know this company and asked "
    "to hear from it. Lead with the one thing that happened, keep it to three "
    "or four short paragraphs, and close with a single sentence about what "
    "comes next. Write no subject line, no greeting and no sign-off: the mail "
    "carries its own heading and footer. Never write a placeholder in double "
    "curly braces for a name or an address."
)

#: The closing line of an article, restored from the bot in BLOG-5 (the operator,
#: Durchspielrunde 2026-08-29: *"Was mir nun noch fehlt, ist der Abschluss-Teil
#: des Blogs, dieser war im Bot programmiert."*). Five kinds of ending, rotated
#: at random exactly as `_blog_pick_outro` does it: thanks, the newsletter, a
#: question, stay tuned, and share.
#:
#: **Three deliberate departures from the bot's pool**, each one measured
#: against something in this repository rather than re-styled by taste:
#:
#:  1. **No company name.** The bot's sentences say "on tenant B" twice per pool.
#:     A company name in a code constant is the hard-coded-tenant B pattern
#:     `_assert_company_can_campaign` exists to avoid, and here it would be
#:     silent rather than loud: an tenant A article would close by thanking
#:     the reader on behalf of the other company.
#:  2. **No em-dashes.** These sentences are published on a public site, and
#:     "keine Em-Dashes in User-Texten" is a standing rule. The bot's first
#:     sentence in each pool carried one.
#:  3. **English only.** BLOG-2 abolished the translation step and the generator
#:     writes English (`SESSION-OUTCOMES.md`). A German pool here would be five
#:     strings with no caller, which is worse than none: the next reader would
#:     assume something uses them.
#:
#: ⚠️ **Rotation stays `random.choice` with no anti-repeat state**, which is the
#: bot's choice and survives review for a reason that only holds in the ERP: the
#: line is written INTO the draft, so the operator sees it in the composer and edits
#: or deletes it before anything is published. A repeat is a keystroke, not an
#: accident on a live site.
CLOSING_LINES: tuple[str, ...] = (
    "Thanks for reading, and see you next time.",
    "If this resonated with you, subscribe to our newsletter so you never miss "
    "an update.",
    "Got thoughts or questions? We'd love to hear from you.",
    "Stay tuned: there's always more happening here.",
    "Enjoyed this? Share it with someone who'd love it too.",
)
#: ID-2: the fifth line names the place when the installation has one
#: (`instance_values.PLACE_NAME`). It used to name instance A's town for every
#: installation; without a place the neutral fifth line above stands in.
PLACE_CLOSING_LINE = "Enjoyed this? Share it with someone who'd love a piece of {place}."


#: BLOG-STREAMLINE: an article written in German closes in German. Same five
#: lines, Swiss spelling (no ß), the "du" the site's German pages use.
CLOSING_LINES_DE: tuple[str, ...] = (
    "Danke fürs Lesen, bis zum nächsten Mal.",
    "Wenn dich das angesprochen hat, abonniere unseren Newsletter, damit du "
    "nichts verpasst.",
    "Gedanken oder Fragen? Wir freuen uns, von dir zu hören.",
    "Bleib dran: hier passiert immer etwas.",
    "Hat es dir gefallen? Teile es mit jemandem, dem es auch gefallen würde.",
)
PLACE_CLOSING_LINE_DE = "Hat es dir gefallen? Teile es mit jemandem, der ein Stück {place} lieben würde."


def closing_lines(place: str = "", language: str = "en") -> tuple[str, ...]:
    """The pool for this installation: the four general lines, then the
    place line or its neutral stand-in."""
    pool, place_line = (
        (CLOSING_LINES_DE, PLACE_CLOSING_LINE_DE) if language == "de"
        else (CLOSING_LINES, PLACE_CLOSING_LINE)
    )
    place = place.strip()
    if not place:
        return pool
    return (*pool[:-1], place_line.format(place=place))


def closing_line(place: str = "", language: str = "en") -> str:
    """One closing line, as Markdown.

    Italic, because that is how the bot has rendered it since 2026-07-09 and the
    look is the part that was already corrected once: as a set-off info box it
    *"sah wie eine getrennte Section aus statt wie ein natürlicher Abschluss"*.
    `*one line*` goes through `markdown_html` as `<p><em>…</em></p>` — the same
    tags the bot's Divi module produced, reached without a Divi module.
    """
    return f"*{random.choice(closing_lines(place, language))}*"


@dataclass(frozen=True)
class DraftForm:
    """What KIND of text this is. One per genre, and there are two.

    ⚠️ **Not a per-company setting and not a subclass.** Everything here is
    about the shape of the answer, which is the same for both companies; what
    differs between them is the voice specification, and that is a database row.
    Keeping the two apart is the split `build_system_prompt` already documents.
    """

    #: Matches `ContentItem.kind`, which is what the route branches on.
    key: str
    shape: str
    #: What the prompt CALLS the thing it is asking for. A parameter rather than
    #: a neutral word like "text" for one reason, and it is about not breaking
    #: what already works: `ARTICLE_FORM` carries "article", so every sentence
    #: the article prompt has been calibrated against stays byte-identical. A
    #: tidier neutral wording would have quietly reworded a prompt that months
    #: of output were judged on.
    noun: str
    max_output_tokens: int
    #: Whether a fixed closing line is appended after the model's text. True for
    #: an article, False for a newsletter, and the reason is not symmetry: two of
    #: the five lines invite the reader to subscribe to the newsletter, which
    #: inside a newsletter is absurd. `NEWSLETTER_SHAPE` asks the model for a
    #: closing sentence written from the material instead.
    closing_line: bool


ARTICLE_FORM = DraftForm(
    key="blog",
    shape=ARTICLE_SHAPE,
    noun="article",
    max_output_tokens=ARTICLE_MAX_OUTPUT_TOKENS,
    closing_line=True,
)

#: ⚠️ **This ceiling is CHOSEN, not measured**, and that is the honest label —
#: `ARTICLE_MAX_OUTPUT_TOKENS` earned its number from a draft that stopped
#: mid-word at 2,000, and there is no such measurement for a newsletter yet.
#: Three or four short paragraphs is roughly 350 tokens, so 1,200 is far enough
#: away that hitting it means the request went wrong rather than that the text
#: needed the room. If a real newsletter ever truncates here, that is a
#: measurement and this number should be replaced by it.
NEWSLETTER_MAX_OUTPUT_TOKENS = 1_200

NEWSLETTER_FORM = DraftForm(
    key="newsletter",
    shape=NEWSLETTER_SHAPE,
    noun="newsletter",
    max_output_tokens=NEWSLETTER_MAX_OUTPUT_TOKENS,
    closing_line=False,
)

#: Every genre this module can write, keyed by `ContentItem.kind`. The route
#: looks a form up here rather than branching, so "which kinds can be drafted"
#: has one answer and adding a third genre is one entry.
#: INTERVIEW-1 (Baustein C): the two forms an interview article takes. Their
#: shapes live in `interview_article` beside the rules that only make sense for
#: an interview (the quote list, the Q&A labels). ⚠️ **They are NOT reachable
#: through `POST /items/{id}/suggest`**, which looks forms up by `item.kind`:
#: an interview item has kind `interview`, and its text is written from the
#: transcript by `POST /items/{id}/interview/generate`, never from `body`.
#: Registering them here keeps "which genres exist" one answer.
INTERVIEW_PORTRAIT_SHAPE = (
    "Write a portrait of the person interviewed, in flowing text with a level-2 "
    "heading (##) for each part. Let their own words carry it: use their best "
    "quotes, in quotation marks, where they say something a summary could not. "
    "Lead with what makes this person worth reading about, stay concrete, and end "
    "with them rather than with a moral."
)

INTERVIEW_QA_SHAPE = (
    "Write a Q&A. Open with one or two short paragraphs that introduce the person. "
    "Then the questions and answers, in the order that reads best: each question "
    "is a paragraph that starts with the interviewer's name in bold and a colon, "
    "each answer a paragraph that starts with the interviewee's name in bold and a "
    "colon. Questions may be shortened and rephrased. Answers may be shortened "
    "only by leaving words out and marking the gap with an ellipsis (…)."
)

#: A 1,500-word article is ~2,000 tokens, and twenty quotes in two wordings each
#: are ~1,600 more. Chosen, not measured — the BLOG-3 lesson says a cut-off
#: answer loses its tail silently, and here the tail is the quote list.
INTERVIEW_MAX_OUTPUT_TOKENS = 6_000

INTERVIEW_PORTRAIT_FORM = DraftForm(
    key="interview_portrait",
    shape=INTERVIEW_PORTRAIT_SHAPE,
    noun="article",
    max_output_tokens=INTERVIEW_MAX_OUTPUT_TOKENS,
    closing_line=False,
)
INTERVIEW_QA_FORM = DraftForm(
    key="interview_qa",
    shape=INTERVIEW_QA_SHAPE,
    noun="article",
    max_output_tokens=INTERVIEW_MAX_OUTPUT_TOKENS,
    closing_line=False,
)

FORMS: dict[str, DraftForm] = {
    ARTICLE_FORM.key: ARTICLE_FORM,
    NEWSLETTER_FORM.key: NEWSLETTER_FORM,
    INTERVIEW_PORTRAIT_FORM.key: INTERVIEW_PORTRAIT_FORM,
    INTERVIEW_QA_FORM.key: INTERVIEW_QA_FORM,
}

#: The interview forms by the name stored on `content_interviews.form`.
INTERVIEW_FORMS: dict[str, DraftForm] = {
    "portrait": INTERVIEW_PORTRAIT_FORM,
    "qa": INTERVIEW_QA_FORM,
}


def _clip(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit] + "\n[... truncated ...]"


#: The rule that keeps the pictures with their story (BLOG-3). Added to the
#: output rules ONLY when the material actually carries markers — an article
#: nobody pulled material into has none, and a rule about markers there would
#: invite a model to invent one.
#:
#: ⚠️ **This is a request, not a control**, exactly like "return only the
#: article" one line above it (`docs/ai-routing.md` §4b). A model can drop a
#: marker and nothing in this module can stop it. That is why `generate_draft`
#: MEASURES which markers came back and the composer shows the gap before the
#: push — the honest design is not to pretend the rule holds, it is to notice
#: when it did not.
GALLERY_RULE = (
    "- The material contains gallery markers that look like [gallery:12]. Each "
    "one marks where the pictures of that piece of material belong. Copy every "
    "marker into your article EXACTLY as written, on a line of its own, in the "
    "same order, and place each one directly after the part of the article you "
    "wrote from the material it followed. Do not invent markers, do not drop "
    "any, do not renumber them, and never write about a marker — it is "
    "machinery, not text."
)


def build_system_prompt(
    voice_spec: str, *, noun: str = "article", gallery_markers: bool = False
) -> str:
    """The company's voice, plus the rules the code owns rather than the author.

    The split matters. Everything about register, subject matter and preferred
    phrasing is the spec's business and is editable without a deploy. The four
    rules below are about the SHAPE of the answer — they exist so the caller
    gets an article back and not a conversation — and moving them into an
    editable field would mean one bad edit can break parsing for everybody.

    ⚠️ **"Return only the article" is a request, not a control**
    (`docs/ai-routing.md` §4b). Nothing here can enforce it, and this module
    deliberately does not pretend to by stripping suspected preambles: guessing
    which first line is chatter and which is the author's opening sentence would
    silently delete real text. A stray "Here is your draft:" is visible in the
    variant and one keystroke from gone.

    `noun` defaults to "article" so this renders EXACTLY the string it rendered
    before BLOG-4 — the rules were calibrated against real output and a
    reworded default would have changed the article quietly while looking like
    a refactor.
    """
    rules = [
        f"- Return ONLY the {noun} itself. No preamble like \"Here is your "
        "draft\", no closing question, no notes about what you did.",
        "- Use Markdown: a level-2 heading (##) for each section, blank lines "
        f"between paragraphs. Do not put the {noun}'s own title in the body.",
        "- Invent nothing. Every fact, name, number and date must come from "
        "the material below. Where something is missing, write around it or "
        "leave a visible placeholder like [DATE].",
        "- The style anchors show HOW this company writes, never WHAT is true. "
        "Do not carry facts, names or events across from them.",
    ]
    if gallery_markers:
        rules.append(GALLERY_RULE)
    return f"{voice_spec.strip()}\n\n# Output rules\n" + "\n".join(rules)


def build_user_prompt(
    title: Optional[str],
    material: str,
    picture_descriptions: list[str],
    anchors: list[StyleAnchor],
    shape: str,
    noun: str,
    current: Optional[str] = None,
    language: str = "en",
) -> str:
    """Assemble the request.

    Order is deliberate: anchors first (the least specific thing, and the part
    the budget may drop), then the material, then the pictures, then the task.
    The task goes last because it is the instruction that has to survive a long
    prompt, and the end of the context is where a model looks hardest.
    """
    parts: list[str] = []

    if anchors:
        parts.append("# How this company writes")
        parts.append(
            "Published articles, for tone and rhythm only. Nothing in them is a "
            "fact about the material below."
        )
        for anchor in anchors:
            parts.append("")
            parts.append(f"## Style anchor: {anchor.title}")
            parts.append(_clip(anchor.text, STYLE_ANCHOR_CHARS))
        parts.append("")

    parts.append("# The material")
    parts.append(
        "Notes, captions and observations collected in the field, oldest first."
    )
    parts.append("")
    if title and title.strip():
        parts.append(f"Working title: {title.strip()}")
        parts.append("")
    parts.append(_clip(material, MAX_MATERIAL_CHARS) or "(no text was collected)")

    if picture_descriptions:
        # ⚠️ The richest input there is, and the reason it is a section of its
        # own rather than a line appended to the material: measured on
        # production these descriptions carry ~110 characters each against a
        # 37-character caption, so folding them into the notes would bury the
        # concrete detail inside the vaguer text.
        parts.append("")
        parts.append("# Pictures that go with it")
        parts.append(
            "Described in the order they will appear. They are part of the "
            "story and may be written about, but do not describe a picture as "
            "a picture."
        )
        for index, description in enumerate(picture_descriptions, 1):
            parts.append(f"{index}. {description}")

    if current is not None:
        # BLOG-STREAMLINE "Rewrite": the author's own working version. It goes
        # LAST before the task, because it is the thing to preserve, and the
        # end of the context is where a model looks hardest.
        parts.append("")
        parts.append(f"# The current version of the {noun}")
        parts.append(
            "Written and edited by the author. Their wording, cuts and additions "
            "are decisions: keep them wherever they work."
        )
        parts.append("")
        parts.append(_clip(current, MAX_MATERIAL_CHARS))

    parts.append("")
    parts.append("# Task")
    parts.append(shape)
    parts.append("")
    if current is not None:
        parts.append(
            f"Revise the current version into a finished {noun}. Keep the author's "
            "edits and structure where they work, fold in anything from the material "
            "that is missing, tighten what is clumsy, and keep every marker line "
            "exactly where it stands. Return the whole revised text."
        )
    else:
        parts.append(f"Write the {noun} now.")
    if language == "de":
        parts.append(LANGUAGE_RULE_DE)
    return "\n".join(parts)


#: BLOG-STREAMLINE: an article whose original is German is WRITTEN in German,
#: not written in English and translated. Swiss spelling is asked for here and
#: enforced in code (`swiss_spelling`), because a prompt rule is not a control.
LANGUAGE_RULE_DE = (
    "Write it in German (Swiss Standard German: never the letter ß, always ss), "
    "addressing the reader with 'du' where the text addresses the reader at all."
)
#: Every block marker survives a rewrite, not only the gallery ones: the
#: author may have placed single pictures, grids and videos by hand.
BLOCK_MARKER_RULE = (
    "- The current version contains marker lines such as [gallery:12], [image:5], "
    "[images:5,6,7] or [youtube:dQw4w9WgXcQ]. They are machinery, not text: keep "
    "every one exactly as written, on a line of its own, in the same place "
    "relative to the text around it. Do not invent, drop or change any."
)


@dataclass(frozen=True)
class Draft:
    text: str
    #: Style anchors the budget could not fit. Named rather than silently
    #: absent, the same rule `mail_ai` follows: "the draft ignored the corpus"
    #: has to be answerable.
    dropped_anchors: tuple[str, ...] = ()
    #: Gallery markers that were in the material and are NOT in the draft
    #: (BLOG-3). Same rule as `dropped_anchors` and for a sharper reason: a
    #: dropped marker means a set of pictures has nowhere to go, and the person
    #: pressing "Use this one" is the last one who can still notice.
    missing_galleries: tuple[int, ...] = ()


async def generate_draft(
    voice_spec: Optional[str],
    title: Optional[str],
    material: str,
    picture_descriptions: list[str],
    anchors: list[StyleAnchor],
    config: AiProviderConfig,
    form: DraftForm = ARTICLE_FORM,
    user_id: Optional[int] = None,
    place: str = "",
    current: Optional[str] = None,
    language: str = "en",
) -> Draft:
    """One article or one newsletter, one provider call.

    BLOG-STREAMLINE: `current` turns "Write" into "Rewrite" (the author's
    working version is revised, not replaced from scratch), and `language`
    says which language the original is written in.

    ⚠️ **Errors are raised, not collected.** The first cut ran three angles
    concurrently with `return_exceptions=True`, because losing two paid-for
    answers to one exception would have been the wrong trade. With a single call
    there is no such thing as a partial result: it worked or it did not, and the
    route turns the exception into a 502 with the provider's own sentence.

    `form` is what BLOG-4 added and it is the ONLY thing that differs between
    the two genres here: same voice specification, same style anchors, same
    material, same budget arithmetic. That is the claim worth checking rather
    than assuming — a company's mail and its blog are written by the same voice,
    so a second corpus or a second specification would be a second thing to
    maintain that says what the first one already says.
    """
    if not config.configured:
        raise ContentAiNotConfigured(
            "Article drafting is not configured. Add an endpoint, a model and "
            "(for a cloud provider) a key in Settings -> AI."
        )
    if not voice_spec or not voice_spec.strip():
        raise VoiceSpecMissing(
            "This company has no voice specification yet. Write one before "
            "drafting, so the article sounds like the company rather than like "
            "a model."
        )

    wanted = content_sections.markers_in(material + "\n" + (current or ""))
    system_prompt = build_system_prompt(
        voice_spec, noun=form.noun, gallery_markers=bool(wanted)
    )
    if current is not None:
        system_prompt += "\n" + BLOCK_MARKER_RULE
    # The un-droppable half is priced first, so what is left for the corpus is
    # genuinely left over rather than guessed. Same order of operations as
    # `mail_ai.generate_draft`.
    fixed = system_prompt + build_user_prompt(
        title, material, picture_descriptions, [], form.shape, form.noun, current, language
    )
    budget = ai_client.context_budget(config, ai_client.estimate_tokens(fixed))
    fitted = ai_client.fit_context_items(
        [anchor.text for anchor in anchors],
        [anchor.title for anchor in anchors],
        budget,
    )
    kept = [anchors[i] for i in fitted.kept_indexes]

    messages = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": build_user_prompt(
                title, material, picture_descriptions, kept, form.shape, form.noun,
                current, language,
            ),
        },
    ]
    result = await ai_client.call_chat(
        messages,
        config,
        user_id=user_id,
        dropped_context_labels=fitted.dropped_labels,
        max_output_tokens=form.max_output_tokens,
    )
    # ⚠️ Measured against the draft, not assumed from the rule. `dict.fromkeys`
    # keeps the material's own order and folds a marker the material repeated,
    # so the report reads as "these galleries have nowhere to go" rather than as
    # a count.
    returned = set(content_sections.markers_in(result.content))
    missing = tuple(i for i in dict.fromkeys(wanted) if i not in returned)
    if missing:
        logger.info(
            "%s draft dropped %d of %d gallery markers: %s",
            form.noun, len(missing), len(set(wanted)), missing,
        )

    # ── the closing line (BLOG-5) ───────────────────────────────────────────
    # ⚠️ **Appended AFTER the marker measurement, and that order is load-bearing
    # in both directions.** Measuring first keeps `missing_galleries` a fact
    # about what the MODEL returned — a closing line carries no marker, so it
    # could only ever dilute the count. And appending last puts the line at the
    # very end of the body, which is what makes it an ordinary tail section:
    # `content_sections.Section` names that case in so many words ("an outro, or
    # the whole body of an article nobody pulled material into"), so the
    # WordPress push renders it as a final section with no gallery and nothing
    # in `split_sections` had to learn a new shape.
    #
    # Two consequences worth knowing before they surprise somebody:
    #   * The composer's gallery repair appends a recovered marker at the END,
    #     so it lands AFTER the closing line and the pictures follow the
    #     goodbye. That is visibly wrong, which is the documented intent of
    #     that repair — it never guesses a position.
    #   * `_excerpt_from` reads the FIRST prose paragraph, so the excerpt is
    #     untouched by this.
    text = result.content.strip()
    if language == "de":
        text = swiss_spelling(text)
    # A rewrite keeps the closing line the current version already ends with;
    # appending another would stack goodbyes at every press.
    if form.closing_line and current is None:
        text = f"{text}\n\n{closing_line(place, language)}"

    logger.info("%s draft via %s (%s chars)", form.noun, config.model, len(text))
    return Draft(
        text=text,
        dropped_anchors=fitted.dropped_labels,
        missing_galleries=missing,
    )


#: The German reading copy is a translation and nothing else. Stated as its own
#: constant because the temptation with a language model is to let it improve
#: the text on the way past, and an "improved" German version cannot be checked
#: against the English one any more -- which is the entire purpose of the mail.
TRANSLATE_SYSTEM = (
    "You translate a finished blog article from English into German. "
    "Translate, never rewrite: keep the structure, the paragraph breaks, the "
    "headings and every Markdown or HTML mark exactly as they are, and change "
    "only the words inside them. Do not add, remove or reorder sentences. Do "
    "not improve the text. Keep the author's register: warm and direct, never "
    "corporate. Write Swiss Standard German: never use the letter ß, "
    "always ss. Leave proper nouns, place names and company names untouched{examples}. "
    "Answer with the translated text alone, with no preamble and no code fence."
)


def translate_system(proper_nouns: list[str] | None = None) -> str:
    """TRANSLATE_SYSTEM with this installation's own names as the examples.

    ID-2: the examples were instance A's two companies and town, written into
    the constant. Now the caller passes the companies' display names and the
    place (`instance_values.PLACE_NAME`); without any, the rule stands alone.
    """
    return TRANSLATE_SYSTEM.format(examples=_noun_examples(proper_nouns))


def _noun_examples(proper_nouns: list[str] | None) -> str:
    names = [n.strip() for n in (proper_nouns or []) if n and n.strip()]
    return f" ({', '.join(dict.fromkeys(names))})" if names else ""


#: BLOG-STREAMLINE: the same rules in the other direction, for an article
#: whose original is German. British spelling, because the site's English
#: pages are written for a South African and European readership.
TRANSLATE_SYSTEM_TO_EN = (
    "You translate a finished blog article from German into English. "
    "Translate, never rewrite: keep the structure, the paragraph breaks, the "
    "headings and every Markdown or HTML mark exactly as they are, and change "
    "only the words inside them. Do not add, remove or reorder sentences. Do "
    "not improve the text. Keep the author's register: warm and direct, never "
    "corporate. Use British English spelling. "
    "Leave proper nouns, place names and company names untouched{examples}. "
    "Answer with the translated text alone, with no preamble and no code fence."
)


def swiss_spelling(text: str) -> str:
    """German as the operator writes it: never ß, always ss (Durchspiel
    INTERVIEW-1, 2026-10-19: *"immer das schweizer doppel S benutzen"*).

    ⚠️ **Applied in code, not left to the prompt** (`ai-routing.md` §4b): the
    prompt asks for it too, and a model that slips once would put "Füße" into
    a text that is then published. This replacement cannot slip.
    """
    return (text or "").replace("ß", "ss").replace("ẞ", "SS")

#: Long enough for a whole article back, and the reason it is stated rather
#: than left to the default: this answer is roughly as long as its input by
#: construction, so a cap tuned for a short reply would truncate mid-article
#: and the German copy would silently end in the middle of a sentence.
TRANSLATE_MAX_OUTPUT_TOKENS = 8_000


async def translate_to_german(
    title: Optional[str],
    html: str,
    config: AiProviderConfig,
    user_id: Optional[int] = None,
    proper_nouns: list[str] | None = None,
) -> tuple[str, str]:
    """(German title, German HTML) for one finished article.

    ⚠️ **Never published, and that shapes what it may cost.** The result goes
    into one mail to the person who pushed the article, so that they can read
    what they published in their own language. It is not stored, not offered
    to WordPress, and not shown to a reader -- so a translation that is merely
    good is enough here, while a draft has to be right.

    The title travels in the same call rather than a second one: two calls for
    two sentences is two round trips and two usage rows, and the title is part
    of the register the body is being kept in.
    """
    marker = "<<<TITLE>>>"
    payload = f"{marker}\n{title or ''}\n{marker}\n{html}"
    result = await ai_client.call_chat(
        [
            {"role": "system", "content": translate_system(proper_nouns)},
            {
                "role": "user",
                "content": (
                    "The first line between the markers is the title, the rest is the "
                    "article body as HTML. Answer in the same shape: the marker, the "
                    "translated title, the marker, then the translated body.\n\n"
                    f"{payload}"
                ),
            },
        ],
        config,
        user_id=user_id,
        max_output_tokens=TRANSLATE_MAX_OUTPUT_TOKENS,
    )
    title_de, body_de = split_translation(result.content, fallback_title=title or "")
    return swiss_spelling(title_de), swiss_spelling(body_de)


def split_translation(answer: str, *, fallback_title: str) -> tuple[str, str]:
    """Pull (title, body) back out of the model's answer.

    ⚠️ **Falls back to the whole answer as the body rather than raising.** A
    model that ignored the markers still produced a usable German article, and
    losing it because the envelope was wrong would be the wrong trade for a
    convenience mail. The English title is kept in that case, which is visibly
    odd in the mail and therefore says what happened.
    """
    marker = "<<<TITLE>>>"
    parts = [p for p in answer.split(marker)]
    if len(parts) >= 3:
        return parts[1].strip(), parts[2].strip()
    return fallback_title, answer.strip()


# ── The company site: German version and excerpts (tenant B-WEB-1) ──────────────

#: Added to the translation prompt for the site version: the composer's block
#: markers have to survive, or the German page loses its pictures. The prompt
#: only asks; `content_website` COMPARES the markers of both versions and
#: refuses to publish a difference (ai-routing.md §4b: a prompt rule is not a
#: control).
SITE_MARKER_RULE = (
    "Some lines consist only of a marker in square brackets, such as "
    "[gallery:12], [image:5] or [youtube:dQw4w9WgXcQ]. They are not text: keep "
    "every one of them exactly as it is, on its own line, in the same place."
)


async def translate_for_site(
    title: Optional[str],
    markdown: str,
    config: AiProviderConfig,
    user_id: Optional[int] = None,
    proper_nouns: list[str] | None = None,
    source: str = "en",
) -> tuple[str, str]:
    """(translated title, translated Markdown WITH markers) for the company site.

    Unlike `translate_to_german` this one IS published, and that is why it is
    not sent anywhere: it lands in the article's other-language fields, where a
    person reads and corrects it before "Open pull request" (scope sync
    2026-11-09).

    `source` (BLOG-STREAMLINE, 2026-11-19): the language the ORIGINAL is in.
    English first was a WordPress-era rule; the site on GitHub takes either,
    so a German original is translated into English.
    """
    marker = "<<<TITLE>>>"
    payload = f"{marker}\n{title or ''}\n{marker}\n{markdown}"
    system = (
        translate_system(proper_nouns) if source == "en"
        else TRANSLATE_SYSTEM_TO_EN.format(examples=_noun_examples(proper_nouns))
    )
    result = await ai_client.call_chat(
        [
            {"role": "system", "content": f"{system} {SITE_MARKER_RULE}"},
            {
                "role": "user",
                "content": (
                    "The first line between the markers is the title, the rest is the "
                    "article body as Markdown. Answer in the same shape: the marker, the "
                    "translated title, the marker, then the translated body.\n\n"
                    f"{payload}"
                ),
            },
        ],
        config,
        user_id=user_id,
        max_output_tokens=TRANSLATE_MAX_OUTPUT_TOKENS,
    )
    out_title, out_body = split_translation(result.content, fallback_title=title or "")
    if source == "en":
        return swiss_spelling(out_title), swiss_spelling(out_body)
    return out_title, out_body


EXCERPT_SYSTEM = (
    "You write the teaser of a blog article: what its list page and link previews "
    "show. One or two sentences, at most 220 characters, in the article's own warm "
    "and direct voice. Say what the reader will find; never start with 'In this "
    "article'. Plain text: no quotes around it, no hashtags, no emojis, no labels "
    "like 'draft'. Answer with exactly two lines and nothing else:\n"
    "EN: <the English teaser>\n"
    "DE: <the German teaser, Swiss Standard German, ss instead of ß>"
)
EXCERPT_MAX_CHARS = 300
_EXCERPT_LINE = re.compile(r"^\s*(EN|DE)\s*:\s*(.+?)\s*$", re.I | re.M)


def split_excerpts(answer: str) -> tuple[str, str]:
    """(en, de) from the two labelled lines; ValueError when either is missing."""
    found = {m.group(1).upper(): m.group(2).strip().strip('"„“') for m in _EXCERPT_LINE.finditer(answer or "")}
    if not found.get("EN") or not found.get("DE"):
        raise ValueError("The model did not answer with an EN and a DE line.")
    return found["EN"][:EXCERPT_MAX_CHARS], swiss_spelling(found["DE"])[:EXCERPT_MAX_CHARS]


async def write_excerpts(
    title: Optional[str],
    prose: str,
    config: AiProviderConfig,
    user_id: Optional[int] = None,
) -> tuple[str, str]:
    """A suggested teaser in both languages. A suggestion: the panel shows it in
    an editable field, nothing is published without a person pressing the
    button (and the site's own check refuses a bot marker)."""
    result = await ai_client.call_chat(
        [
            {"role": "system", "content": EXCERPT_SYSTEM},
            {"role": "user", "content": f"Title: {title or ''}\n\n{prose}"},
        ],
        config,
        user_id=user_id,
        max_output_tokens=400,
    )
    return split_excerpts(result.content)
