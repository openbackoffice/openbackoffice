import { useEffect } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Booking, BookingGuestSite } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Badge, Button } from "@/components/ui";
import { formatDateTime } from "@/lib/staffFormat";

/** Guest site + online indemnity of one stay (GS-1).
 *
 *  This is the "check-in view" of the indemnity: at the door the question is
 *  only "confirmed, yes or no, and who travels". The links are the ones the
 *  guest emails already carry; they are here to be COPIED into a WhatsApp or a
 *  platform chat, which is where most guests actually answer (the operator asked in
 *  the review round what copying was for, so the card says it). */
export default function GuestSiteCard({ booking }: { booking: Booking }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<BookingGuestSite>({
    queryKey: ["booking-guest-site", booking.id],
    queryFn: () => api.get(`/bookings/${booking.id}/guest-site`).then((r) => r.data),
  });

  // Opening the stay reads new submissions; a match may just have filled the
  // guest's name and email on the booking, so reload it once when that happens.
  const matchedNow = Boolean(data?.indemnity) && !booking.indemnity_confirmed_at;
  useEffect(() => {
    if (matchedNow) qc.invalidateQueries({ queryKey: ["booking", String(booking.id)] });
  }, [matchedNow, booking.id, qc]);

  if (!data) return null;

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url);
      toast("Link copied. Paste it into WhatsApp or the platform chat.");
    } catch {
      toast("Could not copy. Select the link and copy it by hand.", "error");
    }
  }

  // GS-IND-OFF: with the online indemnity off, the card offers nothing that
  // asks the guest for it (no link, no "no indemnity yet", no reminder hint).
  // A form that still came in and was matched keeps its "confirmed ✓".
  const online = data.indemnity_online;
  const links = data.links
    ? [
        { label: "Guest folder", url: data.links.guest_folder },
        ...(online ? [{ label: "Online indemnity", url: data.links.indemnity }] : []),
      ]
    : [];
  const ind = data.indemnity;
  const languageName = data.language === "de" ? "German" : "English";

  return (
    <div className="space-y-3">
      <SectionHeading title={online ? "Guest site & indemnity" : "Guest site"} />

      <div className="flex items-center gap-2 flex-wrap">
        {ind ? (
          <Badge tone="success">Indemnity confirmed <Icon name="check" inline /></Badge>
        ) : online ? (
          <Badge tone={data.reminder_due ? "warning" : "neutral"}>No indemnity yet</Badge>
        ) : null}
        <Badge>{languageName}</Badge>
      </div>
      <p className="text-xs text-gray-400">
        {data.language_source === "crm_person"
          ? <>Language {languageName}, from the guest's CRM contact. Mails and links follow it.</>
          : <>Language English by default. Set the guest's CRM contact to German and mails and links switch to German.</>}
      </p>

      {ind && (
        <p className="text-xs text-gray-500">
          {ind.submitted_at && <>Submitted {formatDateTime(ind.submitted_at)} · </>}
          text version {ind.text_version ?? "unknown"}
          {ind.text_language && ` (${ind.text_language.toUpperCase()})`}
          {ind.signature && <> · signed “{ind.signature}”</>}
          {ind.adults != null && <> · {ind.adults} adult(s)</>}
          {ind.children ? <>, {ind.children} child(ren)</> : null}
          {ind.other_adults && <><br />Travelling with: {ind.other_adults}</>}
        </p>
      )}
      {online && !ind && data.reminder_due && (
        <p className="text-xs text-amber-700">
          Arrival is close. Send the indemnity reminder under Guest communication below.
        </p>
      )}
      {!ind && data.open_reviews > 0 && (
        <p className="text-xs text-gray-500">
          {data.open_reviews} submission(s) for this unit around this date could not be matched on their own.{" "}
          <Link to="/rentals/indemnities" className="text-accent-600 hover:underline">Review <Icon name="external" inline /></Link>
        </p>
      )}

      {links.length > 0 ? (
        <>
          <p className="text-xs text-gray-400">
            The guest emails carry these links already. Copy one to send it by WhatsApp or in the platform chat.
          </p>
          <ul className="space-y-1.5 max-md:space-y-2">
            {links.map((l) => (
              <li key={l.label} className="flex items-center gap-2 min-w-0">
                <span className="text-xs text-gray-400 w-28 shrink-0">{l.label}</span>
                <a
                  href={l.url}
                  target="_blank"
                  rel="noopener noreferrer"
                  title={l.url}
                  className="text-sm text-accent-600 hover:underline truncate min-w-0 flex-1"
                >
                  {l.url.replace(/^https?:\/\//, "")}
                </a>
                <Button size="sm" variant="ghost" onClick={() => copy(l.url)}>Copy</Button>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="text-xs text-gray-400">
          This unit has no guest site slug yet. Set it in the unit's master data and the links appear here.
        </p>
      )}
    </div>
  );
}
