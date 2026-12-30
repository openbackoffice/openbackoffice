import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { PropertyLink } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { Button, Input, TOUCH_TARGET, cx } from "@/components/ui";

// Direct links into each platform's reservation admin (test round #1: the
// Booking.com extranet search, the Airbnb host dashboard, Hodlstay in the
// works — "drei bestehende felder … dann die möglichkeit weitere anzulegen").
// Modelled as categorised property links, not fixed columns: the platform
// list grows without a migration each time. Always editable in view mode —
// pasting an extranet URL is everyday maintenance, not master-data surgery.

// NightsBridge joined in the GS-1 review round (the operator, 2026-10-08): it is the
// channel manager the booking mails come from.
const PLATFORM_SUGGESTIONS = ["Airbnb", "Booking.com", "Hodlstay", "NightsBridge"];

export default function BookingAdminLinks({ propertyId }: { propertyId: number }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [label, setLabel] = useState("");
  const [url, setUrl] = useState("");
  const [saving, setSaving] = useState(false);

  const { data: links = [] } = useQuery<PropertyLink[]>({
    queryKey: ["property-links", propertyId, "booking_admin"],
    queryFn: () =>
      api.get(`/properties/${propertyId}/links`, { params: { category: "booking_admin" } })
        .then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["property-links", propertyId] });
  }

  async function add() {
    if (!label.trim() || !url.trim()) return;
    setSaving(true);
    try {
      await api.post(`/properties/${propertyId}/links`,
        { label: label.trim(), url: url.trim(), category: "booking_admin" });
      setLabel("");
      setUrl("");
      toast("Link added.");
      refresh();
    } catch {
      toast("Could not add the link.", "error");
    } finally {
      setSaving(false);
    }
  }

  async function remove(link: PropertyLink) {
    try {
      await api.delete(`/properties/links/${link.id}`);
      toast("Link removed.");
      refresh();
    } catch {
      toast("Could not remove the link.", "error");
    }
  }

  return (
    <div className="space-y-2">
      <SectionHeading title="Booking management" />
      {links.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {links.map((l) => (
            // A link and its delete cross sitting 6px apart at 25px and 20px
            // tall: both halves of WCAG 2.5.8 failed, and on a phone the two
            // targets are close enough that opening the listing and deleting it
            // are one slip apart. Both get the floor; the chip keeps its shape.
            <span key={l.id} className="inline-flex items-center gap-1.5 border border-border rounded-lg pl-3 pr-1.5 py-1.5">
              <a
                href={l.url}
                target="_blank"
                rel="noopener noreferrer"
                title={l.url}
                className={cx("text-sm text-accent-500 hover:underline inline-flex items-center", TOUCH_TARGET)}
              >
                {l.label} <Icon name="external" inline />
              </a>
              <button
                onClick={() => remove(l)}
                className={cx(
                  "text-gray-400 hover:text-red-500 text-xs px-1 inline-flex items-center justify-center",
                  TOUCH_TARGET,
                )}
                title="Remove link"
                aria-label={`Remove ${l.label}`}
              >
                <Icon name="close" inline />
              </button>
            </span>
          ))}
        </div>
      )}
      <div className="flex items-center gap-2 flex-wrap">
        <Input
          dense
          fluid
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          list="booking-admin-platforms"
          placeholder="Platform"
          className="w-32"
        />
        <datalist id="booking-admin-platforms">
          {PLATFORM_SUGGESTIONS.filter((p) => !links.some((l) => l.label === p)).map((p) => (
            <option key={p} value={p} />
          ))}
        </datalist>
        <Input
          dense
          fluid
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          type="url"
          placeholder="Reservation admin URL (extranet, host dashboard, …)"
          className="flex-1 min-w-0 sm:min-w-[240px]"
        />
        <Button size="sm" onClick={add} disabled={saving || !label.trim() || !url.trim()}>
          Add
        </Button>
      </div>
      <p className="text-xs text-gray-400">
        Direct links to each platform's reservation management for this unit; one per platform,
        more platforms welcome.
      </p>
    </div>
  );
}
