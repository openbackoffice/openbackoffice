import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { DESKTOP_QUERY, PHONE_QUERY } from "./breakpoint";
import { MOBILE_QUERY } from "./useIsMobile";

const read = (...path: string[]) => readFileSync(join(__dirname, "..", ...path), "utf8");

/** Enough of a media query engine for the features used here. */
function matches(query: string, screen: { width: number; height: number; pointer: string }): boolean {
  return query.split(",").every((part) => part.trim().length > 0) &&
    query.split(",").some((part) =>
      part.split(" and ").every((condition) => {
        const [, feature, value] = condition.match(/\(([\w-]+):\s*([\w.]+)\)/)!;
        if (feature === "pointer") return screen.pointer === value;
        const limit = parseFloat(value);
        const actual = feature.endsWith("width") ? screen.width : screen.height;
        return feature.startsWith("min-") ? actual >= limit : actual <= limit;
      }),
    );
}

describe("what counts as a phone", () => {
  const phone = (width: number, height: number, pointer = "coarse") => matches(PHONE_QUERY, { width, height, pointer });

  it("is a phone upright and on its side", () => {
    expect(phone(390, 664)).toBe(true);
    expect(phone(844, 390)).toBe(true);
    expect(phone(956, 440)).toBe(true);
  });

  it("is not a tablet, and not a flat window on a PC", () => {
    expect(phone(768, 1024)).toBe(false);
    expect(phone(1133, 650)).toBe(false);
    expect(phone(1366, 400, "fine")).toBe(false);
  });

  it("is a phone or a desktop, never both and never neither", () => {
    for (const width of [320, 767, 767.5, 768, 844, 1366]) {
      for (const height of [320, 479, 479.5, 480, 900]) {
        for (const pointer of ["coarse", "fine", "none"]) {
          const screen = { width, height, pointer };
          expect(matches(DESKTOP_QUERY, screen), JSON.stringify(screen)).toBe(!matches(PHONE_QUERY, screen));
        }
      }
    }
  });

  it("is the same question in the hook, in the Tailwind config and in the CSS", () => {
    expect(MOBILE_QUERY).toBe(PHONE_QUERY);
    const config = read("..", "tailwind.config.ts");
    expect(config).toMatch(/md: \{ raw: DESKTOP_QUERY \}/);
    expect(config).toMatch(/addVariant\("max-md", `@media \$\{PHONE_QUERY\}`\)/);
    for (const file of [["index.css"], ["styles", "calendar-theme.css"]]) {
      const queries = [...read(...file).matchAll(/@media ([^{]*\b76[78][^{]*)\{/g)].map((m) => m[1].trim());
      expect(queries.length, file.join("/")).toBeGreaterThan(0);
      for (const query of queries) expect(query.startsWith(PHONE_QUERY.split(",")[0]), query).toBe(true);
      // The 16px rule asks for any finger, which contains the second half.
      for (const query of queries.filter((q) => !q.endsWith(", (pointer: coarse)"))) {
        expect(query).toBe(PHONE_QUERY);
      }
    }
  });
});
