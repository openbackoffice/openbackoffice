"""Suggested starting texts for the rentals module (Session 21, D129/D130).

the operator asked for "schlaue templates (recherchiere airbnb - best practices)". The
research and what it changed here:

- **Length.** Host guidance converges on short: a welcome note of 30–80 words,
  every message under ~150. Guests read on a phone, walking. The long, complete
  message is the one that gets skipped, so the booklet link carries the detail
  and the mail carries the one thing that needs doing now.
- **One job per message.** Each touchpoint answers a single question — "is this
  booked?", "how do I get in?", "is everything alright?", "would you write a
  review?". Bundling two makes both skimmable past.
- **Thanks and review ask are separate mails.** This is the most consistent
  piece of advice across the sources and the reason `review_7d` exists at all: a
  message that thanks and asks in one breath reads as transactional.
- **Set the expectation of the NEXT message.** The booking-day mail says the
  check-in details follow the day before. That single sentence is what stops the
  "where are the details?" question three days out.
- **Never put door codes in a template.** They belong in the day-before mail's
  booklet or in a personal message, not in a text that gets copied between
  properties.

Voice: tenant B's "African warmth + Swiss precision" from CLAUDE.md §8 — warm
opening, exact facts, no exclamation marks stacked up, no invented amenities.
The texts deliberately name nothing the ERP cannot fill from a placeholder, so
they are true for any property on day one.

These are STARTING POINTS. Every one of them is editable per property, and the
whole point of the shadowing model (D30) is that a property with a different
character overrides the sentence rather than the system.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class SuggestedGuestTemplate:
    touchpoint: str
    subject: str
    body_html: str
    #: GS-1: German version for guests whose CRM person is set to 'de'.
    subject_de: str = ""
    body_html_de: str = ""


@dataclass(frozen=True)
class SuggestedChecklistItem:
    title: str
    #: None = undated (it appears with the stay but has no deadline).
    anchor: str | None = None
    offset_days: int = 0
    kind: str = "generic"


@dataclass(frozen=True)
class SuggestedChecklist:
    name: str
    kind: str
    items: list[SuggestedChecklistItem]
    recurrence_months: int | None = None


# ── Guest emails ─────────────────────────────────────────────────
#
# Body HTML is intentionally plain: <p>, <strong>, <a>. The rich-text editor
# produces the same shapes, and anything heavier survives neither Outlook nor
# the sanitizer on the way back in.

# GS-1 (2026-10-07) changed three things here, each on the operator’s word:
#   * the confirmation and the one-week mail carry the online indemnity with
#     his sentence ("Before you arrive, please confirm our indemnity online
#     (2 minutes) … it replaces the paper form at check-in"), the dash turned
#     into a full stop by the house rule on dashes in guest texts,
#   * {{booklet_url}} now IS the guest folder on the website when the unit has
#     a guest slug,
#   * review round (the operator, 2026-10-08): links are LINKED TEXT ("confirm our
#     indemnity online"), never the bare URL in full length; "before booking"
#     is not linked at all (it is an image for the listings); and the
#     confirmation no longer promises arrival details the day before, because
#     the guest folder already explains arrival,
#   * every template has a German version, used for guests whose CRM person is
#     set to German. (The first drafts were in the formal "Sie"; see GS-BTC.)

# GS-BTC (2026-10-09), the operator’s Durchspiel round:
#   * the texts below ARE his — he edited all seven on the bot on 2026-10-08
#     (German switched to the informal "Du": "fühlt sich natürlicher an";
#     English lightly, e.g. the one-week mail without the indemnity sentence)
#     and asked for them as the new defaults. Taken over byte for byte from
#     the box, editor attributes included; only the "Sie" left in seven
#     places (mostly subjects) was turned into "Du", by his choice of "Du".
#   * NO Bitcoin in the ordinary mails: "non-Bitcoin-Kunden möchte ich das
#     nicht aufs Auge drücken". Bitcoin has its own manual template,
#     `bitcoin_payment`, for a guest who asked to pay that way (typically a
#     direct enquiry: dates blocked by hand, then this mail with the link).
#     It uses {{bitcoin_pay_url}} and {{bitcoin_amount}}; {{bitcoin_offer}}
#     stays available as a ready paragraph for a template of one's own.

# GS-2 (2026-10-09): the link no longer runs to the arrival day but for
# `bitcoin_link_valid_days` (14 on the bot), so `bitcoin_payment` names the
# date with {{bitcoin_valid_until}} instead of "until your arrival day".

# GS-IND-OFF (the operator, 2026-10-10): the indemnity is signed on paper at
# check-in again, not online before arrival. The confirmation lost exactly one
# paragraph, the one below, and gained nothing in its place ("one job per
# message": a sentence about a form the guest signs on site gives them nothing
# to do now). The paragraph is kept here, byte for byte as it stood in the
# defaults and in the bot's templates, so switching back is a paste and not a
# rewrite: turn `indemnity_online` on in Settings -> Instance, then put
# INDEMNITY_PARAGRAPH[lang] back into the on_booking template after the
# "Thank you for booking" paragraph. Migration c3e8a1f5d7b2 removed it from
# the database, and only where it matched these strings exactly.
# {{indemnity_url}} stays a known placeholder: a template that still carries it
# renders and sends as before.

# GS-IND-BACK (the operator, 2026-12-20): online again, and in THREE templates, not
# one. The paragraph below is pasted in unchanged — that is what keeping it
# bought. Where it sits, and why there:
#
#   on_booking       reaches every guest, the confirmation being the one mail
#                    that goes out whatever the series says, so it is the only
#                    place a stay booked four days before arrival is asked at
#                    all (`before_7d`'s window closes at check_in - 4).
#   before_7d        the nudge a week out, far enough from the arrival-day mail
#                    not to crowd it.
#   before_7d_beds   the SAME nudge: on a unit with a splittable bed this mail
#                    takes the place of `before_7d` (`beds_mail_applies`), so a
#                    paragraph only in `before_7d` would skip those guests
#                    entirely — and this is the one guest mail that goes out
#                    without anybody switching a series on.
#
# In all three it sits immediately before the guest-folder paragraph: the asks
# together, the reading matter after them. No NEW mail was added, which was the
# condition ("ohne dass die Leute zu viele Mails bekommen"); `indemnity_reminder`
# stays what it was, the manual last resort behind the bell at 3 days.
# Migration e4c9b2a7f315 puts the paragraph back into the database, byte-exact
# like c3e8a1f5d7b2 took it out, and only on an installation that HAS a guest
# site (`guest_site_base_url`) — without one {{indemnity_url}} renders empty
# and the paragraph would be a dead link.
INDEMNITY_PARAGRAPH: dict[str, str] = {
    "en": (
        "<p>Before you arrive, please <a href=\"{{indemnity_url}}\">confirm our indemnity online</a> (2 minutes). It replaces the paper form at check-in.</p>"
    ),
    "de": (
        "<p>Bitte bestätige vor Deiner Anreise <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{indemnity_url}}\">unsere Haftungserklärung online</a> (2 Minuten). Sie ersetzt das Papierformular beim Check-in.</p>"
    ),
}

#: How the rich-text editor writes a link, so a paragraph saved through the
#: editor is recognised as the same paragraph (the c3e8a1f5d7b2 guard).
_EDITOR_LINK_ATTRS = 'target="_blank" rel="noopener noreferrer nofollow" '


def indemnity_spellings(lang: str) -> list[str]:
    """INDEMNITY_PARAGRAPH[lang] with and without the editor's link attributes."""
    plain = INDEMNITY_PARAGRAPH[lang].replace(_EDITOR_LINK_ATTRS, "")
    attributed = plain.replace('<a href="', f'<a {_EDITOR_LINK_ATTRS}href="')
    return list(dict.fromkeys([INDEMNITY_PARAGRAPH[lang], plain, attributed]))


def without_indemnity_paragraph(text: Optional[str]) -> Optional[str]:
    """`text` without the known indemnity paragraph, or None when there is
    nothing to take out.

    GS-IND-BACK: `indemnity_online` stays the ONE truth. Three default texts
    now ask for the online form, so switching the indemnity back to paper has
    to be able to take the ask out again — including out of the suggested text
    the beds mail falls back to, which no installation has as a row to edit.
    Byte-exact in both languages and both spellings: a sentence somebody wrote
    themselves is none of this function's business and stays.
    """
    if not text:
        return None
    out = text
    for lang in ("en", "de"):
        for spelling in indemnity_spellings(lang):
            out = out.replace(spelling, "")
    return out if out != text else None

GUEST_TEMPLATES: tuple[SuggestedGuestTemplate, ...] = (
    SuggestedGuestTemplate(
        touchpoint="on_booking",
        subject="Your stay at {{property_name}} is confirmed",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>Thank you for booking {{property_name}}. We have you down for <strong>{{check_in}}</strong> to <strong>{{check_out}}</strong>, {{nights}} night(s), and we are looking forward to having you.</p>"
            + INDEMNITY_PARAGRAPH["en"] +
            "<p>Everything about your stay and the area, from arrival and the wifi to our favourite spots nearby, is in our <a href=\"{{booklet_url}}\">guest folder</a>.</p>"
            "<p>If anything comes up, just reply to this email or <a href=\"{{whatsapp_url}}\">send us a WhatsApp</a> on {{contact_phone}}.</p>"
            "<p>See you soon,</p>"
        ),
        subject_de="Dein Aufenthalt im {{property_name}} ist bestätigt",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>vielen Dank für Deine Buchung im {{property_name}}. Wir haben Dich vom <strong>{{check_in}}</strong> bis <strong>{{check_out}}</strong> eingetragen, {{nights}} Nacht/Nächte, und wir freuen uns auf Dich.</p>"
            + INDEMNITY_PARAGRAPH["de"] +
            "<p>Alles zu Deinem Aufenthalt und zur Umgebung, von der Anreise und dem WLAN bis zu unseren Lieblingsorten, findest Du in unserer <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{booklet_url}}\">Gästemappe</a>.</p>"
            "<p>Wenn etwas ist, antworte einfach auf diese E-Mail oder <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{whatsapp_url}}\">schreib uns auf WhatsApp</a> unter {{contact_phone}}.</p>"
            "<p>Bis bald,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="before_7d",
        subject="One week to go, {{guest_first_name}}",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>Your stay at {{property_name}} starts in a week, on <strong>{{check_in}}</strong>.</p>"
            "<p>Two things that help us get everything ready: roughly what time do you expect to arrive, and is there anything we should know before you get here? Just reply and we will sort it out.</p>"
            + INDEMNITY_PARAGRAPH["en"] +
            "<p>To plan ahead, have a look at our <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{booklet_url}}\">guest folder</a>.</p>"
            "<p>Safe travels,</p>"
        ),
        subject_de="Noch eine Woche, {{guest_first_name}}",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>in einer Woche, am <strong>{{check_in}}</strong>, beginnt Dein Aufenthalt im {{property_name}}.</p>"
            "<p>Zwei Dinge helfen uns bei der Vorbereitung: Wann ungefähr kommst Du an, und gibt es etwas, das wir vorher wissen sollten? Was auch immer, antworte einfach, und wir kümmern uns darum.</p>"
            + INDEMNITY_PARAGRAPH["de"] +
            "<p>Zum Vorausplanen wirf gern einen Blick in unsere <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{booklet_url}}\">Gästemappe</a>.</p>"
            "<p>Gute Reise,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="before_1d",
        subject="Arriving tomorrow: how to find us",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>We are ready for you tomorrow, {{check_in}}. Check-in is from 15:00.</p>"
            "<p><strong>Address:</strong> {{property_address}}<br><strong>Directions:</strong> <a href=\"{{google_maps_url}}\">Open in Google Maps</a></p>"
            "<p>The last stretch is easier to follow than it looks on the map, so call or WhatsApp us on {{contact_phone}} if anything is unclear when you get close. Everything else, wifi, keys, how things work in the unit, is in the <a href=\"{{booklet_url}}\">guest folder</a>.</p>"
            "<p>Travel safely, and see you tomorrow,</p>"
        ),
        subject_de="Anreise morgen: So findest Du uns",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>morgen, {{check_in}}, ist alles für Dich bereit. Check-in ist ab 15:00 Uhr.</p>"
            "<p><strong>Adresse:</strong> {{property_address}}<br><strong>Anfahrt:</strong> <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{google_maps_url}}\">In Google Maps öffnen</a></p>"
            "<p>Das letzte Stück ist einfacher, als es auf der Karte aussieht. Ruf uns an oder schreib auf WhatsApp unter {{contact_phone}}, falls kurz vor dem Ziel etwas unklar ist. Alles Weitere, WLAN, Schlüssel und wie alles funktioniert, steht in der <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{booklet_url}}\">Gästemappe</a>.</p>"
            "<p>Gute Fahrt, wir sehen uns morgen,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="during_stay",
        subject="Everything good, {{guest_first_name}}?",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>Just checking in halfway through your stay. Is everything working as it should, and is there anything you need?</p>"
            "<p>If something is not right, we would much rather hear it now while we can still fix it than read about it afterwards.</p>"
            "<p>Enjoy the rest of your time here,</p>"
        ),
        subject_de="Ist alles in Ordnung, {{guest_first_name}}?",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>Dein Aufenthalt ist zur Hälfte um, und wir möchten kurz nachfragen: Funktioniert alles, und brauchst Du etwas?</p>"
            "<p>Wenn etwas nicht stimmt, hören wir es lieber jetzt, solange wir es noch beheben können, als hinterher davon zu lesen.</p>"
            "<p>Geniess die restliche Zeit,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="after_3d",
        subject="Thank you for staying at {{property_name}}",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>Thank you for staying with us, and we hope the journey home was an easy one.</p>"
            "<p>It was a pleasure having you at {{property_name}}. If you are ever back in the area, you are always welcome, and do let us know directly, we look after returning guests.</p>"
            "<p>All the best,</p>"
        ),
        subject_de="Vielen Dank für Deinen Aufenthalt im {{property_name}}",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>vielen Dank, dass Du bei uns warst. Wir hoffen, Du bist gut nach Hause gekommen.</p>"
            "<p>Es war schön, Dich im {{property_name}} zu haben. Wenn Du wieder in der Gegend bist, bist Du jederzeit willkommen. Melde Dich direkt bei uns, wir kümmern uns gern um wiederkehrende Gäste.</p>"
            "<p>Alles Gute,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="review_7d",
        subject="Would you share a few words about your stay?",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>We hope you have settled back in after your time at {{property_name}}.</p>"
            "<p>If you enjoyed the stay, a short review would mean a great deal to us. It is how most of our guests find us, and even two or three sentences help more than you would think.</p>"
            "<p>And if anything fell short, please tell us directly, we would like the chance to put it right.</p>"
            "<p>Thank you either way,</p>"
        ),
        subject_de="Möchtest Du ein paar Worte zu Deinem Aufenthalt schreiben?",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>wir hoffen, Du hast Dich nach Deiner Zeit im {{property_name}} wieder gut eingelebt.</p>"
            "<p>Wenn Dir der Aufenthalt gefallen hat, würde uns eine kurze Bewertung sehr viel bedeuten. So finden uns die meisten unserer Gäste, und schon zwei oder drei Sätze helfen mehr, als man denkt.</p>"
            "<p>Und falls etwas nicht gepasst hat, sag es uns bitte direkt, wir möchten die Gelegenheit haben, es besser zu machen.</p>"
            "<p>Vielen Dank so oder so,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="indemnity_reminder",
        subject="Before you arrive: our indemnity (2 minutes)",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>Your stay at {{property_name}} starts on <strong>{{check_in}}</strong>, and we have not yet received your indemnity confirmation.</p>"
            "<p>Please <a href=\"{{indemnity_url}}\">confirm it online</a>, it takes about 2 minutes. It replaces the paper form at check-in, so your arrival is quicker.</p>"
            "<p>If you have already done it, thank you, and please ignore this message.</p>"
            "<p>See you soon,</p>"
        ),
        subject_de="Vor Deiner Anreise: unsere Haftungserklärung (2 Minuten)",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>Dein Aufenthalt im {{property_name}} beginnt am <strong>{{check_in}}</strong>, und Deine Bestätigung der Haftungserklärung liegt uns noch nicht vor.</p>"
            "<p>Bitte <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{indemnity_url}}\">bestätige sie online</a>, das dauert etwa 2 Minuten. Sie ersetzt das Papierformular beim Check-in, so geht Deine Ankunft schneller.</p>"
            "<p>Falls Du es schon erledigt hast, vielen Dank, dann betrachte diese Nachricht bitte als gegenstandslos.</p>"
            "<p>Bis bald,</p>"
        ),
    ),
    SuggestedGuestTemplate(
        touchpoint="bitcoin_payment",
        subject="Your stay at {{property_name}}: reserved for you",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>Thank you for getting in touch and for your interest in a stay at {{property_name}}. We have reserved <strong>{{check_in}}</strong> to <strong>{{check_out}}</strong>, {{nights}} night(s), for you until your payment arrives.</p>"
            "<p>Please <a href=\"{{bitcoin_pay_url}}\">pay {{bitcoin_amount}} with Bitcoin here</a>. The page shows the amount and a QR code for your wallet, and confirms as soon as the payment is in. The link works until {{bitcoin_valid_until}}.</p>"
            "<p>If you have any questions, just reply to this email or <a href=\"{{whatsapp_url}}\">send us a WhatsApp</a> on {{contact_phone}}. We look forward to welcoming you.</p>"
            "<p>See you soon,</p>"
        ),
        subject_de="Dein Aufenthalt im {{property_name}}: für Dich reserviert",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>vielen Dank für Deine Nachricht und Dein Interesse an einem Aufenthalt im {{property_name}}. Wir haben <strong>{{check_in}}</strong> bis <strong>{{check_out}}</strong>, {{nights}} Nacht/Nächte, für Dich reserviert, bis Deine Zahlung eingeht.</p>"
            "<p>Bitte <a href=\"{{bitcoin_pay_url}}\">zahle hier {{bitcoin_amount}} mit Bitcoin</a>. Die Seite zeigt den Betrag und einen QR-Code für Deine Wallet und bestätigt, sobald die Zahlung da ist. Der Link gilt bis {{bitcoin_valid_until}}.</p>"
            "<p>Bei Fragen antworte einfach auf diese E-Mail oder <a href=\"{{whatsapp_url}}\">schreib uns auf WhatsApp</a> unter {{contact_phone}}. Wir freuen uns darauf, Dich bei uns zu begrüssen.</p>"
            "<p>Bis bald,</p>"
        ),
    ),
    # RENT-FIN-3. Both texts as the operator approved them in the scope sync of
    # 2026-12-03, BEFORE they were built in ("text des mails vorher absegnen
    # lassen"). No migration seeds them (ID-3): until somebody saves one in the
    # editor, `guest_automation.resolve_template` falls back to these.
    #
    # The studio mail goes 7 days before arrival or straight away for a later
    # booking, so it never says "in a week".
    SuggestedGuestTemplate(
        touchpoint="before_7d_beds",
        subject="See you soon, {{guest_first_name}}",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>your stay at {{property_name}} starts on <strong>{{check_in}}</strong>, and we are getting the studio ready for you.</p>"
            "<p>One question about the bed: the studio has a double bed, which we can also set up as two single beds. Which would you prefer? Just reply to this email, the earlier the better, at the latest the day before you arrive.</p>"
            "<p>And roughly what time do you expect to arrive? If there is anything else we should know, let us know too.</p>"
            + INDEMNITY_PARAGRAPH["en"] +
            "<p>To plan ahead, have a look at our <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{booklet_url}}\">guest folder</a>.</p>"
            "<p>Safe travels,</p>"
        ),
        subject_de="Bis bald, {{guest_first_name}}",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>am <strong>{{check_in}}</strong> beginnt Dein Aufenthalt im {{property_name}}, und wir bereiten das Studio für Dich vor.</p>"
            "<p>Eine Frage zum Bett: Das Studio hat ein Doppelbett, das wir auch als zwei Einzelbetten aufstellen können. Was ist Dir lieber? Antworte einfach auf diese Mail, je früher desto besser, spätestens am Tag vor Deiner Anreise.</p>"
            "<p>Und wann ungefähr kommst Du an? Wenn es sonst etwas gibt, das wir wissen sollten, sag es uns gern.</p>"
            + INDEMNITY_PARAGRAPH["de"] +
            "<p>Zum Vorausplanen wirf gern einen Blick in unsere <a target=\"_blank\" rel=\"noopener noreferrer nofollow\" href=\"{{booklet_url}}\">Gästemappe</a>.</p>"
            "<p>Gute Reise,</p>"
        ),
    ),
    # The reminder names the channel manager because the guest knows the first
    # link by its sender (the operator: "kam ja von nightsbridge"). {{card_link}} is
    # the fresh link the person pastes on the booking; {{bitcoin_offer}} is
    # empty unless they tick "include Bitcoin" (default off).
    SuggestedGuestTemplate(
        touchpoint="balance_reminder",
        subject="Your stay at {{property_name}}: a fresh payment link",
        body_html=(
            "<p>Hi {{guest_first_name}},</p>"
            "<p>we are looking forward to welcoming you at {{property_name}} on <strong>{{check_in}}</strong>.</p>"
            "<p>On {{link_sent_on}} you received a card payment link from NightsBridge, our booking system. That link is only valid for three days and has expired in the meantime. Perhaps the email got lost among others. No problem, here is a fresh one:</p>"
            "<p><a href=\"{{card_link}}\"><strong>Pay {{balance_due}} by card</strong></a> (valid for three days)</p>"
            "<p>Prefer a bank transfer?<br>{{bank_details}}<br>Reference: <strong>{{payment_reference}}</strong></p>"
            "{{bitcoin_offer}}"
            "<p>If you have already paid, please ignore this email or reply briefly and we will check.</p>"
            "<p>Kind regards,</p>"
        ),
        subject_de="Dein Aufenthalt im {{property_name}}: ein neuer Zahlungslink",
        body_html_de=(
            "<p>Hallo {{guest_first_name}},</p>"
            "<p>wir freuen uns, Dich am <strong>{{check_in}}</strong> im {{property_name}} zu begrüssen.</p>"
            "<p>Am {{link_sent_on}} hast Du von NightsBridge, unserem Buchungssystem, einen Link für die Kartenzahlung erhalten. Dieser Link gilt nur drei Tage und ist inzwischen abgelaufen. Vielleicht ist die Mail bei Dir untergegangen. Kein Problem, hier ist ein neuer:</p>"
            "<p><a href=\"{{card_link}}\"><strong>{{balance_due}} mit Karte bezahlen</strong></a> (drei Tage gültig)</p>"
            "<p>Lieber per Überweisung?<br>{{bank_details}}<br>Referenz: <strong>{{payment_reference}}</strong></p>"
            "{{bitcoin_offer}}"
            "<p>Falls Du schon bezahlt hast, ignoriere diese Mail einfach oder gib uns kurz Bescheid.</p>"
            "<p>Liebe Grüsse,</p>"
        ),
    ),
)


# ── Checklists ───────────────────────────────────────────────────
#
# The turnover list runs in the order the work actually happens, which is also
# the order the sources describe: prepare before arrival, capture the meter at
# both ends, then clean room by room after departure. The two meter items keep
# their `kind` so the reading input renders on the item itself.

BOOKING_CHECKLIST = SuggestedChecklist(
    name="Guest stay — default",
    kind="booking",
    items=[
        SuggestedChecklistItem("Confirm arrival time with the guest", "check_in", -3),
        SuggestedChecklistItem("Prepare the house: linen, towels, welcome tray", "check_in", -2),
        SuggestedChecklistItem("Check consumables: coffee, tea, soap, toilet paper", "check_in", -2),
        SuggestedChecklistItem("Safety walk-through: smoke alarm, fire extinguisher, exit route", "check_in", -2),
        SuggestedChecklistItem("Test wifi and hot water", "check_in", -1),
        SuggestedChecklistItem("Send arrival details and directions", "check_in", -1),
        SuggestedChecklistItem(
            "Read the electricity meter (start)", "check_in", 0, "meter_reading_start"
        ),
        SuggestedChecklistItem("Welcome the guest and hand over keys", "check_in", 0),
        SuggestedChecklistItem(
            "Read the electricity meter (end)", "check_out", 0, "meter_reading_end"
        ),
        SuggestedChecklistItem("Collect keys and check the house for belongings left behind", "check_out", 0),
        SuggestedChecklistItem("Inspect for damage and note anything to repair", "check_out", 0),
        SuggestedChecklistItem("Strip beds, wash linen and towels", "check_out", 0),
        SuggestedChecklistItem("Clean kitchen: fridge, surfaces, appliances, bin", "check_out", 1),
        SuggestedChecklistItem("Clean bathrooms and restock", "check_out", 1),
        SuggestedChecklistItem("Clean bedrooms and living areas, make up beds", "check_out", 1),
        SuggestedChecklistItem("Restock consumables for the next guest", "check_out", 1),
        SuggestedChecklistItem("Final walk-through with fresh eyes", "check_out", 1),
    ],
)

STANDALONE_CHECKLISTS: tuple[SuggestedChecklist, ...] = (
    SuggestedChecklist(
        name="Quarterly maintenance",
        kind="standalone",
        recurrence_months=3,
        items=[
            SuggestedChecklistItem("Test smoke alarms and replace batteries"),
            SuggestedChecklistItem("Check the fire extinguisher pressure and service date"),
            SuggestedChecklistItem("Clean or replace air filters and extractor filters"),
            SuggestedChecklistItem("Check geyser, taps and drains for leaks"),
            SuggestedChecklistItem("Check the pool pump, filter and water level"),
            SuggestedChecklistItem("Check gas bottles and swap the spare in"),
            SuggestedChecklistItem("Test every light, plug point and remote"),
            SuggestedChecklistItem("Check locks, keys, gate motor and outdoor lighting"),
            SuggestedChecklistItem("Walk the garden and clear gutters"),
            SuggestedChecklistItem("Check the first aid kit and top it up"),
        ],
    ),
    SuggestedChecklist(
        name="Inventory and amenities",
        kind="standalone",
        recurrence_months=6,
        items=[
            SuggestedChecklistItem("Linen: sheets, duvet covers, pillowcases, spares"),
            SuggestedChecklistItem("Towels: bath, hand, beach, spares"),
            SuggestedChecklistItem("Crockery, glassware and cutlery, count and check for chips"),
            SuggestedChecklistItem("Pots, pans and kitchen utensils"),
            SuggestedChecklistItem("Small appliances: kettle, toaster, coffee machine"),
            SuggestedChecklistItem("Cleaning supplies and spare light bulbs"),
            SuggestedChecklistItem("Outdoor furniture and braai equipment"),
            SuggestedChecklistItem("Guest booklet and house information up to date"),
            SuggestedChecklistItem("Replace anything worn, stained or chipped"),
        ],
    ),
)


def guest_template_by_touchpoint(touchpoint: str) -> SuggestedGuestTemplate | None:
    return next((t for t in GUEST_TEMPLATES if t.touchpoint == touchpoint), None)


# ── Inventory (GS-1, 2026-10-07) ─────────────────────────────────
#
# Transcribed from "Holiday Let Inventory Guide (Mountain View).docx"
# (OneDrive → Project OpenBackoffice/Rentals), the one inventory that exists so
# far. The document lists several things per paragraph ("Dinnerware: 6 Plates,
# Bowls, 6 Mugs …"); here every object is its own line with its count, because
# a check-out is counting and a paragraph cannot be ticked half-way. Counts are
# exactly the document's; where it gives none, there is none. Only two changes:
# "Braii" is spelled "braai", and the German glosses in brackets are dropped
# (the sheet is English like the rest of the UI).
#
# A STARTING POINT offered to an empty unit list, nothing more: the other two
# units are "noch nicht fertig", and every line is editable per unit.

@dataclass(frozen=True)
class SuggestedInventoryItem:
    section: str
    name: str
    quantity: str | None = None


INVENTORY_SOURCE_LABEL = "Mountain View inventory guide"


def _inv(section: str, *rows: str | tuple[str, str]) -> list[SuggestedInventoryItem]:
    return [
        SuggestedInventoryItem(section, r) if isinstance(r, str)
        else SuggestedInventoryItem(section, r[0], r[1])
        for r in rows
    ]


INVENTORY_ITEMS: tuple[SuggestedInventoryItem, ...] = tuple(
    _inv(
        "Kitchen",
        "Gas cooker / oven", "Fridge / freezer", "Kettle", "Toaster", "Coffee machine",
        "Saucepan", "Frying pan", "Oven trays",
        ("Plates", "6"), "Bowls", ("Mugs", "6"), ("Glasses", "4"), "Wine glasses",
        ("Coasters", "4"),
        "Knives", "Forks", "Spoons", "Can opener", "Corkscrew", ("Cutting boards", "3"),
        "Peeler", "Small cutting knife", "Cheese grater", "Knife block with scissors",
        "Sieve", ("Silicone oven glove", "1"), ("Silicone pot holders", "2"),
        "Braai tongs", "Braai brush", ("Storage jars", "3"),
    )
    + _inv(
        "Bathroom",
        ("Bath towel", "1 per guest"), ("Hand towel", "1 per guest"),
        ("Beach towel", "1 per guest"),
        "Bath mat", "Shower caddy", "Toilet paper", "Toilet brush", "Soap dispenser",
        "Small bin", "Toothbrush cup", "Mirror",
    )
    + _inv(
        "Bedroom",
        ("Pillows", "2 per person"), "Duvets", "Blanket", "Wardrobe / dresser",
        ("Coat hangers", "6"), ("Bedside tables", "2"), ("Lamps", "2"),
        "Black-out blinds", "Mirror", "Hairdryer", "Carpet",
    )
    + _inv(
        "Living area",
        "Sofa (extra bed)", "Coffee table", "Big carpet", "Dining table",
        ("Bar chairs", "4"), "TV with streaming and remote control", "Wi-Fi working",
    )
    + _inv(
        "Outside area / patio",
        "Gas braai", "Table and benches", ("Lounge seats", "2"), "Ashtray",
    )
    + _inv(
        "Cleaning & utility",
        "Broom and dustpan", "Dishwashing liquid", "Sponge", "Trash bags",
        "Kitchen roll", "Dish towel", "Kitchen cloth", "Salt and pepper mills",
        "Coffee, tea and sugar starter pack in storage jars", "Baking paper",
        "Coffee filters",
    )
    + _inv("Safety", "First aid kit", "Fire extinguisher")
)
