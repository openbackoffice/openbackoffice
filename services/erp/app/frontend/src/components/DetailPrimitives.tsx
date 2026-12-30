import { useId } from "react";
import type React from "react";
import { Input } from "@/components/ui";

/** Detect a value that renders as a link, and produce its href.
 *
 * FB2 — the operator’s complaint was that websites and emails were plain text: you
 * had to select-copy-paste them into a new tab or mail client. The right layer
 * for the fix is `Field`, not every detail page: this is the one primitive that
 * ALREADY sees every value the CRM shows, and a callsite that opts in gets it
 * on the person page AND the company page AND the mail composer AND whichever
 * screen else the primitive picks up next.
 *
 * A URL without a scheme (`tenant-a.example`) still opens correctly — browsers
 * only follow `http`/`https`/`mailto`/`tel` from a link, so a bare domain gets
 * `https://` glued on. Multiple websites in one field (comma or space
 * separated) go on the shelf: nobody enters them that way today.
 */
type FieldKind = "text" | "email" | "url" | "phone" | "folder";

function autoLink(kind: FieldKind, value: string): { href: string; external: boolean } | null {
  const raw = value.trim();
  if (!raw) return null;
  switch (kind) {
    case "email":
      return { href: `mailto:${raw}`, external: false };
    case "phone":
      // Digits + one leading + only, so a phone-number field with notes doesn't
      // produce a `tel:` that a dialler chokes on.
      return { href: `tel:${raw.replace(/[^\d+]/g, "")}`, external: false };
    case "url":
    case "folder":
      return {
        href: /^https?:\/\//i.test(raw) ? raw : `https://${raw}`,
        external: true,
      };
    default:
      return null;
  }
}

/** View-mode field.
 *
 * WHAT AN EMPTY VALUE MEANS DEPENDS ON THE CALLER, so it is a prop.
 * - Detail pages historically wanted empties to VANISH (CLAUDE.md §8, the
 *   maintained-fields rule). That is still the default.
 * - FB2 asked for empties to be "greyed out or collapsed" on the fields that
 *   are worth admitting exist — a person's phone is not always known, but the
 *   card should not hide the row silently. `emptyPlaceholder="—"` renders a
 *   subtle grey dash instead of returning null.
 * Passing an empty string to `emptyPlaceholder` keeps the historical behaviour.
 */
export function Field({
  label,
  value,
  kind = "text",
  emptyPlaceholder = "",
}: {
  label: string;
  value?: string | null;
  kind?: FieldKind;
  emptyPlaceholder?: string;
}) {
  const trimmed = value?.trim() ?? "";
  if (!trimmed) {
    if (!emptyPlaceholder) return null;
    return (
      <div>
        <dt className="text-xs text-gray-400 uppercase tracking-wide">{label}</dt>
        <dd className="text-sm text-gray-400 mt-0.5">{emptyPlaceholder}</dd>
      </div>
    );
  }
  const link = autoLink(kind, trimmed);
  return (
    <div>
      <dt className="text-xs text-gray-400 uppercase tracking-wide">{label}</dt>
      {/* `break-words` because the values here are exactly the strings that have
          no spaces in them: an email address, an ID number, a bank account.
          `anele.mbeki@example.com` wanted 227px in a 122px column on a phone and
          pushed the whole staff record sideways. Breaking mid-word is ugly;
          a record you have to scroll horizontally to read is worse, and
          truncating would hide the half of an address that identifies it. */}
      {link ? (
        <dd className="text-sm mt-0.5 break-words">
          <a
            href={link.href}
            target={link.external ? "_blank" : undefined}
            rel={link.external ? "noopener noreferrer" : undefined}
            className="text-accent-500 hover:underline"
          >
            {trimmed}
          </a>
        </dd>
      ) : (
        <dd className="text-sm text-gray-900 mt-0.5 break-words">{trimmed}</dd>
      )}
    </div>
  );
}

export interface FieldSpec {
  label: string;
  value?: string | null;
  kind?: FieldKind;
}

/** A view-mode field grid that puts the DATA in the grid and the gaps in a line.
 *
 * FB3, after FB2's attempt was judged insufficient — and the judgement was
 * right. FB2 gave the empty staples a grey dash, which admits the field exists
 * but costs the same real estate as a filled one: a label, a row, a column
 * slot. On a contact with three of eight fields filled, five sixths of the card
 * was still dedicated to absence, which is the opposite of the operator’s brief ("the
 * eye focuses on data and not empty fields").
 *
 * Hiding them outright is the other extreme and was the behaviour before FB2.
 * It fails differently: nothing tells you a phone number is missing, so nobody
 * ever fills one in, and a sparse record can render as a bare heading.
 *
 * So the grid PARTITIONS. Filled fields render as fields. Empty ones collapse
 * into a single muted line naming them — one row for all of them, however many
 * there are. The information survives, at a size proportional to its worth.
 *
 * Data-driven rather than inspecting children: reading `props.children` to sort
 * them would break the moment a caller wraps one in a conditional or a
 * fragment, and this has to hold for every detail page in the app.
 */
export function FieldGrid({
  fields,
  columns = 2,
}: {
  fields: FieldSpec[];
  /** 1 for a narrow card, 2 for the standard detail column. */
  columns?: 1 | 2;
}) {
  const filled = fields.filter((f) => (f.value ?? "").trim() !== "");
  const empty = fields.filter((f) => (f.value ?? "").trim() === "");

  return (
    <>
      {filled.length > 0 && (
        <dl
          className={
            columns === 2
              ? "grid grid-cols-1 sm:grid-cols-2 gap-x-6 gap-y-4"
              : "grid grid-cols-1 gap-y-4"
          }
        >
          {filled.map((f) => (
            <Field key={f.label} label={f.label} value={f.value} kind={f.kind} />
          ))}
        </dl>
      )}
      {empty.length > 0 && (
        // Not a `<dl>`: these have no values, so a definition list would be
        // lying about its own structure. Lower-case rather than the uppercase
        // labels above, because the point is that this line recedes.
        <p className={`text-xs text-gray-400 ${filled.length > 0 ? "mt-4" : ""}`}>
          Not recorded: {empty.map((f) => f.label.toLowerCase()).join(", ")}
        </p>
      )}
    </>
  );
}

/** Edit-mode field on the shared Input primitive, so staff and rentals forms
 *  pick up the design-system field styling from one place (14-C). */
export function EditField({ label, name, value, onChange, type = "text", placeholder, labelSuffix }: {
  label: string; name: string; value: string;
  onChange: (n: string, v: string) => void; type?: string;
  placeholder?: string; labelSuffix?: React.ReactNode;
}) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="block text-xs font-medium text-gray-500 mb-1.5">{label}{labelSuffix}</label>
      <Input
        id={id}
        type={type}
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(name, e.target.value)}
      />
    </div>
  );
}

export function SectionHeading({ title, flush = false }: { title: string; flush?: boolean }) {
  // flush: no top separator — for sections that sit at the top of their own card
  return (
    <h2 className={`text-xs font-medium text-gray-500 uppercase tracking-wider ${flush ? "" : "pt-4 border-t border-border"}`}>
      {title}
    </h2>
  );
}
