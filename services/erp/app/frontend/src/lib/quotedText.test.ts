import { describe, expect, it } from "vitest";
import { isForward, splitQuotedText, textParts } from "@/lib/quotedText";

describe("splitQuotedText", () => {
  it("folds what Gmail puts under an answer", () => {
    const { own, quoted } = splitQuotedText(
      "Yes, that works.\n\nOn Mon, 28 Dec 2026 at 10:00, Katja <katja@example.com> wrote:\n> Is Friday fine?\n> Katja",
    );
    expect(own).toBe("Yes, that works.");
    expect(quoted).toContain("> Is Friday fine?");
  });

  it("knows the line when it is wrapped, and in German", () => {
    expect(splitQuotedText("Ok.\nOn Mon, 28 Dec 2026 at 10:00, Katja\n<katja@example.com> wrote:\n> Hi").own).toBe("Ok.");
    expect(splitQuotedText("Ja.\nAm 28.12.2026 um 10:00 schrieb Katja:\n> Hallo").own).toBe("Ja.");
  });

  it("knows Outlook's block of headers", () => {
    const text = "Thanks.\n\nFrom: Katja\nSent: Monday, 28 December 2026\nTo: us\nSubject: Friday\n\nIs Friday fine?";
    expect(splitQuotedText(text).own).toBe("Thanks.");
  });

  it("does not take a sentence for a header", () => {
    const text = "Hello\nFrom: the gate, turn left.\nSee you.";
    expect(splitQuotedText(text)).toEqual({ own: text, quoted: "" });
  });

  it("hides nothing when the answers stand between the quoted lines", () => {
    const text = "See below.\nOn Mon, Katja wrote:\n> Friday?\nYes.\n> Ten o'clock?\nBetter eleven.";
    expect(splitQuotedText(text)).toEqual({ own: text, quoted: "" });
  });

  it("shows a mail that is nothing but the quote", () => {
    const text = "> only this\n> and this";
    expect(splitQuotedText(text)).toEqual({ own: text, quoted: "" });
  });
});

describe("isForward", () => {
  it("reads the subject, because there the quote is the mail", () => {
    expect(isForward("Fwd: Invoice")).toBe(true);
    expect(isForward("WG: Rechnung")).toBe(true);
    expect(isForward("Re: Fwd: Invoice")).toBe(false);
    expect(isForward(null)).toBe(false);
  });
});

describe("textParts", () => {
  it("finds links and addresses and leaves the punctuation to the sentence", () => {
    expect(textParts("See https://example.com/a?b=1. Or ask me@example.com!")).toEqual([
      { text: "See " },
      { text: "https://example.com/a?b=1", href: "https://example.com/a?b=1" },
      { text: ". Or ask " },
      { text: "me@example.com", href: "mailto:me@example.com" },
      { text: "!" },
    ]);
  });
  it("gives the text back when there is nothing to link", () => {
    expect(textParts("Hello")).toEqual([{ text: "Hello" }]);
  });
});
