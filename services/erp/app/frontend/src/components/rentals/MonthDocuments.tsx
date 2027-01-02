import { Fragment, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { RentalDocument, RentalDocumentMonth } from "@/lib/types";
import { businessDay, formatDate, formatDayShort, formatMonth } from "@/lib/datetime";
import { formatWithSign } from "@/lib/regional";
import { useIsMobile } from "@/lib/useIsMobile";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import TenantBadge from "@/components/TenantBadge";
import {
  Button, EmptyState, FilePicker, ICON_BUTTON, Modal, ROW, RowList, RowText, Sheet, SkeletonList, TEXT_ACTION, cx,
} from "@/components/ui";
import { errorText, MONEY_KEYS } from "@/components/rentals/paymentsShared";

/** RENT-FIN-5: one month's documents, one line each. What to do about a line
 *  is behind it: where to get the document, where it goes, which stays it is
 *  about. Most of them arrive on their own or are recognised when added. */

const STATE: Record<RentalDocument["state"], { label: string; tone: string }> = {
  to_fetch: { label: "To fetch", tone: "text-amber-700" },
  incomplete: { label: "Incomplete", tone: "text-amber-700" },
  filing: { label: "Filing…", tone: "text-gray-500" },
  filed: { label: "Filed", tone: "text-gray-500" },
  failed: { label: "Failed", tone: "text-red-700" },
  done: { label: "Done", tone: "text-gray-500" },
};

/** "Booking.com payout statement, Ridge Cottage": the month stands above. */
const nameOf = (doc: RentalDocument) => doc.title.replace(/ [A-Z][a-z]+ \d{4}(?=,|$)/, "");

/** Which listing, and what a closed document says or what to do about an open
 *  one. The listing leads: on a phone the end of a long name is cut off, and two
 *  payout statements of one month differ in nothing else. */
function lineOf(doc: RentalDocument, listing: string | undefined): string {
  const parts = [listing, ...(doc.detail ? [doc.detail] : [
    doc.stays > 0 && `${doc.stays} ${doc.stays === 1 ? "stay" : "stays"}`,
    doc.amount !== null && formatWithSign(doc.amount, doc.currency ?? ""),
    doc.doc_ref && `No. ${doc.doc_ref}`,
  ])].filter(Boolean);
  return parts.join(" · ") || doc.label;
}

/** A path breaks between its words, not inside one. */
function Path({ children }: { children: string }) {
  return <>{children.split(/(?<=[/_])/).map((part, i) => <Fragment key={i}>{part}<wbr /></Fragment>)}</>;
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-xs text-gray-500">{label}</dt>
      <dd className="text-sm text-gray-900 [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

function Detail({ doc, onClose }: { doc: RentalDocument; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const isMobile = useIsMobile();
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const open = doc.status === "open";

  async function run(work: () => Promise<unknown>, ok: string) {
    setBusy(true);
    try {
      await work();
      toast(ok);
      for (const key of MONEY_KEYS) void qc.invalidateQueries({ queryKey: [key] });
      onClose();
    } catch (err) {
      toast(errorText(err, "Could not update."), "error");
      setBusy(false);
    }
  }
  const patch = (action: "done" | "reopen", ok: string) =>
    run(() => api.patch(`/rental-documents/${doc.id}`, { action }), ok);
  const upload = () => run(() => {
    const form = new FormData();
    form.append("file", file!);
    return api.post(`/rental-documents/${doc.id}/upload`, form);
  }, "Filed.");

  const body = (
    <div className="space-y-4">
      <dl className="space-y-3">
        {open && <Fact label="Where to get it">{doc.where}</Fact>}
        {open && doc.hint && <p className="text-sm text-gray-500">{doc.hint}</p>}
        {doc.state === "incomplete" && <Fact label="Incomplete">{doc.detail}</Fact>}
        {open && (
          <Fact label="Due">
            {formatDate(doc.due_on)}{doc.owner_name && `, ${doc.owner_name}`}
          </Fact>
        )}
        {!open && doc.closed_at && <Fact label="Closed">{formatDate(doc.closed_at)}{doc.note && `, ${doc.note}`}</Fact>}
        <Fact label={doc.filing_target ? "Filed to" : "Goes to"}><Path>{doc.filing_target ?? doc.folder ?? ""}</Path></Fact>
        {doc.filing_error && <p className="text-sm text-red-700">{doc.filing_error}</p>}
        {doc.bookings.length > 0 && (
          <Fact label="Stays">
            <span className="flex flex-col items-start max-md:gap-2">
              {doc.bookings.map((b) => (
                <Link key={b.id} to={`/rentals/bookings/${b.id}#payments`} className={cx(TEXT_ACTION, "!text-sm")}>{b.label}</Link>
              ))}
            </span>
          </Fact>
        )}
        {doc.checklist.length > 0 && (
          <Fact label="Should be on it">
            <ul className="space-y-0.5">{doc.checklist.map((line, n) => <li key={n}>{line}</li>)}</ul>
          </Fact>
        )}
        {doc.mail_id && (
          <Link className={cx(TEXT_ACTION, "!text-sm")} to={`/mail?mail=${doc.mail_id}`}>The mail it came with</Link>
        )}
      </dl>
      <div className="flex flex-wrap items-center gap-2">
        {open ? (
          <>
            <FilePicker file={file} onChange={setFile} disabled={busy} />
            {file && <Button onClick={upload} disabled={busy}>{busy ? "Filing…" : "Upload and file"}</Button>}
            <Button variant="ghost" disabled={busy} onClick={() => patch("done", "Marked as done.")}>Done without a file</Button>
          </>
        ) : (
          <Button variant="ghost" disabled={busy} onClick={() => patch("reopen", "Reopened.")}>Reopen</Button>
        )}
      </div>
    </div>
  );
  return isMobile
    ? <Sheet title={nameOf(doc)} onClose={onClose}>{body}</Sheet>
    : <Modal title={doc.title} onClose={onClose}>{body}</Modal>;
}

export function MonthDocuments() {
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  const [openId, setOpenId] = useState<number | null>(null);
  const month = params.get("month");
  const { data, isError } = useQuery<RentalDocumentMonth>({
    queryKey: ["rental-documents", "month", month],
    queryFn: () => api.get("/rental-documents/month", { params: month ? { month } : {} }).then((r) => r.data),
    placeholderData: (before) => before,
  });

  const show = (to: string, replace = false) => setParams((p) => {
    p.set("month", to);
    return p;
  }, { replace });

  // The server opens the oldest month with something missing. Kept in the address
  // from then on, or the page would leap to another month under somebody's hands
  // the moment the last document of this one is filed.
  const first = month === null ? data?.month : undefined;
  useEffect(() => {
    if (!first) return;
    qc.setQueryData(["rental-documents", "month", first], data);
    show(first, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [first]);

  if (isError) return <EmptyState compact title="The documents could not be loaded" />;
  if (!data) return <SkeletonList rows={4} />;
  const today = businessDay(new Date().toISOString());
  const shown = data.documents.find((d) => d.id === openId);
  return (
    <section aria-label={`Documents of ${formatMonth(data.month)}`}>
      <div className="flex flex-wrap items-center gap-x-4 pb-2">
        <div className="flex items-center gap-1">
          <h2 className="text-base font-semibold text-gray-900">{formatMonth(data.month)}</h2>
          <button type="button" className={ICON_BUTTON} aria-label="Month before" disabled={!data.previous}
            onClick={() => data.previous && show(data.previous)}><Icon name="back" className="h-5 w-5" /></button>
          <button type="button" className={ICON_BUTTON} aria-label="Month after" disabled={!data.next}
            onClick={() => data.next && show(data.next)}><Icon name="next" className="h-5 w-5" /></button>
        </div>
        {data.docs_total > 0 && (
          <p className="text-sm text-gray-500 md:ml-auto">
            {data.docs_done} of {data.docs_total} documents
            {data.payments_in > 0 && ` · ${data.payments_matched} of ${data.payments_in} payments in matched`}
          </p>
        )}
      </div>
      {data.documents.length === 0 ? (
        <EmptyState compact title="No documents yet" hint="They appear here once there are stays with payments." />
      ) : (
        <RowList className="border-y border-border">
          {data.documents.map((d) => {
            const early = d.status === "open" && d.available_from > today;
            const [name, listing] = nameOf(d).split(", ", 2);
            const late = d.overdue && d.state === "to_fetch";
            return (
              <li key={d.id}>
                <button type="button" className={ROW} onClick={() => setOpenId(d.id)}>
                  <TenantBadge tenantId={d.tenant_id} short />
                  <RowText
                    title={name}
                    aside={
                      <span className={early ? "text-gray-500" : late ? "text-red-700" : STATE[d.state].tone}>
                        {early ? `From ${formatDayShort(d.available_from)}` : late ? "Overdue" : STATE[d.state].label}
                      </span>
                    }
                    sub={lineOf(d, listing)}
                  />
                </button>
              </li>
            );
          })}
        </RowList>
      )}
      {shown && <Detail key={shown.id} doc={shown} onClose={() => setOpenId(null)} />}
    </section>
  );
}
