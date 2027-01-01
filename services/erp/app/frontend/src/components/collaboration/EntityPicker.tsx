import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import type {
  Booking,
  Company,
  InboxResponse,
  IncomingInvoice,
  Invoice,
  KbSearchHit,
  MailDetail,
  MailListItem,
  Person,
  Project,
  Property,
  ResourceEntityType,
  Task,
} from "@/lib/types";
import KbFilePreview from "@/components/knowledge/KbFilePreview";
import { formatDateTime, formatDate } from "@/lib/datetime";
import { invoiceNumberMatches } from "@/lib/invoiceNumber";
import { Button, Input, Modal, Select } from "@/components/ui";

// Choosing the thing to pin (Session 22-B).
//
// One component for all three reference kinds, because the shape of the problem
// is the same: search somewhere, pick one row, hand back an id AND the label to
// snapshot. The label leaves with the pick and is never resolved again (D133).
//
// Note what this does NOT do: it never invents a search endpoint. Each type
// reads the module's own list route, so a user without that module gets the
// module's own refusal here rather than a private index built for this picker.
// Where the route has no `search` parameter (invoices, bookings, tasks), the
// filtering happens on the fetched page — a picker is not the place to add a
// query parameter to somebody else's module.

export interface PickedEntity {
  entityType: string;
  entityId: number;
  label: string;
}

const ENTITY_TYPES: { value: ResourceEntityType; label: string }[] = [
  { value: "booking", label: "Booking" },
  { value: "invoice", label: "Invoice" },
  { value: "incoming_invoice", label: "Supplier bill" },
  { value: "person", label: "Contact" },
  { value: "company", label: "Company" },
  { value: "property", label: "Property" },
  { value: "project", label: "Project" },
  { value: "task", label: "Task" },
];

interface Row {
  id: number;
  label: string;
  hint?: string;
}

/** Turn a module's row into the two strings this picker needs. Kept in one
 *  place so the label that is STORED and the label that is SHOWN while picking
 *  can never drift apart. */
async function loadRows(type: ResourceEntityType, search: string): Promise<Row[]> {
  const needle = search.trim().toLowerCase();
  const matches = (text: string) => needle === "" || text.toLowerCase().includes(needle);

  switch (type) {
    case "person": {
      const { data } = await api.get<Person[]>("/persons", {
        params: { search: search || undefined },
      });
      return data.map((p) => ({
        id: p.id,
        label: `${p.first_name} ${p.last_name}`.trim(),
        hint: p.primary_email ?? undefined,
      }));
    }
    case "company": {
      const { data } = await api.get<Company[]>("/companies", {
        params: { search: search || undefined },
      });
      return data.map((c) => ({ id: c.id, label: c.name, hint: c.industry ?? undefined }));
    }
    case "property": {
      const { data } = await api.get<Property[]>("/properties", {
        params: { search: search || undefined },
      });
      return data.map((p) => ({ id: p.id, label: p.name, hint: p.address ?? undefined }));
    }
    case "project": {
      const { data } = await api.get<Project[]>("/projects");
      return data
        .filter((p) => matches(p.name))
        .map((p) => ({ id: p.id, label: p.name, hint: `${p.open_task_count} open` }));
    }
    case "invoice": {
      const { data } = await api.get<Invoice[]>("/invoices", { params: { tenant: "all" } });
      return data
        .filter((i) => matches(`${i.invoice_number} ${i.recipient_name}`) || invoiceNumberMatches(i.invoice_number, needle))
        .map((i) => ({
          id: i.id,
          label: `${i.invoice_number} · ${i.recipient_name}`,
          hint: i.status,
        }));
    }
    case "incoming_invoice": {
      // `tenant: "all"` like the outgoing one above: Streams spans both
      // companies, so a picker scoped to the active one would hide half the
      // bills without saying so.
      const { data } = await api.get<IncomingInvoice[]>("/incoming-invoices", {
        params: { tenant: "all" },
      });
      return data
        .filter((i) => matches(`${i.counterparty_name} ${i.external_ref ?? ""}`))
        .map((i) => ({
          id: i.id,
          label: `${i.counterparty_name} · ${i.currency} ${i.amount}`,
          hint: i.status,
        }));
    }
    case "booking": {
      const { data } = await api.get<Booking[]>("/bookings");
      return data
        .filter((b) => matches(`${b.guest_name ?? ""} ${b.property_name ?? ""}`))
        .map((b) => ({
          id: b.id,
          label: `${b.guest_name ?? "(no guest name)"} · ${b.property_name ?? "property"}`,
          hint: `${formatDate(b.check_in)} to ${formatDate(b.check_out)}`,
        }));
    }
    case "task": {
      const { data } = await api.get<Task[]>("/tasks");
      return data
        .filter((t) => matches(t.title))
        .map((t) => ({
          id: t.id,
          label: t.title,
          // Pinning a PRIVATE task is allowed — but only its owner can do it,
          // and it publishes the title to everyone in the channel (D147,
          // settled 24-PRE-2: pinning is sharing, same as D148 for knowledge
          // files). Said here, before the click, rather than discovered
          // afterwards by the one person who cannot undo having shared it.
          hint:
            t.visibility === "private"
              ? "private — pinning shows the title to the whole channel"
              : t.project_name ?? undefined,
        }));
    }
    default:
      return [];
  }
}

function ResultList({
  rows,
  loading,
  error,
  onPick,
}: {
  rows: Row[];
  loading: boolean;
  error: string | null;
  onPick: (row: Row) => void;
}) {
  if (error) return <p className="text-sm text-red-600 py-2">{error}</p>;
  if (loading) return <p className="text-sm text-gray-400 py-2">Searching…</p>;
  if (rows.length === 0) return <p className="text-sm text-gray-400 py-2">Nothing found.</p>;
  return (
    <ul className="max-h-64 overflow-y-auto divide-y divide-border border border-border rounded-lg">
      {rows.slice(0, 30).map((row) => (
        <li key={row.id}>
          <button
            type="button"
            onClick={() => onPick(row)}
            className="w-full max-md:min-h-[44px] text-left px-3 py-2 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
          >
            <span className="block text-sm text-gray-900 truncate">{row.label}</span>
            {row.hint && <span className="block text-xs text-gray-400 truncate">{row.hint}</span>}
          </button>
        </li>
      ))}
    </ul>
  );
}

/** Pick an ERP row. */
export function EntitySearch({ onPick }: { onPick: (picked: PickedEntity) => void }) {
  const [type, setType] = useState<ResourceEntityType>("booking");
  const [search, setSearch] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);
    const timer = window.setTimeout(() => {
      loadRows(type, search)
        .then((result) => {
          if (!cancelled) {
            setRows(result);
            setLoading(false);
          }
        })
        .catch((err: { response?: { status?: number } }) => {
          if (cancelled) return;
          setRows([]);
          setLoading(false);
          setError(
            err.response?.status === 403
              ? "You do not have access to that module."
              : "That list could not be loaded.",
          );
        });
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [type, search]);

  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        <Select
          fluid
          className="w-40 flex-shrink-0"
          aria-label="What kind of record"
          value={type}
          onChange={(e) => {
            setType(e.target.value as ResourceEntityType);
            setRows([]);
          }}
        >
          {ENTITY_TYPES.map((t) => (
            <option key={t.value} value={t.value}>
              {t.label}
            </option>
          ))}
        </Select>
        <Input
          fluid
          className="flex-1 min-w-0"
          aria-label="Search records"
          placeholder="Search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <ResultList
        rows={rows}
        loading={loading}
        error={error}
        onPick={(row) => onPick({ entityType: type, entityId: row.id, label: row.label })}
      />
    </div>
  );
}

/** Pick a mail. Only shared mailboxes can be pinned (D94/D133) — the backend
 *  refuses a personal one with 403, and this list shows what the caller can see,
 *  so a personal mail is offered and then declined with a clear reason rather
 *  than filtered out silently. */
export function MailSearch({ onPick }: { onPick: (picked: PickedEntity) => void }) {
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState<MailSort>("newest");
  const [rows, setRows] = useState<MailListItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [preview, setPreview] = useState<number | null>(null);

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      api
        .get<InboxResponse>("/mail/inbox", {
          // No `account_key`, so this spans every mailbox the caller may read
          // (D97 semantics), and no folder narrowing beyond the endpoint's own
          // default. The 22-B feedback round asked for the whole archive rather
          // than "what the inbox view happens to be showing"; `limit` is
          // therefore the page size of a search, not a window on recent mail.
          params: { search: search || undefined, sort, limit: 50 },
        })
        .then(({ data }) => {
          if (!cancelled) {
            setRows(data.items ?? []);
            setLoading(false);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setRows([]);
            setLoading(false);
          }
        });
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [search, sort]);

  const mapped = useMemo(
    () =>
      rows.map((mail) => ({
        id: mail.id,
        label: mail.subject || "(no subject)",
        hint: `${mail.from_name ?? mail.from_addr} · ${formatDateTime(mail.received_at, {
          day: "2-digit",
          month: "short",
          year: "numeric",
        })}${mail.attachment_count > 0 ? ` · ${mail.attachment_count} attached` : ""}`,
      })),
    [rows],
  );

  return (
    <div className="space-y-2">
      <div className="flex gap-2">
        <Input
          fluid
          className="flex-1 min-w-0"
          aria-label="Search mail"
          placeholder="Search subject or body, every mailbox"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <Select
          fluid
          className="w-36 flex-shrink-0"
          aria-label="Sort mail"
          value={sort}
          onChange={(e) => setSort(e.target.value as MailSort)}
        >
          <option value="newest">Newest first</option>
          <option value="oldest">Oldest first</option>
          <option value="sender">By sender</option>
          <option value="size">Largest first</option>
        </Select>
      </div>
      {loading ? (
        <p className="text-sm text-gray-400 py-2">Searching…</p>
      ) : mapped.length === 0 ? (
        <p className="text-sm text-gray-400 py-2">Nothing found.</p>
      ) : (
        <ul className="max-h-64 overflow-y-auto divide-y divide-border border border-border rounded-lg">
          {mapped.map((row) => (
            <li key={row.id} className="flex items-start gap-1">
              <button
                type="button"
                onClick={() => onPick({ entityType: "mail", entityId: row.id, label: row.label })}
                className="flex-1 min-w-0 max-md:min-h-[44px] text-left px-3 py-2 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
              >
                <span className="block text-sm text-gray-900 truncate">{row.label}</span>
                <span className="block text-xs text-gray-400 truncate">{row.hint}</span>
              </button>
              <Button
                size="sm"
                variant="ghost"
                className="mt-1.5 mr-1 flex-shrink-0"
                onClick={() => setPreview(row.id)}
                aria-label={`Preview ${row.label}`}
              >
                Preview
              </Button>
            </li>
          ))}
        </ul>
      )}
      {preview !== null && <MailPreview mailId={preview} onClose={() => setPreview(null)} />}
    </div>
  );
}

type MailSort = "newest" | "oldest" | "sender" | "size";

/** Read-only look at a mail before pinning it. Deliberately plain text: the
 *  sanitised HTML body belongs to the mail module's reader, and a second HTML
 *  renderer here would be a second place to get sanitising wrong. */
function MailPreview({ mailId, onClose }: { mailId: number; onClose: () => void }) {
  const [mail, setMail] = useState<MailDetail | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .get<MailDetail>(`/mail/${mailId}`)
      .then(({ data }) => !cancelled && setMail(data))
      .catch(() => !cancelled && setFailed(true));
    return () => {
      cancelled = true;
    };
  }, [mailId]);

  return (
    <Modal title={mail?.subject || "Mail"} onClose={onClose} wide>
      {failed ? (
        <p className="text-sm text-red-600">That mail could not be loaded.</p>
      ) : !mail ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : (
        <div className="space-y-2">
          <p className="text-xs text-gray-500">
            From {mail.from_name ? `${mail.from_name} (${mail.from_addr})` : mail.from_addr}
            {" · "}
            {formatDateTime(mail.received_at)}
          </p>
          {mail.attachments.length > 0 && (
            <p className="text-xs text-gray-500">
              Attachments: {mail.attachments.map((a) => a.filename).join(", ")}
            </p>
          )}
          <pre className="text-sm text-gray-800 whitespace-pre-wrap break-words max-h-80 overflow-y-auto">
            {mail.body_text || "(no plain text body)"}
          </pre>
        </div>
      )}
    </Modal>
  );
}

/** Pick a knowledge-base file. Returns the corpus path, which the backend
 *  checks against the same whitelist the knowledge module serves from.
 *
 *  Every hit carries a PREVIEW button (22-B feedback round: "man soll eine
 *  möglichkeit haben zu sehen, was man pinned … kann nicht evaluieren, ob ich
 *  den richtigen item gefunden habe"). Two files in this corpus can differ only
 *  in a date inside them, and pinning something makes it context for everyone
 *  in the channel plus the assistant — that is a decision worth being able to
 *  check BEFORE it is made, not after. */
export function KbSearch({ onPick }: { onPick: (path: string, label: string) => void }) {
  const [preview, setPreview] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [rows, setRows] = useState<KbSearchHit[]>([]);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (search.trim().length < 2) {
      setRows([]);
      setLoading(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    const timer = window.setTimeout(() => {
      api
        .get<KbSearchHit[]>("/kb/search", { params: { q: search } })
        .then(({ data }) => {
          if (!cancelled) {
            setRows(data);
            setLoading(false);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setRows([]);
            setLoading(false);
          }
        });
    }, 300);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [search]);

  return (
    <div className="space-y-2">
      <Input
        aria-label="Search the knowledge base"
        placeholder="Search the knowledge base"
        value={search}
        onChange={(e) => setSearch(e.target.value)}
      />
      {search.trim().length < 2 ? (
        <p className="text-sm text-gray-400 py-2">Type at least two characters.</p>
      ) : loading ? (
        <p className="text-sm text-gray-400 py-2">Searching…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-gray-400 py-2">Nothing found.</p>
      ) : (
        <ul className="max-h-64 overflow-y-auto divide-y divide-border border border-border rounded-lg">
          {rows.slice(0, 30).map((hit) => (
            <li key={hit.path} className="flex items-start gap-1">
              <button
                type="button"
                onClick={() => onPick(hit.path, hit.title)}
                className="flex-1 min-w-0 max-md:min-h-[44px] text-left px-3 py-2 hover:bg-gray-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
              >
                <span className="block text-sm text-gray-900 truncate">{hit.title}</span>
                <span className="block text-xs text-gray-400 truncate">{hit.path}</span>
                {hit.snippet && (
                  <span className="block text-xs text-gray-500 line-clamp-2 mt-0.5">{hit.snippet}</span>
                )}
              </button>
              <Button
                size="sm"
                variant="ghost"
                className="mt-1.5 mr-1 flex-shrink-0"
                onClick={() => setPreview(hit.path)}
                aria-label={`Preview ${hit.title}`}
              >
                Preview
              </Button>
            </li>
          ))}
        </ul>
      )}
      {preview && (
        <KbFilePreview
          path={preview}
          onClose={() => setPreview(null)}
          onNavigate={setPreview}
        />
      )}
    </div>
  );
}
