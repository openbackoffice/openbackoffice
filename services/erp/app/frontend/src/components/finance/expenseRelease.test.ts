import { describe, expect, it } from "vitest";
import { expenseRelease, spelledOutDate, FAR_FROM_TODAY_DAYS } from "./expenseRelease";

/* The release step before an expense is written (EXP-1b, the operator’s "ja,
 * freigeben"). The decision this file pins down is WHEN it appears: a
 * confirmation that always appears becomes the second tap of a two-tap reflex,
 * which is exactly the trap that let a slip of 1 December be recorded as 12
 * January on 2026-12-11. */
const DEC_11 = new Date(2026, 11, 11);

const base = {
  company: "Umber Works",
  date: "2026-12-11",
  amount: "249.90",
  currency: "ZAR",
  categoryLabel: "Cleaning supplies",
  dateWarning: null,
  today: DEC_11,
};

describe("expenseRelease", () => {
  it("stays out of the way for an ordinary expense recorded the same day", () => {
    expect(expenseRelease(base)).toBeNull();
  });

  it("stays out of the way for a slip handed in a few weeks late", () => {
    // The normal case here: three November receipts were filed in December.
    // If this fired, the step would fire on most expenses and be clicked past.
    expect(expenseRelease({ ...base, date: "2026-11-05" })).toBeNull();
    expect(expenseRelease({ ...base, date: "2026-10-28" })).toBeNull();
  });

  it("asks when the date reads two ways round", () => {
    const asked = expenseRelease({
      ...base,
      date: "2026-01-12",
      dateWarning: "This was read as January 12 2026. It may be December 1.",
    });
    expect(asked).not.toBeNull();
    expect(asked!.reasons[0]).toContain("December 1");
  });

  it("asks when the date is further out than two months", () => {
    const asked = expenseRelease({ ...base, date: "2026-07-03" });
    expect(asked).not.toBeNull();
    expect(asked!.reasons.join(" ")).toContain("months ago");
    // And the line is drawn where the comment says it is, not a day earlier.
    expect(FAR_FROM_TODAY_DAYS).toBe(60);
  });

  it("asks when no category was picked, and says what that costs", () => {
    const asked = expenseRelease({ ...base, categoryLabel: null });
    expect(asked).not.toBeNull();
    expect(asked!.reasons.join(" ")).toContain("Uncategorised");
    expect(asked!.sentence).toContain("no category yet");
  });

  it("names the company, the amount, the category and the month in one sentence", () => {
    const asked = expenseRelease({ ...base, date: "2026-07-03" });
    expect(asked!.sentence).toContain("Umber Works");
    expect(asked!.sentence).toContain("ZAR 249.90");
    expect(asked!.sentence).toContain("Cleaning supplies");
    expect(asked!.sentence).toContain("3 July 2026");
    // Where the file ends up, because that is the other half of "so richtig?".
    expect(asked!.sentence).toContain("July 2026 receipts folder");
  });

  it("leaves the company out rather than invent a name for it", () => {
    /* Measured in the browser on 2026-12-11: opening the dialog within a
     * second of a reload, before the tenant list arrived, produced
     * "This company, 3 July 2026: ZAR 412.50". A step that exists to be
     * believed does not get to make up the first fact in it. */
    const asked = expenseRelease({ ...base, company: null, date: "2026-07-03" });
    expect(asked!.sentence).not.toContain("This company");
    expect(asked!.sentence.startsWith("3 July 2026 (")).toBe(true);
    expect(asked!.sentence).toContain("July 2026 receipts folder.");
    // And the facts it does know are all still there.
    expect(asked!.sentence).toContain("ZAR 249.90");
    expect(asked!.sentence).toContain("Cleaning supplies");
  });

  it("puts the company and the date in front, in Tobias' own order", () => {
    /* "beleg-info ablegen für firma am datum, über betrag für kategorie".
     * The first draft read "Fern42 spent ZAR 412.50, with no category on
     * 11 December 2026, today" — three commas around the date and a clause,
     * "with no category on 11 December", that reads as one thing. The date is
     * the field this whole round is about; it does not go in the middle. */
    const asked = expenseRelease({ ...base, date: "2026-07-03" });
    expect(asked!.sentence.startsWith("Umber Works, 3 July 2026 (")).toBe(true);
    expect(asked!.sentence).toMatch(/: ZAR 249\.90, for Cleaning supplies\./);
  });

  it("spells the date out, because two digits are what traded places", () => {
    expect(spelledOutDate("2026-12-01")).toBe("1 December 2026");
    // Never the numeric form, in any order.
    const asked = expenseRelease({ ...base, date: "2026-07-03", categoryLabel: null });
    expect(asked!.sentence).not.toContain("03.07");
    expect(asked!.sentence).not.toContain("07/03");
    expect(asked!.sentence).not.toContain("2026-07-03");
  });

  it("gives every reason it has, not only the first", () => {
    const asked = expenseRelease({
      ...base,
      date: "2026-01-12",
      dateWarning: "This was read as January 12 2026.",
      categoryLabel: null,
    });
    expect(asked!.reasons).toHaveLength(2);
  });

  it("does not say the date twice when the two readings already explain it", () => {
    // A tilted date is usually also far from today. One sentence about it is
    // enough; two saying nearly the same thing is how a person learns to skim.
    const asked = expenseRelease({
      ...base,
      date: "2026-01-12",
      dateWarning: "This was read as January 12 2026.",
    });
    expect(asked!.reasons).toHaveLength(1);
  });
});
