import { describe, expect, it } from "vitest";
import { COPY, LANGUAGE_CHOICES, type Bilingual } from "@/lib/preferenceCopy";

/** T-D7 — the public preference page is bilingual, all of it.
 *
 *  This is the gate the session prompt asks for, in the only shape this project
 *  can express: there is no jsdom and no testing-library here, so a rendered
 *  page cannot be asserted against. What CAN be asserted is that every string
 *  the page draws from carries both halves — which is why the copy lives in a
 *  module instead of inside the JSX.
 *
 *  ⚠️ It goes red on the realistic failure, not an imaginary one. Nobody
 *  deletes a language on purpose; somebody adds one option in whichever
 *  language they were writing in, and a half-translated page reads as finished.
 *  A German reader who has to parse English in order to switch the mail to
 *  German is being asked for exactly the thing they are turning off. */

const entries: [string, Bilingual][] = [
  ...Object.entries(COPY),
  ...LANGUAGE_CHOICES.map((c): [string, Bilingual] => [`language:${c.value}`, c]),
];

describe("public preference page copy", () => {
  it("has something to say in both languages, everywhere", () => {
    for (const [name, text] of entries) {
      expect(text.en?.trim(), `${name} has no English`).toBeTruthy();
      expect(text.de?.trim(), `${name} has no German`).toBeTruthy();
    }
  });

  it("does not pass the English off as German", () => {
    // The half-translation that is easiest to ship: copy the field, mean to
    // come back to it, never come back to it.
    for (const [name, text] of entries) {
      expect(text.de, `${name} is the same in both languages`).not.toBe(text.en);
    }
  });

  it("offers exactly the two languages the public route accepts", () => {
    // `PREFERENCE_LANGUAGES` in services/marketing.py — a STRICT SUBSET of
    // `LANGUAGES`. A third option here would be a 422 at save time and the
    // reader would have no idea why.
    expect(LANGUAGE_CHOICES.map((c) => c.value).sort()).toEqual(["de", "en"]);
  });

  it("does not offer 'both', nor a way back to 'never asked'", () => {
    // the operator, 2026-08-19 review round: being asked has to end in a decision.
    // 'both' stays legal in the COLUMN (it is what 91 of 98 rows carry, meaning
    // "never asked") but is not an answer anybody may newly assert.
    //
    // "no preference" is excluded for the neighbouring reason: for a reader it
    // is the same mail as a real answer, and it would let the survey partly
    // un-measure itself. Both transitions exist in the ERP, on PATCH.
    expect(LANGUAGE_CHOICES.map((c) => c.value)).not.toContain("both");
    const labels = LANGUAGE_CHOICES.flatMap((c) => [c.en.toLowerCase(), c.de.toLowerCase()]);
    for (const label of labels) {
      expect(label).not.toContain("no preference");
      expect(label).not.toContain("keine angabe");
      expect(label).not.toContain("both");
      expect(label).not.toContain("beide");
      // No "only" either: with nothing to contrast against it implies a choice
      // that no longer exists.
      expect(label).not.toContain("only");
      expect(label).not.toContain("nur ");
    }
  });

  it("addresses the reader as Du, not Sie", () => {
    // the operator, 2026-08-19. This list is friends, family and people the farm
    // knows; Siezen would make the one page they ever see read like a utility
    // bill. Catches a half-converted page, which is the realistic failure —
    // somebody adds a string in the register they happen to be writing in.
    const german = entries.map(([, t]) => t.de).join(" ");
    for (const formal of ["Sie ", "Ihre ", "Ihnen", "Ihrer "]) {
      expect(german, `still contains the formal "${formal.trim()}"`).not.toContain(
        formal,
      );
    }
  });
});
