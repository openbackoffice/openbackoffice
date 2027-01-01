import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Company, MailDetail, Person } from "@/lib/types";
import { useToast } from "@/components/Toast";
import Icon from "@/components/Icon";
import { Button, Input, SELECTED, TOUCH_HIT, cx } from "@/components/ui";

// Session 18 / D95 — attaching a mail to a CRM contact, from the mail side.
//
// The endpoint has existed since Session 7 and had no interface at all: links
// only ever appeared through the auto-matcher, which is generous by design (a
// domain fallback attaches a whole company off one address) and had no undo.
// So this component does all four things the operator picked: attach, detach, create
// the contact when it does not exist yet, and show what is attached.

interface Props {
  mail: MailDetail;
}

type Candidate =
  | { kind: "person"; id: number; label: string; sub: string | null }
  | { kind: "company"; id: number; label: string; sub: string | null };

/** Splits "Gill Guest" into first/last for the create-contact shortcut. A
 *  single word becomes the last name — a surname is the half you can file
 *  under, and "Bookings" as a first name with an empty surname would fail the
 *  min_length rule on the other field anyway. */
function splitName(raw: string): { first: string; last: string } {
  const parts = raw.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return { first: "", last: "" };
  if (parts.length === 1) return { first: parts[0], last: parts[0] };
  return { first: parts.slice(0, -1).join(" "), last: parts[parts.length - 1] };
}

export default function ContactLinks({ mail }: Props) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [term, setTerm] = useState("");
  const [busy, setBusy] = useState(false);

  const { data: persons } = useQuery<Person[]>({
    queryKey: ["mail-link-persons", term],
    queryFn: () => api.get("/persons", { params: { search: term } }).then((r) => r.data),
    enabled: open && term.length >= 2,
  });
  const { data: companies } = useQuery<Company[]>({
    queryKey: ["mail-link-companies", term],
    queryFn: () => api.get("/companies", { params: { search: term } }).then((r) => r.data),
    enabled: open && term.length >= 2,
  });

  const linkedPersonIds = new Set(mail.contact_links.map((l) => l.person_id).filter(Boolean));
  const linkedCompanyIds = new Set(mail.contact_links.map((l) => l.company_id).filter(Boolean));

  const candidates: Candidate[] = [
    ...(persons ?? [])
      .filter((p) => !linkedPersonIds.has(p.id))
      .map((p) => ({
        kind: "person" as const,
        id: p.id,
        label: `${p.first_name} ${p.last_name}`.trim(),
        sub: p.primary_email,
      })),
    ...(companies ?? [])
      .filter((c) => !linkedCompanyIds.has(c.id))
      .map((c) => ({
        kind: "company" as const,
        id: c.id,
        label: c.name,
        sub: c.primary_email,
      })),
  ].slice(0, 8);

  function refresh() {
    queryClient.invalidateQueries({ queryKey: ["mail-detail", mail.id] });
    queryClient.invalidateQueries({ queryKey: ["mail-inbox"] });
    // The contact pages read their mail history through the inbox endpoint.
    queryClient.invalidateQueries({ queryKey: ["contact-mails"] });
  }

  async function attach(candidate: Candidate) {
    setBusy(true);
    try {
      await api.post(`/mail/${mail.id}/link-contact`, {
        [candidate.kind === "person" ? "person_id" : "company_id"]: candidate.id,
      });
      toast(`Attached to ${candidate.label}.`);
      setTerm("");
      setOpen(false);
      refresh();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not attach the contact.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function detach(linkId: number, label: string) {
    setBusy(true);
    try {
      await api.delete(`/mail/${mail.id}/contact-links/${linkId}`);
      toast(`Detached from ${label}.`);
      refresh();
    } catch {
      toast("Could not detach the contact.", "error");
    } finally {
      setBusy(false);
    }
  }

  /** Create the sender as a CRM person and attach in one go — the case that
   *  sent people to /contacts and back before. */
  async function createFromSender() {
    const { first, last } = splitName(mail.from_name || mail.from_addr.split("@")[0]);
    setBusy(true);
    try {
      const { data: person } = await api.post<Person>("/persons", {
        first_name: first,
        last_name: last,
        primary_email: mail.from_addr,
      });
      await api.post(`/mail/${mail.id}/link-contact`, { person_id: person.id });
      toast(`Created ${first} ${last} and attached this mail.`);
      setOpen(false);
      refresh();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not create the contact.", "error");
    } finally {
      setBusy(false);
    }
  }

  const senderAlreadyLinked = mail.contact_links.some(
    (l) => l.match_type === "exact_from" && l.person_id !== null,
  );

  return (
    <div>
      <div className="flex flex-wrap items-center gap-1.5 max-md:gap-2">
        {mail.contact_links.map((l) => {
          const label = l.person_name ?? l.company_name ?? "Unknown";
          return (
            <span
              key={l.id}
              className="inline-flex items-center gap-1 text-xs bg-gray-100 text-gray-700 rounded-full pl-2.5 md:pr-1 md:py-0.5"
              title={`CRM link (${l.match_type})`}
            >
              <Link
                to={l.person_id ? `/contacts/persons/${l.person_id}` : `/contacts/companies/${l.company_id}`}
                className={cx("inline-flex items-center gap-1 hover:underline", TOUCH_HIT)}
              >
                {l.person_id && <Icon name="user" className="h-3.5 w-3.5 text-gray-500" />}
                {label}
              </Link>
              <button
                onClick={() => detach(l.id, label)}
                disabled={busy}
                title="Detach from this contact"
                aria-label={`Detach from ${label}`}
                className={cx(
                  "flex h-6 w-6 items-center justify-center rounded-full text-gray-400 hover:text-gray-900 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                  TOUCH_HIT,
                )}
              >
                <Icon name="close" className="h-3.5 w-3.5" />
              </button>
            </span>
          );
        })}
        <button
          onClick={() => setOpen(!open)}
          className={cx(
            "inline-flex items-center gap-1 h-6 px-2 rounded-full text-xs font-medium",
            "transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
            TOUCH_HIT,
            open ? SELECTED : "text-gray-500 hover:bg-gray-100 hover:text-gray-900",
          )}
        >
          <Icon name="plus" className="h-3.5 w-3.5" />
          Link contact
        </button>
      </div>

      {open && (
        <div className="mt-2 max-w-md space-y-2">
          <Input
            type="text"
            dense
            fluid
            autoFocus
            value={term}
            onChange={(e) => setTerm(e.target.value)}
            placeholder="Search people and companies…"
            className="w-full"
          />
          {term.length >= 2 && (
            <ul className="border border-border rounded-lg bg-card-raised divide-y divide-border overflow-hidden">
              {candidates.length === 0 && (
                <li className="px-3 py-2 text-xs text-gray-400">No matches</li>
              )}
              {candidates.map((c) => (
                <li key={`${c.kind}-${c.id}`}>
                  <button
                    onClick={() => attach(c)}
                    disabled={busy}
                    className="w-full max-md:min-h-[44px] text-left px-3 py-2 text-xs hover:bg-gray-100 disabled:opacity-50"
                  >
                    {c.label}
                    {c.sub && <span className="text-gray-400 ml-1">{c.sub}</span>}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {!senderAlreadyLinked && mail.imap_folder === "INBOX" && (
            <Button size="sm" onClick={createFromSender} disabled={busy}>
              Create "{mail.from_name || mail.from_addr}" as a new contact
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
