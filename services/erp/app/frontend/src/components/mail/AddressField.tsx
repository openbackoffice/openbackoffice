import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { AddressSuggestion } from "@/lib/types";
import { Input, cx } from "@/components/ui";
import TenantBadge from "@/components/TenantBadge";

// A recipient field that knows the CRM (the operator’s extra round, 2026-07-29: "bei
// 'neue Mail' beim tippen soll es auch aus dem crm die adressen matchen").
//
// The field stays a plain comma-separated text input rather than becoming a
// chip editor. Two reasons: pasting a list of addresses has to keep working,
// and the value goes to an API that takes exactly this string — a chip widget
// would add a parse/serialise round trip and a class of bugs with it, for a
// field that is usually one address long.
//
// Only the LAST segment is matched. Typing "katja@example.com, ste" looks up
// "ste", which is what the caret is on.

const MIN_QUERY = 2;

/** A field without a box, for a line of the composer's letterhead: the line
 *  around it shows where it is and that it has the focus. */
export const BARE_FIELD =
  "h-11 w-full min-w-0 flex-1 bg-transparent text-sm text-gray-900 placeholder:text-fg-subtle " +
  "focus:outline-none md:h-8 md:text-xs";

function lastSegment(value: string): string {
  return value.split(",").pop()?.trim() ?? "";
}

function replaceLastSegment(value: string, email: string): string {
  const parts = value.split(",");
  parts[parts.length - 1] = ` ${email}`;
  // Trailing comma + space so the next address can be typed straight on.
  return `${parts.join(",").trimStart()}, `;
}

export default function AddressField({
  value,
  onChange,
  placeholder,
  label,
  dense = true,
  bare = false,
  autoFocus,
  id,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  label?: string;
  dense?: boolean;
  /** Only the text, without the box. See `BARE_FIELD`. */
  bare?: boolean;
  autoFocus?: boolean;
  id?: string;
}) {
  const { can } = useAuth();
  const [open, setOpen] = useState(false);
  const [highlight, setHighlight] = useState(0);
  const wrapper = useRef<HTMLDivElement | null>(null);

  const query = lastSegment(value);
  const enabled = can("contacts") && open && query.length >= MIN_QUERY;

  const { data: suggestions = [] } = useQuery<AddressSuggestion[]>({
    queryKey: ["address-book", query],
    queryFn: () => api.get("/contacts/addresses", { params: { search: query } }).then((r) => r.data),
    // Suggestions are a convenience: a contacts-less account simply types the
    // address, and the endpoint would refuse anyway (it serves CRM data).
    enabled,
    staleTime: 30_000,
  });

  // Already-typed addresses are not worth suggesting again.
  const chosen = new Set(
    value.split(",").map((part) => part.trim().toLowerCase()).filter(Boolean),
  );
  const visible = suggestions.filter((s) => !chosen.has(s.email.toLowerCase())).slice(0, 8);

  useEffect(() => setHighlight(0), [query]);

  useEffect(() => {
    function onClickOutside(event: MouseEvent) {
      if (wrapper.current && !wrapper.current.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", onClickOutside);
    return () => document.removeEventListener("mousedown", onClickOutside);
  }, []);

  function choose(suggestion: AddressSuggestion) {
    onChange(replaceLastSegment(value, suggestion.email));
    setOpen(false);
  }

  function onKeyDown(event: React.KeyboardEvent) {
    if (visible.length === 0) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      setHighlight((h) => (h + 1) % visible.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlight((h) => (h - 1 + visible.length) % visible.length);
    } else if (event.key === "Enter" && open) {
      // Only when the list is actually showing something to pick — otherwise
      // Enter belongs to the form.
      event.preventDefault();
      choose(visible[highlight]);
    } else if (event.key === "Escape" && open) {
      // Used up here: it closes the list, not the composer around it.
      event.preventDefault();
      setOpen(false);
    }
  }

  const field = {
    id,
    type: "text",
    // The right keyboard, and no capital at the start of an address.
    inputMode: "email" as const,
    autoCapitalize: "none",
    autoCorrect: "off",
    autoFocus,
    autoComplete: "off",
    value,
    placeholder,
    "aria-label": label ?? placeholder,
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
      onChange(e.target.value);
      setOpen(true);
    },
    onFocus: () => setOpen(true),
    onKeyDown,
  };

  return (
    <div className={cx("relative", bare && "min-w-0 flex-1")} ref={wrapper}>
      {bare ? <input {...field} className={BARE_FIELD} /> : <Input {...field} dense={dense} fluid className="w-full" />}
      {open && visible.length > 0 && (
        <div className="absolute z-30 mt-1 w-full bg-card-raised border border-border rounded-lg shadow-overlay max-h-56 overflow-y-auto divide-y divide-border">
          {visible.map((s, idx) => (
            <button
              key={`${s.kind}${s.id}${s.email}`}
              type="button"
              onMouseEnter={() => setHighlight(idx)}
              onClick={() => choose(s)}
              className={`w-full max-md:min-h-[44px] text-left px-3 py-2 text-sm flex items-center justify-between gap-2 ${
                idx === highlight ? "bg-gray-100" : ""
              }`}
            >
              <span className="min-w-0">
                <span className="block text-gray-900 truncate">
                  {s.name}
                </span>
                <span className="block text-xs text-gray-400 truncate">{s.email}</span>
              </span>
              {/* Contacts are cross-tenant, so whose contact it is matters. */}
              <TenantBadge tenantId={s.tenant_id} short className="flex-shrink-0" />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
