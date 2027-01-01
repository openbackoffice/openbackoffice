import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { formatDateTime } from "@/lib/datetime";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import CampaignSection from "@/components/marketing/CampaignSection";
import ActiveCompanySwitcher from "@/components/ActiveCompanySwitcher";
import MarketingNav from "@/components/marketing/MarketingNav";
import type {
  MarketingImportReport,
  MarketingRowNote,
  NewsletterChannel,
  NewsletterIntake,
  NewsletterIntakeOutcome,
  NewsletterSubscriber,
  SubscriberChannel,
  SubscriberLanguage,
  SubscriberStatus,
} from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Field,
  FilePicker,
  FilterSheet,
  Input,
  Modal,
  PageHeader,
  PageState,
  ROW,
  RowList,
  RowText,
  ScrollArea,
  Select,
  Stat,
  Textarea,
  cx,
} from "@/components/ui";

import { useIsMobile } from "@/lib/useIsMobile";

/** Newsletter subscribers and campaigns (Session MK-1, composer MK-2 Teil B).
 *
 *  Two sections on one route rather than a sub-route: `App.tsx` has exactly one
 *  `marketing` path today, and a sub-route would be the first in the module and
 *  needs a reason this does not have.
 *
 *  The composer's own load-bearing rules live in `CampaignSection` below. The
 *  short version: the preview comes from the SERVER through the same function
 *  the send uses, and it renders in a sandboxed iframe because a mail carries
 *  its own `<style>` block.
 *
 *  Two things about the import are load-bearing and are stated on screen rather
 *  than left to be discovered:
 *
 *  1. **Both files are required.** The Brevo contact export has NO blocked
 *     column — the blocked addresses sit unmarked among the others, so importing
 *     the contact file alone would create dead addresses and past unsubscribes
 *     as `active`. The server refuses without the second file; the screen says
 *     so before you get there.
 *  2. **The dry run always runs first.** The "Import for real" button does not
 *     exist until a preview has come back. The SERVER does not enforce that — it
 *     is one endpoint with a flag — so this is the smaller rule, and it is
 *     honest to say so: while one person holds this module, the screen is the
 *     gate.
 */

const STATUS_LABEL: Record<SubscriberStatus, string> = {
  active: "Active",
  unsubscribed: "Unsubscribed",
  bounced: "Bounced",
};

/** ⚠️ This record is the ONLY thing that makes a language change visible to the
 *  compiler, and it was written for that reason rather than for the three
 *  strings in it.
 *
 *  Measured when `both` was added in MK-2 Teil A: `SubscriberLanguage` was
 *  consumed at exactly one place in the entire frontend, nothing was indexed by
 *  it, and no frontend test named this module — so widening the union produced
 *  zero errors and zero red tests while the screen was still wrong in three
 *  places. Every needed change was invisible to `tsc`.
 *
 *  Indexed by the union, the next value (the preference centre brings one) is a
 *  build error instead of a search. The filter options below are generated from
 *  this record for the same reason: an option list typed by hand drifts from the
 *  union silently, and the symptom is a value nobody can filter for. */
const LANGUAGE_LABEL: Record<SubscriberLanguage, string> = {
  de: "German",
  en: "English",
  both: "Both",
};

// `bounced` and `unsubscribed` share a fate but not a cause: one is a technical
// dead end, the other a decision somebody made. Different tones, so the list can
// be read for either question.
const STATUS_TONE: Record<SubscriberStatus, "success" | "neutral" | "danger"> = {
  active: "success",
  unsubscribed: "neutral",
  bounced: "danger",
};

/** The lists this person is on, as chips you can click (MK-5).
 *
 *  ⚠️ **The tile showed the language and nothing else until this**, which is how
 *  a stored answer got reported as a lost one. the operator, 2026-09-09, reading his
 *  own row after answering the preference page: *"auf der subscriber-seite sehe
 *  ich bei mir selber, dass nur noch die sprache steht. aber ich habe beide
 *  häkchen gelassen bei welchen newsletter."* Both ticks were in the database —
 *  measured on production, `Friends & Family` and `Magazine` both `subscribed`.
 *  The screen simply never asked.
 *
 *  ⚠️ **Clickable, and that is what makes the internal test list usable at all.**
 *  It is the only place a channel membership can be set by hand, which is the
 *  whole reason MK-5 added `channel_keys` to the PATCH: the operator’s five addresses
 *  have to get onto the rehearsal list somehow, and the public preference page
 *  deliberately does not offer it.
 *
 *  No confirmation dialog: the action is one click to undo, the toast names what
 *  happened, and a modal in front of a toggle on a grid of 98 tiles would cost
 *  more than the mistake does. */
function ChannelChips({ sub }: { sub: NewsletterSubscriber }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState<string | null>(null);

  async function toggle(channel: SubscriberChannel) {
    if (busy) return;
    setBusy(channel.key);
    // The FULL wanted set, not a delta: `channel_keys` replaces the memberships
    // through the same `apply_channel_choice` the public page uses, where an
    // absent key means "unsubscribed" rather than "unchanged". Sending only the
    // toggled one would silently clear every other list.
    const wanted = sub.channels
      .filter((c) => (c.key === channel.key ? !c.subscribed : c.subscribed))
      .map((c) => c.key);
    try {
      await api.patch(`/marketing/subscribers/${sub.id}`, { channel_keys: wanted });
      await queryClient.invalidateQueries({ queryKey: ["marketing-subscribers"] });
      toast(
        channel.subscribed
          ? `${sub.email} taken off ${channel.name}.`
          : `${sub.email} added to ${channel.name}.`,
        "success",
      );
    } catch {
      toast("That list could not be changed.", "error");
    } finally {
      setBusy(null);
    }
  }

  if (sub.channels.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center gap-1">
      {sub.channels.map((channel) => (
        <button
          key={channel.key}
          type="button"
          disabled={busy !== null}
          onClick={() => void toggle(channel)}
          aria-pressed={channel.subscribed}
          title={
            channel.is_public
              ? `${channel.name} — click to ${channel.subscribed ? "remove" : "add"}`
              : `${channel.name} — our own rehearsal list, never offered to subscribers`
          }
          className={cx(
            "rounded px-1.5 py-0.5 text-xs transition-colors disabled:opacity-50",
            // ⚠️ `accent-50` / `accent-200`, NOT `accent-tint` /
            // `accent-tint-border`. The tokens carry those names, but
            // `tailwind.config.ts` exposes them under the numbered steps — so
            // `bg-accent-tint` is a class that does not exist and emits nothing.
            // Measured in the browser: the chip came back
            // `background: rgba(0,0,0,0)` with the default grey border, which
            // made "subscribed" and "not subscribed" differ by text colour
            // alone. Exactly the `prose-sm` failure this same session fixed
            // three files over, found the same way and only that way.
            channel.subscribed
              ? "bg-accent-50 text-gray-900 border border-accent-200"
              : "bg-card-raised text-gray-400 border border-border",
          )}
        >
          {/* The non-public list is marked rather than merely present: among two
              lists a subscriber chose, a third one they never saw would read as
              a third choice of theirs. */}
          {channel.is_public ? channel.name : `${channel.name} (ours)`}
        </button>
      ))}
    </div>
  );
}

function errorDetail(error: unknown): string | null {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : null;
}

/** The channels a NEW subscriber can be put on: one entry per key, the way the
 *  list filter offers them (the same key exists once per company). Public ones
 *  start ticked, which is what a hand-entered subscriber got before NL-WEB-1. */
function channelChoices(all: NewsletterChannel[]): SubscriberChannel[] {
  const byKey = new Map<string, SubscriberChannel>();
  for (const c of all) {
    if (byKey.has(c.key)) continue;
    byKey.set(c.key, { key: c.key, name: c.name, subscribed: c.is_public, is_public: c.is_public });
  }
  return [...byKey.values()];
}

/** Add or edit one subscriber by hand (NL-WEB-1). the operator, 2026-10-14: *"dort
 *  habe ich nur die Liste, kann weder hinzufügen noch editieren."* The API
 *  could do both since MK-1; this is the missing form.
 *
 *  ⚠️ **No company field, on purpose.** the operator: *"immer tenant B, tenant A macht kein
 *  marketing"*. The server files a new subscriber under the marketing company
 *  (the installation's `brevo_tenant_key`), whatever company the header shows.
 *
 *  ⚠️ **Lists only apply to an active subscriber.** The PATCH refuses
 *  `channel_keys` for anybody unsubscribed or bounced (MK-5), so the boxes are
 *  locked while the status says so, and setting someone back to active with
 *  boxes ticked is the one request that does both. */
function SubscriberModal({
  sub,
  newChannels,
  onClose,
}: {
  sub?: NewsletterSubscriber;
  newChannels: SubscriberChannel[];
  onClose: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const editing = Boolean(sub);
  const [email, setEmail] = useState(sub?.email ?? "");
  const [firstName, setFirstName] = useState(sub?.first_name ?? "");
  const [lastName, setLastName] = useState(sub?.last_name ?? "");
  // "" = leave it as it is (edit) / not stated (new): a POST without a language
  // is ('both','unknown'), somebody nobody has asked yet.
  const [language, setLanguage] = useState<"" | SubscriberLanguage>(
    sub && sub.language_source !== "unknown" ? sub.language : "",
  );
  const [status, setStatus] = useState<SubscriberStatus>(sub?.status ?? "active");
  const [channels, setChannels] = useState<SubscriberChannel[]>(sub?.channels ?? newChannels);
  const [consentAt, setConsentAt] = useState("");
  const [notes, setNotes] = useState(sub?.notes ?? "");
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const channelsChanged =
    !sub || channels.some((c, i) => c.subscribed !== sub.channels[i]?.subscribed);
  const listsLocked = status !== "active";

  async function save() {
    if (!email.trim()) {
      toast("An e-mail address is needed.", "error");
      return;
    }
    setBusy(true);
    const wanted = channels.filter((c) => c.subscribed).map((c) => c.key);
    try {
      if (sub) {
        const body: Record<string, unknown> = {
          email: email.trim(),
          first_name: firstName.trim() || null,
          last_name: lastName.trim() || null,
          notes: notes.trim() || null,
        };
        if (language) body.language = language;
        if (status !== sub.status) body.status = status;
        // Only sent when it means something: a list change, or reactivating
        // (which would otherwise restore the public lists, not these ones).
        if (!listsLocked && (channelsChanged || status !== sub.status)) body.channel_keys = wanted;
        await api.patch(`/marketing/subscribers/${sub.id}`, body);
        toast(`${email.trim()} saved.`, "success");
      } else {
        const body: Record<string, unknown> = {
          email: email.trim(),
          first_name: firstName.trim() || null,
          last_name: lastName.trim() || null,
          notes: notes.trim() || null,
          channel_keys: wanted,
        };
        if (language) body.language = language;
        if (consentAt) body.consent_at = `${consentAt}T00:00:00`;
        await api.post("/marketing/subscribers", body);
        toast(`${email.trim()} added.`, "success");
      }
      await queryClient.invalidateQueries({ queryKey: ["marketing-subscribers"] });
      await queryClient.invalidateQueries({ queryKey: ["marketing-channels"] });
      onClose();
    } catch (error) {
      toast(errorDetail(error) ?? "The subscriber could not be saved.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!sub) return;
    setBusy(true);
    try {
      await api.delete(`/marketing/subscribers/${sub.id}`);
      await queryClient.invalidateQueries({ queryKey: ["marketing-subscribers"] });
      toast(`${sub.email} deleted.`, "success");
      onClose();
    } catch (error) {
      toast(errorDetail(error) ?? "The subscriber could not be deleted.", "error");
      setBusy(false);
    }
  }

  return (
    <Modal
      onClose={onClose}
      title={editing ? "Edit subscriber" : "Add subscriber"}
      dismissOnBackdrop={false}
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-2">
          <div>
            {sub &&
              (confirmDelete ? (
                <Button variant="danger" onClick={() => void remove()} disabled={busy}>
                  Delete for good
                </Button>
              ) : (
                <Button variant="ghost" onClick={() => setConfirmDelete(true)} disabled={busy}>
                  Delete…
                </Button>
              ))}
          </div>
          <div className="flex gap-2">
            <Button variant="ghost" onClick={onClose} disabled={busy}>
              Cancel
            </Button>
            <Button variant="primary" onClick={() => void save()} disabled={busy}>
              {editing ? "Save" : "Add subscriber"}
            </Button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        {confirmDelete && (
          <p className="rounded border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-700">
            Deleting erases the address and its history. To stop sending, set the
            status to Unsubscribed instead; that keeps the record that we may not
            write to them.
          </p>
        )}
        <Field label="E-mail">
          <Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoFocus />
        </Field>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="First name">
            <Input value={firstName} onChange={(e) => setFirstName(e.target.value)} />
          </Field>
          <Field label="Last name">
            <Input value={lastName} onChange={(e) => setLastName(e.target.value)} />
          </Field>
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label="Language"
            hint={language ? undefined : "Not chosen: they get both languages until they pick one."}
          >
            <Select
              value={language}
              onChange={(e) => setLanguage(e.target.value as "" | SubscriberLanguage)}
            >
              <option value="">{sub && sub.language_source !== "unknown" ? "Unchanged" : "Not chosen"}</option>
              {Object.entries(LANGUAGE_LABEL).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          {editing ? (
            <Field label="Status">
              <Select value={status} onChange={(e) => setStatus(e.target.value as SubscriberStatus)}>
                {Object.entries(STATUS_LABEL).map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </Select>
            </Field>
          ) : (
            <Field label="Consent given on" hint="Optional. The day they agreed, if you know it.">
              <Input type="date" value={consentAt} onChange={(e) => setConsentAt(e.target.value)} />
            </Field>
          )}
        </div>
        <Field
          label="Lists"
          hint={
            listsLocked
              ? "Lists only apply to an active subscriber. Set the status to Active to choose them."
              : undefined
          }
        >
          <div className="flex flex-wrap gap-x-4">
            {channels.map((c) => (
              <label
                key={c.key}
                className={cx(
                  "inline-flex min-h-9 cursor-pointer select-none items-center gap-1.5 text-sm text-gray-700",
                  listsLocked && "cursor-not-allowed opacity-50",
                )}
              >
                <input
                  type="checkbox"
                  checked={c.subscribed}
                  disabled={listsLocked}
                  onChange={() =>
                    setChannels((all) =>
                      all.map((x) => (x.key === c.key ? { ...x, subscribed: !x.subscribed } : x)),
                    )
                  }
                  className="h-4 w-4 rounded border-border-strong text-accent-fill focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                />
                <span>{c.is_public ? c.name : `${c.name} (ours)`}</span>
              </label>
            ))}
          </div>
        </Field>
        <Field label="Notes">
          <Textarea rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
        </Field>
      </div>
    </Modal>
  );
}

const INTAKE_OUTCOME_LABEL: Record<NewsletterIntakeOutcome, string> = {
  created: "New subscriber",
  subscribed: "Added to Magazine",
  reactivated: "Subscribed again",
  updated: "Details filled in",
  unchanged: "Already subscribed",
};

function intakeTitle(row: NewsletterIntake): string {
  if (row.kind === "bounce") return `Bounce: ${row.email ?? "unknown address"}`;
  if (row.kind === "other") return row.subject || "(no subject)";
  const who = [row.name, row.email].filter(Boolean).join(", ");
  if (row.status === "unreadable") return `Sign-up could not be read${who ? `: ${who}` : ""}`;
  return who || "Sign-up";
}

function intakeNote(row: NewsletterIntake): string {
  if (row.kind === "signup") {
    if (row.status === "unreadable") return row.error ?? "The mail did not parse.";
    if (row.status === "test") return "Website test, not taken over";
    if (row.status === "dismissed") return "Dismissed";
    // tenant B-WEB-1: a sign-up on the company site (`site` set) lands on Friends &
    // Family and gets the welcome mail; the guest website's lands on Magazine.
    const label =
      row.outcome === "subscribed" && row.site
        ? "Added to Friends & Family"
        : row.outcome ? INTAKE_OUTCOME_LABEL[row.outcome] : "";
    return row.site ? `${label} · from ${row.site}` : label;
  }
  if (row.kind === "bounce") {
    // A delay warning is dismissed by the server and says why (NL-WEB-1b).
    if (row.status === "dismissed") return row.error ?? "Dismissed";
    if (!row.needs_action) return "Settled: the subscriber is no longer active";
    return row.subscriber_id
      ? "Came back undelivered. If the address is gone for good, set the subscriber to Bounced."
      : "Names no subscriber we know. Open the mail and decide.";
  }
  return row.status === "dismissed" ? "Dismissed" : "Arrived in the newsletter mailbox";
}

/** What arrived from the website and in the newsletter mailbox (NL-WEB-1).
 *
 *  The newsletter mailbox is hidden from the Mail module, so this list is the
 *  only place its mail is seen. Open rows first: an unreadable sign-up, a bounce
 *  whose subscriber is still active, anything else that arrived there. They are
 *  the needs-you cases of the bell and the alert mail, and they settle here. */
function IntakeSection({ open, onShowSubscriber }: { open: boolean; onShowSubscriber: (email: string) => void }) {
  const toast = useToast();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [showRecent, setShowRecent] = useState(false);
  const { data: rows = [] } = useQuery<NewsletterIntake[]>({
    queryKey: ["marketing-intake"],
    queryFn: () => api.get("/marketing/intake").then((r) => r.data),
  });
  const pending = rows.filter((r) => r.needs_action);
  const recent = rows.filter((r) => !r.needs_action);
  // Reading this list runs the ingest on the server, so a sign-up may have
  // become a subscriber after the list below was loaded. Refresh it whenever
  // the newest applied sign-up changes, never on every render.
  const newestDone = rows.find((r) => r.kind === "signup" && r.status === "done")?.id ?? null;
  useEffect(() => {
    if (newestDone !== null) void queryClient.invalidateQueries({ queryKey: ["marketing-subscribers"] });
  }, [newestDone, queryClient]);
  if (!open && rows.length === 0) return null;

  async function dismiss(row: NewsletterIntake) {
    try {
      await api.post(`/marketing/intake/${row.id}/dismiss`);
      await queryClient.invalidateQueries({ queryKey: ["marketing-intake"] });
      toast("Dismissed.", "success");
    } catch (error) {
      toast(errorDetail(error) ?? "That could not be dismissed.", "error");
    }
  }

  function line(row: NewsletterIntake) {
    const when = row.submitted_at ?? row.created_at;
    return (
      <li key={row.id} className="flex flex-wrap items-start justify-between gap-2 py-2">
        <div className="min-w-0">
          <p className="truncate text-sm text-gray-900" title={intakeTitle(row)}>
            {intakeTitle(row)}
          </p>
          <p className="text-xs text-gray-500">
            {formatDateTime(when)} · {intakeNote(row)}
          </p>
        </div>
        <div className="flex flex-wrap gap-1 max-md:gap-2">
          {row.mail_id && (
            <Button variant="ghost" size="sm" onClick={() => navigate(`/mail?mail=${row.mail_id}`)}>
              Open mail
            </Button>
          )}
          {row.subscriber_id && row.email && (
            <Button variant="ghost" size="sm" onClick={() => onShowSubscriber(row.email as string)}>
              Show subscriber
            </Button>
          )}
          {row.needs_action && (
            <Button variant="secondary" size="sm" onClick={() => void dismiss(row)}>
              Dismiss
            </Button>
          )}
        </div>
      </li>
    );
  }

  return (
    <Card>
      <CardHeader
        title="From the website"
        subtitle={
          pending.length
            ? `${pending.length} waiting for you`
            : "Sign-ups from the newsletter form, and mail in the newsletter mailbox."
        }
      />
      <CardBody className="space-y-2">
        {pending.length > 0 ? (
          <ul className="divide-y divide-border">{pending.map(line)}</ul>
        ) : (
          <p className="text-sm text-gray-500">Nothing waiting.</p>
        )}
        {recent.length > 0 && (
          <div>
            <Button variant="ghost" onClick={() => setShowRecent((v) => !v)}>
              {showRecent ? "Hide recent" : `Recent (${recent.length})`}
            </Button>
            {showRecent && <ul className="divide-y divide-border">{recent.map(line)}</ul>}
          </div>
        )}
      </CardBody>
    </Card>
  );
}

function SubscriberTile({ sub, onEdit }: { sub: NewsletterSubscriber; onEdit: () => void }) {
  const name = [sub.first_name, sub.last_name].filter(Boolean).join(" ");
  return (
    <Card>
      <CardBody className="space-y-2">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0">
            {name ? (
              <p className="truncate text-sm font-medium text-gray-900">{name}</p>
            ) : (
              // 57 of 96 rows have no name at all. An empty line where a name
              // would be reads as a loading state, so the gap is named.
              <p className="truncate text-sm text-gray-400">No name</p>
            )}
            <p className="truncate text-xs text-gray-400" title={sub.email}>
              {sub.email}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <Badge tone={STATUS_TONE[sub.status]}>{STATUS_LABEL[sub.status]}</Badge>
            <Button variant="ghost" size="sm" onClick={onEdit} aria-label={`Edit ${sub.email}`}>
              Edit
            </Button>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 text-xs text-gray-400">
          {/* The label, not the raw value. Without it the commonest row on this
              screen would read "BOTH". */}
          <span>{LANGUAGE_LABEL[sub.language]}</span>
          {/* DECIDED, not inherited (MK-2 Teil A): the badge keeps its negative
              list, so it shows for 'unknown' and 'detected' and stays away from
              'manual' and 'imported'. That is still the right split, but for a
              changed reason — 91 of 96 rows no longer "default to English",
              they carry `both` and get the bilingual mail, so there is nothing
              left to correct. What the badge now marks is the open QUESTION:
              ('both','unknown') is somebody nobody has asked, ('both','manual')
              is somebody who chose both and needs no asking. Two rows that look
              identical in the language column and are not the same fact.

              The wording moved with the meaning. "language unknown" was true of
              a row that had no language; it is false of a row whose language is
              `both` by decision. */}
          {sub.language_source !== "manual" && sub.language_source !== "imported" && (
            <span className="rounded bg-card-raised px-1.5 py-0.5">
              {sub.language_source === "unknown"
                ? "not chosen"
                : `language ${sub.language_source}`}
            </span>
          )}
          {sub.person_name && (
            <span className="truncate">
              {sub.person_name}
              {sub.person_is_archived ? " (archived contact)" : ""}
            </span>
          )}
        </div>
        <ChannelChips sub={sub} />
      </CardBody>
    </Card>
  );
}

function NoteList({ title, notes }: { title: string; notes: MarketingRowNote[] }) {
  if (notes.length === 0) return null;
  return (
    <div className="space-y-1">
      <p className="text-xs font-medium text-gray-700">
        {title} ({notes.length})
      </p>
      <ScrollArea className="max-h-40">
        <ul className="space-y-1 text-xs text-gray-400">
          {notes.map((note) => (
            <li key={`${note.line_number}-${note.email}`}>
              <span className="text-gray-500">Line {note.line_number}</span>{" "}
              {note.email} — {note.detail}
            </li>
          ))}
        </ul>
      </ScrollArea>
    </div>
  );
}

function Counts({ label, values }: { label: string; values: Record<string, number> }) {
  const entries = Object.entries(values);
  if (entries.length === 0) return null;
  return (
    <p className="text-xs text-gray-400">
      <span className="text-gray-700">{label}:</span>{" "}
      {entries.map(([key, value]) => `${key} ${value}`).join(" · ")}
    </p>
  );
}

function ImportReport({ report }: { report: MarketingImportReport }) {
  const balanced = report.category_total === report.data_rows;
  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <Stat size="xs" label="Rows in file" value={String(report.data_rows)} />
        <Stat
          size="xs"
          label="Created"
          value={
            report.created_blocked > 0
              ? `${report.created} (${report.created_blocked} blocked)`
              : String(report.created)
          }
        />
        <Stat size="xs" label="Unchanged" value={String(report.unchanged)} />
        <Stat
          size="xs"
          label="Unsubscribes applied"
          value={String(report.unsubscribe_applied)}
        />
        <Stat
          size="xs"
          label="Differing, not changed"
          value={String(report.differing_not_changed)}
        />
        <Stat size="xs" label="Rejected" value={String(report.rejected)} />
      </div>

      {/* The invariant, on screen. What does not add up is a counting bug, and
          a report that hides it is worse than one that never counted. */}
      <p className={cx("text-xs", balanced ? "text-gray-400" : "text-red-700")}>
        {balanced
          ? `The six categories add up to all ${report.data_rows} rows.`
          : `The categories add up to ${report.category_total}, not ${report.data_rows}. This is a counting error, not a data problem.`}
      </p>

      <div className="space-y-1 border-t border-border pt-3">
        <Counts label="Language" values={report.language_by_value} />
        <Counts label="Language source" values={report.language_by_source} />
        <Counts label="Status after the run" values={report.status_after} />
        <p className="text-xs text-gray-400">
          <span className="text-gray-700">Consent:</span> {report.consent_at_set} with a
          date
          {report.consent_source_without_date > 0 && (
            <>
              {" · "}
              {report.consent_source_without_date} with a source but no date
            </>
          )}
        </p>
        <p className="text-xs text-gray-400">
          <span className="text-gray-700">Without a first name:</span>{" "}
          {report.without_first_name}
        </p>
      </div>

      <NoteList title="Rejected rows" notes={report.rejected_rows} />
      <NoteList title="Duplicated inside the file" notes={report.duplicate_rows} />
      <NoteList title="Differing, left as they are" notes={report.differing_rows} />
      {/* Renamed in MK-2 Teil A, and the rename is the point. The import still
          fills this list for every row with `language_source='unknown'`, i.e.
          for 91 of 96 — but "Check the language" claimed a job that no longer
          exists: those rows are `both`, they get the bilingual mail, and nobody
          has to do anything about them. The list is still worth showing, as the
          answer to "whom have we never asked", which is what the preference
          centre will work through. */}
      <NoteList
        title="No language chosen (receives both)"
        notes={report.language_to_check}
      />

      {report.blocklist_not_in_file.length > 0 && (
        <p className="text-xs text-gray-400">
          <span className="text-gray-700">
            On the blocklist but not in the contact file ({report.blocklist_not_in_file.length}
            ):
          </span>{" "}
          {report.blocklist_not_in_file.join(", ")}
        </p>
      )}
      {report.blocklist_warnings.map((warning) => (
        <p key={warning} className="text-xs text-amber-700">
          {warning}
        </p>
      ))}

      <p className="text-xs text-gray-400">
        File checksum {report.file_sha256.slice(0, 12)}… · blocklist{" "}
        {report.blocklist_sha256.slice(0, 12)}…
        {report.import_batch_id && <> · batch {report.import_batch_id}</>}
      </p>
    </div>
  );
}

function ImportModal({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [contacts, setContacts] = useState<File | null>(null);
  const [blocklist, setBlocklist] = useState<File | null>(null);
  const [report, setReport] = useState<MarketingImportReport | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(dryRun: boolean) {
    if (!contacts || !blocklist) return;
    setBusy(true);
    try {
      const body = new FormData();
      body.append("file", contacts);
      body.append("blocklist", blocklist);
      const response = await api.post<MarketingImportReport>(
        `/marketing/subscribers/import?dry_run=${dryRun ? "true" : "false"}`,
        body,
      );
      setReport(response.data);
      if (!dryRun) {
        await queryClient.invalidateQueries({ queryKey: ["marketing-subscribers"] });
        toast(
          `Imported: ${response.data.created} added, ${response.data.unsubscribe_applied} unsubscribed.`,
          "success",
        );
      }
    } catch (error) {
      // The server's own wording wherever it has one: this endpoint refuses for
      // reasons a generic message would hide ("column EMAIL not found",
      // "too many rows"), and each of them tells the person what to fix.
      const detail = (error as { response?: { data?: { detail?: string } } })?.response
        ?.data?.detail;
      toast(detail ?? "The import could not be run.", "error");
    } finally {
      setBusy(false);
    }
  }

  // A fresh preview is required after ANY change of file, so the second button
  // can never apply a report that belongs to a different upload.
  function pickContacts(file: File | null) {
    setContacts(file);
    setReport(null);
  }
  function pickBlocklist(file: File | null) {
    setBlocklist(file);
    setReport(null);
  }

  const ready = Boolean(contacts && blocklist);
  const applied = report !== null && !report.dry_run;

  return (
    <Modal onClose={onClose} title="Import subscribers from Brevo" wide>
      <div className="space-y-4">
        <Field label="Contact export" hint="The full contact list, semicolon-separated.">
          <FilePicker file={contacts} onChange={pickContacts} accept=".csv,text/csv" />
        </Field>
        <Field
          label="Blocklist export"
          hint="Required. The contact export carries no blocked or bounced column, so without this file every blocked address would be imported as active."
        >
          <FilePicker file={blocklist} onChange={pickBlocklist} accept=".csv,text/csv" />
        </Field>

        {report && (
          <Card>
            <CardHeader
              title={report.dry_run ? "Preview" : "Imported"}
              subtitle={
                report.dry_run
                  ? "Nothing has been written yet."
                  : "These rows are now in the database."
              }
            />
            <CardBody>
              <ImportReport report={report} />
            </CardBody>
          </Card>
        )}

        <div className="flex flex-wrap justify-end gap-2">
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            {applied ? "Close" : "Cancel"}
          </Button>
          {!applied && (
            <Button variant="secondary" onClick={() => run(true)} disabled={!ready || busy}>
              {report ? "Preview again" : "Preview"}
            </Button>
          )}
          {/* Only reachable once a preview exists. */}
          {report?.dry_run && (
            <Button onClick={() => run(false)} disabled={busy}>
              Import for real
            </Button>
          )}
        </div>
      </div>
    </Modal>
  );
}

export default function MarketingPage() {
  // Filters live in the URL, not in React state (UI rule): a filtered list has
  // to survive a reload and come back on Browser-Back.
  const [params, setParams] = useSearchParams();
  const search = params.get("search") ?? "";
  const language = params.get("language") ?? "";
  const status = params.get("status") ?? "";
  const channel = params.get("channel") ?? "";
  // `?intake=1` is where the bell and the needs-you mail send you (NL-WEB-1).
  const intakeOpen = params.get("intake") === "1";
  const isMobile = useIsMobile();
  const [importing, setImporting] = useState(false);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<NewsletterSubscriber | null>(null);

  function setParam(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  }

  const query = useMemo(() => {
    const q = new URLSearchParams();
    if (search) q.set("search", search);
    if (language) q.set("language", language);
    if (status) q.set("status", status);
    if (channel) q.set("channel", channel);
    return q.toString();
  }, [search, language, status, channel]);

  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["marketing-subscribers", query],
    queryFn: () =>
      api
        .get<NewsletterSubscriber[]>(`/marketing/subscribers${query ? `?${query}` : ""}`)
        .then((r) => r.data),
    // ⚠️ **Ohne das verliert das Suchfeld nach JEDEM Buchstaben den Fokus**
    // (the operator, 2026-09-10). Der Query-Key enthält `query` und damit den
    // Suchstring, also entsteht pro Tastendruck ein NEUER Key, für den noch
    // keine Daten im Cache liegen. In react-query v5 heisst das `isLoading ===
    // true`, und der Früh-Return weiter unten tauscht daraufhin die GANZE Seite
    // gegen <PageState state="loading"> — samt des Eingabefelds, in das gerade
    // getippt wird. Der Fokus geht nicht verloren, weil etwas ihn stiehlt,
    // sondern weil das Feld aufhört zu existieren.
    //
    // Die vorherigen Zeilen stehen zu lassen hält `data` definiert, damit
    // greift der Früh-Return nur noch beim allerersten Laden. Gleiche
    // Schreibweise wie InvoiceDetailPage.tsx:384.
    placeholderData: (previous) => previous,
  });

  // Für den Gruppen-Filter (the operator, 2026-09-10: „wollte nach Gruppe filtern und
  // merke, dass diese Funktion noch fehlt"). Der Endpunkt konnte `?channel=`
  // schon seit MK-4 — es fehlte allein das Bedienelement.
  //
  // ⚠️ **Nach SCHLÜSSEL, nicht nach id.** `GET /channels` antwortet für alle
  // Firmen, die der Aufrufer hält, und derselbe Schlüssel existiert je Firma
  // einmal (`default` liegt heute als id 1 UND als id 2 vor). Das Backend
  // filtert deshalb bewusst über ALLE Kanäle mit diesem Schlüssel; eine Liste
  // nach id böte „Friends & Family" zweimal an, und jede Wahl fände nur die
  // Hälfte.
  const { data: allChannels = [] } = useQuery<NewsletterChannel[]>({
    queryKey: ["marketing-channels"],
    queryFn: () => api.get("/marketing/channels").then((r) => r.data),
  });
  const channelOptions = useMemo(() => {
    const byKey = new Map<string, string>();
    // Auch die nicht öffentlichen: die interne Testgruppe ist genau die, nach
    // der hier gefiltert werden soll.
    for (const c of allChannels) if (!byKey.has(c.key)) byKey.set(c.key, c.name);
    return [...byKey.entries()];
  }, [allChannels]);


  if (isLoading) return <PageState title="Marketing" state="loading" />;
  if (isError) {
    return (
      <PageState
        title="Marketing"
        state="error"
        message="The subscriber list could not be loaded."
        action={<Button onClick={() => refetch()}>Try again</Button>}
      />
    );
  }

  const subscribers = data ?? [];
  const filtered = Boolean(search || language || status || channel);

  return (
    <div className="space-y-4">
      <PageHeader
        title="Marketing"
        scope={<ActiveCompanySwitcher />}
        subtitle={
          subscribers.length === 1
            ? "1 subscriber"
            : `${subscribers.length} subscribers`
        }
        actions={
          // A fragment, so PageHeader's "⋯" can count them on a phone.
          <>
            <Button variant="primary" icon="plus" className="md:order-last" onClick={() => setAdding(true)}>
              Add subscriber
            </Button>
            <Button variant="secondary" onClick={() => setImporting(true)}>
              Import from Brevo
            </Button>
          </>
        }
      />
      {/* SO-1 feedback round: the content catalogue is a SECTION of this module,
          not a sidebar entry of its own. */}
      <MarketingNav />


      <IntakeSection open={intakeOpen} onShowSubscriber={(email) => setParam("search", email)} />

      {/* The composer, above the list: writing a newsletter is what this screen
          is opened for now, and the subscriber list is the reference below it. */}
      <CampaignSection />

      <div className="flex flex-wrap items-center gap-2">
        <Input
          dense
          fluid
          type="search"
          className="w-full md:w-48"
          placeholder="Search name or address"
          value={search}
          onChange={(e) => setParam("search", e.target.value)}
          aria-label="Search subscribers"
        />
        <FilterSheet activeCount={[language, status, channel].filter(Boolean).length}>
          <Select
            dense
            value={language}
            onChange={(e) => setParam("language", e.target.value)}
            aria-label="Filter by language"
          >
            <option value="">All languages</option>
            {/* Generated from LANGUAGE_LABEL, not typed out. A hand-written list
                cannot be filtered for a value the union has and it lacks, and the
                symptom is silent: with `both` missing here, 91 of 96 subscribers
                would simply have no way to be filtered for. */}
            {Object.entries(LANGUAGE_LABEL).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </Select>
          <Select
            dense
            value={status}
            onChange={(e) => setParam("status", e.target.value)}
            aria-label="Filter by status"
          >
            <option value="">All statuses</option>
            <option value="active">Active</option>
            <option value="unsubscribed">Unsubscribed</option>
            <option value="bounced">Bounced</option>
          </Select>
          <Select
            dense
            value={channel}
            onChange={(e) => setParam("channel", e.target.value)}
            aria-label="Filter by list"
          >
            <option value="">All lists</option>
            {channelOptions.map(([key, name]) => (
              <option key={key} value={key}>
                {name}
              </option>
            ))}
          </Select>
        </FilterSheet>
        {filtered && (
          <Button variant="ghost" onClick={() => setParams(new URLSearchParams())}>
            Clear filters
          </Button>
        )}
      </div>

      {subscribers.length === 0 ? (
        <EmptyState
          title={filtered ? "No subscriber matches these filters." : "No subscribers yet."}
          action={
            filtered ? (
              <Button variant="secondary" onClick={() => setParams(new URLSearchParams())}>
                Clear filters
              </Button>
            ) : (
              <Button onClick={() => setImporting(true)}>Import from Brevo</Button>
            )
          }
        />
      ) : isMobile ? (
        <RowList label="Subscribers">
          {subscribers.map((sub) => (
            <li key={sub.id}>
              <button type="button" onClick={() => setEditing(sub)} className={ROW}>
                <RowText
                  title={[sub.first_name, sub.last_name].filter(Boolean).join(" ") || sub.email}
                  sub={[
                    (sub.first_name || sub.last_name) && sub.email,
                    ...sub.channels.filter((c) => c.subscribed).map((c) => c.name),
                    LANGUAGE_LABEL[sub.language],
                  ].filter(Boolean).join(" · ")}
                  subAside={sub.status !== "active" && <Badge tone={STATUS_TONE[sub.status]}>{STATUS_LABEL[sub.status]}</Badge>}
                />
              </button>
            </li>
          ))}
        </RowList>
      ) : (
        // Tiles rather than a table (UI rule). A subscriber is four short facts,
        // and a table of them is mostly empty or repeated columns: 57 of 96 have
        // no name, and 91 of 96 now read "Both" in the language column — the
        // same value 91 times is as poor a column as an empty one. (Before MK-2
        // Teil A this line said those 91 had "no language"; they had one, it was
        // 'en', and it was wrong. The reason for tiles survived the correction.)
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {subscribers.map((sub) => (
            <SubscriberTile key={sub.id} sub={sub} onEdit={() => setEditing(sub)} />
          ))}
        </div>
      )}

      {importing && <ImportModal onClose={() => setImporting(false)} />}
      {adding && (
        <SubscriberModal newChannels={channelChoices(allChannels)} onClose={() => setAdding(false)} />
      )}
      {editing && (
        <SubscriberModal sub={editing} newChannels={[]} onClose={() => setEditing(null)} />
      )}
    </div>
  );
}
