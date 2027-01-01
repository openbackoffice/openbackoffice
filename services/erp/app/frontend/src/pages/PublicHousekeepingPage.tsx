import Icon from "@/components/Icon";
import { useEffect, useMemo, useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import { appLocale } from "@/lib/regional";
import { stayTimeLabel } from "@/lib/rentalsFormat";

// The housekeeping page of one stay (HK-1) — PUBLIC and UNAUTHENTICATED.
// Reached by scanning the QR on the Monday week sheet or on the booking page.
//
// Same shape as the receipt and pay pages: outside the auth layout, bare axios,
// mobile-first. The token is the whole identity and opens exactly this stay's
// list. Whoever ticks types their name once; the phone remembers it.
//
// Used standing in a unit with a cloth in the other hand: every row is one big
// tap target, and a tick shows immediately.

const pub = axios.create({ baseURL: "/api/v1" });
const NAME_KEY = "bf2-housekeeping-name";

function detail(err: unknown): string | undefined {
  return axios.isAxiosError(err) ? err.response?.data?.detail : undefined;
}

interface HkItem {
  id: number;
  title: string;
  kind: string;
  group_name: string | null;
  due_date: string | null;
  done: boolean;
  done_by: string | null;
  can_untick: boolean;
}

interface HkInventoryLine {
  section: string;
  name: string;
  quantity: string | null;
}

interface HkPage {
  unit_name: string;
  check_in: string;
  check_out: string;
  nights: number;
  arrival_time: string;
  arrival_time_set: boolean;
  departure_time: string;
  departure_time_set: boolean;
  guests_count: number | null;
  valid_until: string;
  items: HkItem[];
  inventory: HkInventoryLine[];
}

/** A plain calendar day ("2026-10-19") as "Sun, 19 Oct". Read as UTC and shown
 *  as UTC, so no time zone can move it to the day before. */
function day(iso: string): string {
  return new Date(`${iso}T00:00:00Z`).toLocaleDateString(appLocale(), {
    weekday: "short",
    day: "numeric",
    month: "short",
    timeZone: "UTC",
  });
}

function readName(): string {
  try {
    return localStorage.getItem(NAME_KEY) ?? "";
  } catch {
    return "";
  }
}

function saveName(name: string) {
  try {
    localStorage.setItem(NAME_KEY, name);
  } catch {
    // Private mode: the name just has to be typed again next time.
  }
}

function groupByDay(items: HkItem[], page: HkPage): { label: string; items: HkItem[] }[] {
  const order: string[] = [];
  const map = new Map<string, HkItem[]>();
  for (const item of items) {
    const key = item.due_date ?? "";
    if (!map.has(key)) {
      map.set(key, []);
      order.push(key);
    }
    map.get(key)!.push(item);
  }
  return order.map((key) => {
    let label = key ? day(key) : "Any time";
    if (key && key < page.check_in) label = `Before arrival · ${label}`;
    else if (key === page.check_in) label = `Arrival day · ${label}`;
    else if (key === page.check_out) label = `Departure day · ${label}`;
    else if (key && key > page.check_out) label = `After departure · ${label}`;
    return { label, items: map.get(key)! };
  });
}

function groupInventory(lines: HkInventoryLine[]): { section: string; lines: HkInventoryLine[] }[] {
  const order: string[] = [];
  const map = new Map<string, HkInventoryLine[]>();
  for (const line of lines) {
    if (!map.has(line.section)) {
      map.set(line.section, []);
      order.push(line.section);
    }
    map.get(line.section)!.push(line);
  }
  return order.map((section) => ({ section, lines: map.get(section)! }));
}

export default function PublicHousekeepingPage() {
  const { token } = useParams();
  const [page, setPage] = useState<HkPage | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [name, setName] = useState(readName);
  const [busy, setBusy] = useState<number | null>(null);
  const [hint, setHint] = useState<string | null>(null);

  useEffect(() => {
    pub
      .get<HkPage>(`/housekeeping/${token}`)
      .then((r) => setPage(r.data))
      .catch((err: unknown) =>
        setFailed(detail(err) ?? "This page could not be loaded. Check the connection and try again."),
      );
  }, [token]);

  useEffect(() => {
    if (page) document.title = `Housekeeping · ${page.unit_name}`;
  }, [page]);

  const groups = useMemo(() => (page ? groupByDay(page.items, page) : []), [page]);
  const inventory = useMemo(() => (page ? groupInventory(page.inventory) : []), [page]);

  async function toggle(item: HkItem) {
    const who = name.trim();
    if (!who) {
      setHint("Please enter your name first.");
      document.getElementById("hk-name")?.focus();
      return;
    }
    if (item.done && !item.can_untick) {
      setHint("The office ticked this one. Ask them if it needs reopening.");
      return;
    }
    setHint(null);
    saveName(who);
    setBusy(item.id);
    try {
      const r = await pub.post(`/housekeeping/${token}/items/${item.id}`, { done: !item.done, name: who });
      setPage(r.data);
    } catch (err: unknown) {
      setHint(detail(err) ?? "That did not save. Check the connection and tap again.");
    } finally {
      setBusy(null);
    }
  }

  if (failed) {
    return (
      <div className="min-h-screen bg-bg flex items-start sm:items-center justify-center p-4">
        <div className="bg-card rounded-2xl border border-border w-full max-w-md p-6 text-center space-y-2">
          <h1 className="text-lg font-semibold text-gray-900">Housekeeping list</h1>
          <p className="text-sm text-gray-500">{failed}</p>
        </div>
      </div>
    );
  }

  if (!page) {
    return (
      <div className="min-h-screen bg-bg flex items-start justify-center p-4">
        <p className="text-sm text-gray-400 py-8">Loading the list…</p>
      </div>
    );
  }

  const open = page.items.filter((i) => !i.done).length;

  return (
    <div className="min-h-screen bg-bg flex justify-center p-4 sm:p-6">
      <div className="w-full max-w-md space-y-4">
        <header className="bg-card rounded-2xl border border-border p-4 space-y-1">
          <p className="text-xs text-gray-500">Housekeeping</p>
          <h1 className="text-xl font-semibold text-gray-900">{page.unit_name}</h1>
          <p className="text-sm text-gray-700">
            {day(page.check_in)}, {stayTimeLabel(page.arrival_time, page.arrival_time_set)} to{" "}
            {day(page.check_out)}, {stayTimeLabel(page.departure_time, page.departure_time_set)} · {page.nights} night{page.nights === 1 ? "" : "s"}
            {page.guests_count ? ` · ${page.guests_count} guest${page.guests_count === 1 ? "" : "s"}` : ""}
          </p>
          <p className="text-sm text-gray-500">
            {page.items.length === 0
              ? "No checklist on this stay."
              : open === 0
                ? "Everything is done. Thank you!"
                : `${open} of ${page.items.length} still open`}
          </p>
        </header>

        <div className="bg-card rounded-2xl border border-border p-4 space-y-1.5">
          <label htmlFor="hk-name" className="text-sm font-medium text-gray-900">
            Your name
          </label>
          <input
            id="hk-name"
            className="w-full h-11 px-3 rounded-lg bg-card-raised border border-border text-base text-gray-900"
            value={name}
            autoComplete="given-name"
            onChange={(e) => setName(e.target.value)}
            onBlur={() => name.trim() && saveName(name.trim())}
            placeholder="So the office knows who did it"
          />
          {hint && (
            <p role="alert" className="text-sm text-red-700">
              {hint}
            </p>
          )}
        </div>

        {groups.map((group) => (
          <section key={group.label} className="bg-card rounded-2xl border border-border overflow-hidden">
            <h2 className="px-4 pt-3 pb-1 text-xs font-semibold uppercase tracking-wide text-gray-500">
              {group.label}
            </h2>
            <ul>
              {group.items.map((item) => (
                <li key={item.id} className="border-t border-border first:border-t-0">
                  <button
                    type="button"
                    onClick={() => toggle(item)}
                    disabled={busy !== null}
                    aria-pressed={item.done}
                    className="w-full min-h-[56px] px-4 py-3 flex items-start gap-3 text-left hover:bg-card-raised disabled:opacity-70"
                  >
                    <span
                      aria-hidden
                      className={
                        "mt-0.5 h-6 w-6 flex-shrink-0 rounded-md border-2 flex items-center justify-center text-sm font-bold " +
                        (item.done ? "bg-accent-fill border-accent-fill text-accent-fg" : "border-border-strong")
                      }
                    >
                      {item.done ? <Icon name="check" inline /> : ""}
                    </span>
                    <span className="min-w-0 flex-1">
                      <span className={"block text-base " + (item.done ? "text-gray-500 line-through" : "text-gray-900")}>
                        {item.title}
                      </span>
                      {item.done && item.done_by && (
                        <span className="block text-xs text-gray-500 mt-0.5">Done by {item.done_by}</span>
                      )}
                      {item.kind === "inventory_check" && page.inventory.length > 0 && (
                        <span className="block text-xs text-gray-500 mt-0.5">The list is at the bottom of this page.</span>
                      )}
                    </span>
                    {busy === item.id && <span className="text-xs text-gray-400">Saving…</span>}
                  </button>
                </li>
              ))}
            </ul>
          </section>
        ))}

        {inventory.length > 0 && (
          <details className="bg-card rounded-2xl border border-border overflow-hidden">
            <summary className="px-4 py-3 min-h-[48px] text-sm font-medium text-gray-900 cursor-pointer">
              Inventory of {page.unit_name} ({page.inventory.length} items)
            </summary>
            <div className="px-4 pb-4 space-y-3">
              {inventory.map((group) => (
                <div key={group.section}>
                  <h3 className="text-xs font-semibold uppercase tracking-wide text-gray-500 pt-2">{group.section}</h3>
                  <ul className="text-sm text-gray-900">
                    {group.lines.map((line, i) => (
                      <li key={i} className="flex justify-between gap-3 py-0.5">
                        <span>{line.name}</span>
                        {line.quantity && <span className="text-gray-500 flex-shrink-0">{line.quantity}</span>}
                      </li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          </details>
        )}

        <p className="text-xs text-gray-400 text-center">This link works until {day(page.valid_until)}.</p>
      </div>
    </div>
  );
}
