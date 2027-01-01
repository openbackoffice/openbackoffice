import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";

/** No row whose text gives way until nothing is left of it (2026-12-31).
 *
 *  A row grows by one badge at a time, and each of them is small. The bookings of
 *  a rental got a channel in July, an indemnity in October and a payment status in
 *  December, all in one line beside the guest's name, and on a phone the name was
 *  gone. Two shapes do it:
 *
 *   1. The row may not wrap, and four or more things stand beside the text. They
 *      count one by one, also where they have an element of their own around them:
 *      four badges in one `span` left nothing of a supplier's name.
 *   2. The row may wrap (`flex-wrap`) but never does, because its text is `flex-1`:
 *      that starts from a width of zero, so there is always room for the rest.
 *
 *  `ROW_LEAD` in `components/ui` is the answer to both. A floor (`flex-1 min-w-48`)
 *  makes a row wrap as well. Whether a screen really
 *  fits is measured by `scripts/mobile-audit.mjs`; this is the part of it that
 *  runs with every `vitest`, and that also sees dialogs and folded lists. */
const SRC = path.resolve(__dirname, "..");
const MOST_BESIDE = 3;

/** Looked at, at every width, and right as they are. */
const MEASURED = [
  // Measures whether its buttons fit and decides by that.
  "components/ui/index.tsx h1",
  // One line on purpose, with a short spelling of the month for a phone.
  "components/calendar/CalendarToolbar.tsx span",
  // Small signs, not words.
  "components/collaboration/ChannelList.tsx span",
  "components/mail/MailContent.tsx h2",
];

function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = path.join(dir, e.name);
    if (e.isDirectory()) return files(full);
    return /\.tsx$/.test(e.name) && !/\.test\.tsx$/.test(e.name) ? [full] : [];
  });
}

type Element = ts.JsxElement | ts.JsxSelfClosingElement;
const isElement = (node: ts.Node): node is Element => ts.isJsxElement(node) || ts.isJsxSelfClosingElement(node);
const opening = (node: Element) => (ts.isJsxElement(node) ? node.openingElement : node);

function classesOf(node: Element): string[] {
  const attribute = opening(node).attributes.properties.find(
    (p): p is ts.JsxAttribute => ts.isJsxAttribute(p) && p.name.getText() === "className",
  );
  return attribute?.initializer?.getText().split(/[\s"'`{}(),]+/) ?? [];
}

// At every width: `max-md:basis-…` alone left a name 21px on a tablet.
const hasFloor = (own: string[]) => own.some((c) => /^basis-|^min-w-(?!0$)/.test(c));

/** Text, or a field, that starts from a width of zero. An empty `flex-1` only
 *  pushes the rest to the right. */
function startsFromZero(node: Element): boolean {
  const tag = opening(node).tagName.getText();
  if (tag === "RowText") return true;
  const own = classesOf(node);
  const spacer = ts.isJsxSelfClosingElement(node) && /^(span|div)$/.test(tag);
  return own.includes("flex-1") && !spacer && !hasFloor(own);
}

/** Text that can shrink to nothing, wherever it starts from. */
function givesWay(node: Element): boolean {
  const own = classesOf(node);
  return startsFromZero(node) || ((own.includes("truncate") || own.includes("min-w-0")) && !hasFloor(own));
}

const isRow = (own: string[]) =>
  (own.includes("flex") || own.includes("inline-flex") || own.includes("ROW")) && !own.includes("flex-col");

/** How many things an element puts into a line that may not break. */
function weight(node: Element): number {
  if (!ts.isJsxElement(node) || !isRow(classesOf(node)) || classesOf(node).includes("flex-wrap")) return 1;
  return places(node).reduce((sum, place) => sum + Math.max(...place.map(weight)), 0) || 1;
}

/** What can stand in the row at the same time, one entry per place: `a && <X/>`
 *  and `a ? <X/> : <Y/>` are one place each. */
function places(node: ts.JsxElement | ts.JsxFragment): Element[][] {
  return node.children.flatMap((child): Element[][] => {
    if (isElement(child)) return [[child]];
    if (ts.isJsxFragment(child)) return places(child);
    if (!ts.isJsxExpression(child) || !child.expression) return [];
    const found: Element[] = [];
    let inside: Element[][] = [];
    const dig = (n: ts.Node) => {
      if (isElement(n)) found.push(n);
      else if (ts.isJsxFragment(n)) inside = places(n).length > inside.length ? places(n) : inside;
      else ts.forEachChild(n, dig);
    };
    dig(child.expression);
    return [...(found.length ? [found] : []), ...inside];
  });
}

function rowsThatSqueeze(file: string): string[] {
  const source = ts.createSourceFile(file, readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const name = path.relative(SRC, file).replace(/\\/g, "/");
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    if (ts.isJsxElement(node)) {
      const row = classesOf(node);
      if (isRow(row)) {
        const all = places(node);
        const wraps = row.includes("flex-wrap");
        const text = all.flat().find(wraps ? startsFromZero : givesWay);
        if (text && !MEASURED.includes(`${name} ${opening(text).tagName.getText()}`)) {
          const others = all.filter((place) => !place.includes(text));
          const beside = others.reduce((sum, place) => sum + Math.max(...place.map(weight)), 0);
          const { line } = source.getLineAndCharacterOfPosition(node.getStart());
          if (wraps && beside > 0) found.push(`${name}:${line + 1} may wrap, but never does`);
          else if (!wraps && beside > MOST_BESIDE) found.push(`${name}:${line + 1} has ${beside} things beside its text`);
        }
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

describe("rows", () => {
  it("wrap before their text gives way (ROW_LEAD)", () => {
    expect(files(SRC).flatMap(rowsThatSqueeze)).toEqual([]);
  });
});
