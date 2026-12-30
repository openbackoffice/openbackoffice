import { readFileSync, readdirSync } from "node:fs";
import path from "node:path";
import ts from "typescript";
import { describe, expect, it } from "vitest";

/** No characters standing in for icons (MOB-MAIL).
 *
 *  ✕, ▾ and 📎 are drawn by whatever font the device has: in colour here, as an
 *  empty box there, at another size than the icon beside it, and read aloud by a
 *  screen reader as "multiplication x". `components/Icon.tsx` has all of them.
 *
 *  Only what reaches the screen is looked at: text in JSX and string literals,
 *  never a comment. An arrow BETWEEN two things ("12 Dec → 14 Dec", "Settings →
 *  Company") is punctuation and stays, and so does a times sign in "2 × 40". */
const GLYPH =
  /[\u{1F300}-\u{1FAFF}\u2600-\u27BF\u25A0-\u25FF\u2B00-\u2BFF\u2190\u2191\u2193-\u21FF\u2039\u203A\u22EF\u2139]/u;
const ALONE = /^\s*[→×+]\s*$/;

const SRC = path.resolve(__dirname, "..");

function files(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const full = path.join(dir, e.name);
    if (e.isDirectory()) return files(full);
    return /\.tsx?$/.test(e.name) && !/\.test\.tsx?$/.test(e.name) ? [full] : [];
  });
}

function glyphsIn(file: string): string[] {
  const source = ts.createSourceFile(file, readFileSync(file, "utf8"), ts.ScriptTarget.Latest, true);
  const found: string[] = [];
  const visit = (node: ts.Node) => {
    const text =
      ts.isJsxText(node) || ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) ||
      ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)
        ? node.text
        : "";
    const aloneInJsx = ALONE.test(text) && ts.isJsxText(node) && node.parent.getChildCount() <= 3;
    if (GLYPH.test(text) || (aloneInJsx && childCount(node.parent) === 1)) {
      const { line } = source.getLineAndCharacterOfPosition(node.getStart());
      found.push(`${path.relative(SRC, file).replace(/\\/g, "/")}:${line + 1} ${text.trim().slice(0, 60)}`);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

function childCount(node: ts.Node): number {
  return ts.isJsxElement(node) ? node.children.length : 0;
}

describe("icons", () => {
  it("are drawn by Icon, not by a character", () => {
    expect(files(SRC).flatMap(glyphsIn)).toEqual([]);
  });
});
