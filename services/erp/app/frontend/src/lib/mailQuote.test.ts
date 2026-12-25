import { describe, expect, it } from "vitest";
import { forwardQuoteHtml, replyQuoteHtml } from "./mailQuote";

// Bug from production (the operator, 2026-11-30): a forward carried the original's
// header lines and its attachments, but not its text. The quote was built from
// `body_text` only, and a mail that arrives as HTML alone (most newsletters,
// many webmail and Outlook senders) has none.

const base = {
  from_addr: "sender@example.com",
  from_name: "A Sender",
  received_at: "2026-11-30T08:15:00",
  subject: "Quarterly figures",
  to_addrs: ["info@example.com"],
  cc_addrs: [] as string[],
};

// The real sanitizer needs a DOM, which this suite does not load; what is
// tested here is that the quote USES it, so a marker stands in for it.
const mark = (html: string) => `[clean]${html}[/clean]`;

describe("forwardQuoteHtml", () => {
  it("carries the body of a mail that has only an HTML part", () => {
    const html = forwardQuoteHtml(
      { ...base, body_text: null, body_html: "<p>The figures are <b>attached</b>.</p>" },
      mark,
    );
    expect(html).toContain("The figures are <b>attached</b>.");
  });

  it("passes the HTML through the sanitizer, never raw", () => {
    const html = forwardQuoteHtml(
      { ...base, body_text: null, body_html: "<p>hello</p>" },
      mark,
    );
    expect(html).toContain("[clean]<p>hello</p>[/clean]");
  });

  it("prefers the HTML part when both exist, so the formatting survives", () => {
    const html = forwardQuoteHtml(
      { ...base, body_text: "plain version", body_html: "<p>rich <i>version</i></p>" },
      mark,
    );
    expect(html).toContain("rich <i>version</i>");
    expect(html).not.toContain("plain version");
  });

  it("quotes a plain-text mail escaped, line by line", () => {
    const html = forwardQuoteHtml(
      { ...base, body_text: "Line 1\n<not a tag>", body_html: null },
      mark,
    );
    expect(html).toContain("Line 1<br>&lt;not a tag&gt;");
  });

  it("keeps the header block and the blockquote either way", () => {
    const html = forwardQuoteHtml({ ...base, body_text: null, body_html: null }, mark);
    expect(html.startsWith("<p><br></p><blockquote>")).toBe(true);
    expect(html).toContain("---------- Forwarded message ----------");
    expect(html).toContain("From: A Sender &lt;sender@example.com&gt;");
    expect(html).toContain("Subject: Quarterly figures");
    expect(html.endsWith("</blockquote>")).toBe(true);
  });

  it("treats an HTML part that is only whitespace as absent", () => {
    const html = forwardQuoteHtml(
      { ...base, body_text: "the text", body_html: "  \n " },
      mark,
    );
    expect(html).toContain("the text");
  });
});

// Bug from production (the operator, 2026-12-07): a reply went out with the user's
// text alone. The reply now quotes the original the same way the forward does.
describe("replyQuoteHtml", () => {
  it("opens with an empty line to type in, then the quote", () => {
    const html = replyQuoteHtml({ ...base, body_text: "hello", body_html: null }, mark);
    expect(html.startsWith("<p><br></p><blockquote>")).toBe(true);
    expect(html.endsWith("</blockquote>")).toBe(true);
  });

  it("carries From, Sent, To and Subject, in that order", () => {
    const html = replyQuoteHtml({ ...base, body_text: "hello", body_html: null }, mark);
    const from = html.indexOf("From: A Sender &lt;sender@example.com&gt;");
    const sent = html.indexOf("Sent: ");
    const to = html.indexOf("To: info@example.com");
    const subject = html.indexOf("Subject: Quarterly figures");
    expect(from).toBeGreaterThan(-1);
    expect(sent).toBeGreaterThan(from);
    expect(to).toBeGreaterThan(sent);
    expect(subject).toBeGreaterThan(to);
    expect(html).not.toContain("Cc:");
  });

  it("adds a Cc line only when the original had one", () => {
    const html = replyQuoteHtml(
      { ...base, cc_addrs: ["a@example.com", "b@example.com"], body_text: "x", body_html: null },
      mark,
    );
    expect(html).toContain("Cc: a@example.com, b@example.com");
  });

  it("quotes the HTML part through the sanitizer and keeps an earlier quote chain", () => {
    const original = "<p>Sure.</p><blockquote><p>Earlier question</p><blockquote><p>First mail</p></blockquote></blockquote>";
    const html = replyQuoteHtml({ ...base, body_text: "Sure.", body_html: original }, mark);
    expect(html).toContain(`[clean]${original}[/clean]`);
    // The new quote wraps the old chain: three levels deep at the innermost.
    expect(html.match(/<blockquote>/g)?.length).toBe(3);
  });

  it("escapes a plain-text original and header values", () => {
    const html = replyQuoteHtml(
      { ...base, subject: "<b>x</b>", body_text: "1 < 2\n> earlier", body_html: null },
      mark,
    );
    expect(html).toContain("Subject: &lt;b&gt;x&lt;/b&gt;");
    expect(html).toContain("1 &lt; 2<br>&gt; earlier");
  });
});
