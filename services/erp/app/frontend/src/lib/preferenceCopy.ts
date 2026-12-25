/**
 * Every word the PUBLIC newsletter preference page says, in both languages
 * (Session MK-4).
 *
 * ⚠️ **This page is bilingual, and that is not a breach of the house rule that
 * user-facing strings are English.** It is not a screen of the ERP. It is a page
 * for readers, 91 of whom have never told us which language they read — and an
 * English-only page asking somebody to choose German demands the very language
 * they are in the act of turning off. Both languages stacked, the way the mail
 * itself does it.
 *
 * WHY THIS IS A MODULE AND NOT JSX
 * --------------------------------
 * So that "both languages, always" can be a TEST rather than a habit. This
 * project has no jsdom and no testing-library, so a rendered page cannot be
 * asserted against; a pair of fields in a plain object can. `preferenceCopy.
 * test.ts` walks every entry and fails on a missing half, an empty half, or a
 * German half that is merely the English one copied across.
 *
 * That guard is worth having because of HOW this page would break: nobody
 * removes a language deliberately. Somebody adds one option, in the language
 * they happen to be writing in, and the page is half-translated in a way that
 * reads as finished.
 */
import type { SubscriberLanguage } from "@/lib/types";

export interface Bilingual {
  en: string;
  de: string;
}

/** The language choice: exactly two, and one of them has to be picked.
 *
 * ⚠️ **'both' is NOT on offer** (the operator, 2026-08-19 review round). Whoever is
 * asked has to decide, so the page opens with nothing selected for the 91 rows
 * that carry 'both' today, and Save stays disabled until somebody chooses.
 * `PREFERENCE_LANGUAGES` in services/marketing.py enforces the same thing
 * server-side — a hidden control is not a rule.
 *
 * ⚠️ **'both' is not "two mails", and the distinction matters here.** It was the
 * reason given for this change and it is not what the code does: one mail
 * carries both bodies with a divider. What ends is anybody newly asserting
 * 'both'; the rows that already carry it keep receiving that one bilingual mail
 * until their owner answers.
 *
 * No "only" in the labels — with no third option there is nothing to contrast
 * against, and "English only" would imply a choice that no longer exists.
 *
 * There is likewise no "no preference": for a reader that is the same mail as
 * a real answer, and it would let the survey un-measure itself one reader at a
 * time. The way back lives in the ERP —
 * `PATCH /marketing/subscribers/{id}` with `{"language": null}`. */
export const LANGUAGE_CHOICES: ({ value: SubscriberLanguage } & Bilingual)[] = [
  { value: "en", en: "English", de: "Englisch" },
  { value: "de", en: "German", de: "Deutsch" },
];

/** ⚠️ **The German is the polite DU, not SIE** (the operator, 2026-08-19 review
 *  round): "Deine Einstellungen", "Was Du bekommst". Capitalised Du/Dein/Dich,
 *  the way he wrote it.
 *
 *  It is not a stylistic coin-flip. This list is friends, family and people the
 *  farm actually knows — 96 of the 98 addresses came from a personal Brevo
 *  list, not from a shop. Siezen would make the one page they ever see from us
 *  read like a utility bill. The English side needs no equivalent decision;
 *  "you" is both. */
export const COPY = {
  title: { en: "Your newsletter preferences", de: "Deine Newsletter-Einstellungen" },
  forAddress: { en: "Settings for", de: "Deine Einstellungen für" },
  languageLegend: { en: "Language", de: "Sprache" },
  /** No default is pre-selected for somebody who still carries 'both', so the
   *  page has to say what it wants before Save will do anything. */
  choosePrompt: {
    en: "Please choose one.",
    de: "Bitte triff eine Wahl.",
  },
  channelLegend: { en: "What you get", de: "Was Du bekommst" },
  save: { en: "Save", de: "Speichern" },
  saved: { en: "Saved. Thank you.", de: "Gespeichert. Vielen Dank." },
  unsubscribeLink: { en: "Unsubscribe completely", de: "Vollständig abmelden" },
  /** Unticking everything is a legitimate answer, not a mistake — but it means
   *  no mail at all, and somebody who wanted that would have looked for
   *  "unsubscribe". Saying so beats silently saving a state they did not
   *  realise they had chosen. */
  nothingTicked: {
    en: "With nothing ticked you will not receive any newsletter.",
    de: "Ohne Haken bekommst Du gar keinen Newsletter.",
  },
  invalidTitle: { en: "This link is not valid", de: "Dieser Link gilt nicht" },
  invalidBody: {
    en: "It may have been mistyped or shortened on the way. You can reply to any of our newsletters and we will set your preferences by hand.",
    de: "Er wurde vielleicht falsch übernommen oder unterwegs gekürzt. Antworte einfach auf einen unserer Newsletter, dann stellen wir es von Hand ein.",
  },
  errorTitle: { en: "Something went wrong", de: "Da ging etwas schief" },
  errorBody: {
    en: "Please try again in a moment.",
    de: "Bitte versuche es gleich noch einmal.",
  },
  testTitle: { en: "This is a test link", de: "Das ist ein Testlink" },
  testBody: {
    en: "The mail you opened was a test send, so there is no subscriber behind this link and nothing to save. In a real newsletter this page lists your language and the topics you can choose from.",
    de: "Die Mail, die Du geöffnet hast, war ein Testversand. Dahinter steht niemand, also gibt es nichts zu speichern. In einem echten Newsletter zeigt diese Seite Deine Sprache und die Themen zur Auswahl.",
  },
  goneTitle: { en: "You are not on the list", de: "Du stehst nicht auf der Liste" },
  goneBody: {
    en: "We do not send newsletters to this address, so there is nothing to choose here.",
    de: "Wir schicken keine Newsletter an diese Adresse, hier gibt es also nichts einzustellen.",
  },
  goneBack: {
    en: "Changed your mind? Reply to any earlier newsletter and we will put you back on.",
    de: "Anders überlegt? Antworte auf einen früheren Newsletter, dann nehmen wir Dich wieder auf.",
  },
} as const satisfies Record<string, Bilingual>;
