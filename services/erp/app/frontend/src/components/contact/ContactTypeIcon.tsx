import { cx } from "@/components/ui";

/* Person or company, told apart at a glance (the operator, 2026-07-26): the contact
 * list is one mixed, alphabetical list now, so the row itself has to say which
 * kind of thing it is. THREE signals carry it rather than one — the glyph, the
 * shape (round for a human, squared for an organisation) and the FILL (accent
 * for a person, brand-neutral emerald for a company) — so it still reads in a
 * screenshot, in a colour-blind eye and at the size of a table cell.
 *
 * FB2 sharpened the differentiator: an emerald fill for companies rather than
 * neutral grey, because the two round-vs-squared shapes read almost the same
 * next to each other when both are grey (the difference is 4px of border
 * radius). One extra hue was the cheapest fix that survived the operator’s "search
 * best practices" — Google Contacts uses a coloured avatar for people and an
 * outline for buildings, HubSpot uses two different fills; two DIFFERENT fills
 * is the pattern that works down to the 20px inline mark.
 *
 * Drawn here for the same reason as the nav icons: two glyphs do not justify a
 * dependency, and one shared stroke weight keeps them siblings of the sidebar
 * set. */

function Glyph({ children, className }: { children: React.ReactNode; className?: string }) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={cx("flex-shrink-0", className)}
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export function PersonGlyph({ className }: { className?: string }) {
  return (
    <Glyph className={className}>
      <circle cx="12" cy="8" r="3.5" />
      <path d="M5 20c.9-3.4 3.6-5.2 7-5.2s6.1 1.8 7 5.2" />
    </Glyph>
  );
}

export function CompanyGlyph({ className }: { className?: string }) {
  return (
    <Glyph className={className}>
      {/* An office block: two storeys of windows and a door. */}
      <path d="M4 20V6a1 1 0 0 1 1-1h9a1 1 0 0 1 1 1v14" />
      <path d="M15 10h4a1 1 0 0 1 1 1v9" />
      <path d="M3 20h18" />
      <path d="M7 9h2M7 13h2M11 9h1M11 13h1M17.5 14h.5" />
      <path d="M9 20v-3h2v3" />
    </Glyph>
  );
}

/** The avatar an entry carries in the list. `size` follows the container: the
 *  card grid gets the 40px badge, a table row the 24px inline mark.
 *
 *  Sizes lifted a step in FB2 (36→40 in cards, 20→24 in table): the 20px
 *  mark on a table row read as a bullet point rather than as a category, and
 *  the operator’s complaint was specifically that the difference did not travel down
 *  a scanned page. The 24px mark now leaves room for a stroke weight the
 *  cell-size sibling did not have.
 */
export default function ContactTypeIcon({
  kind,
  size = "md",
  title,
}: {
  kind: "person" | "company";
  size?: "sm" | "md";
  title?: string;
}) {
  const person = kind === "person";
  const label = title ?? (person ? "Person" : "Company");
  return (
    <span
      title={label}
      aria-label={label}
      role="img"
      className={cx(
        "inline-flex items-center justify-center flex-shrink-0 border",
        size === "md" ? "w-10 h-10" : "w-6 h-6",
        person
          ? // Round + accent for a human. `bg-accent-50` follows the active
            // company (tenant A blue, tenant B orange), so a person's mark carries
            // the badge of the tenant they belong to as a second, quiet signal.
            "rounded-full bg-accent-50 text-accent-700 border-accent-200"
          : // Squared + emerald for an organisation. Emerald because it never
            // conflicts with either tenant accent and keeps both marks reading
            // as "belongs to the same set" — one hue, different roles.
            "rounded-md bg-emerald-50 text-emerald-700 border-emerald-200",
      )}
    >
      {person ? (
        <PersonGlyph className={size === "md" ? "w-5 h-5" : "w-4 h-4"} />
      ) : (
        <CompanyGlyph className={size === "md" ? "w-5 h-5" : "w-4 h-4"} />
      )}
    </span>
  );
}
