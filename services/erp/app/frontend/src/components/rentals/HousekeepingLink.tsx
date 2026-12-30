import { useQuery } from "@tanstack/react-query";
import { QRCodeSVG } from "qrcode.react";
import { api } from "@/lib/api";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { Button } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";

interface HousekeepingLinkData {
  url: string;
  valid_until: string;
}

/** The stay's no-login checklist link (HK-1): a QR to scan from the screen, the
 *  link to copy into WhatsApp. The same QR is on the Monday week sheet. */
export default function HousekeepingLink({ bookingId }: { bookingId: number }) {
  const toast = useToast();
  const { data } = useQuery<HousekeepingLinkData>({
    queryKey: ["housekeeping-link", bookingId],
    queryFn: () => api.get(`/bookings/${bookingId}/housekeeping-link`).then((r) => r.data),
  });

  if (!data) return null;

  async function copy() {
    try {
      await navigator.clipboard.writeText(data!.url);
      toast("Housekeeping link copied.");
    } catch {
      toast("Could not copy. Long-press the link instead.", "error");
    }
  }

  return (
    <div className="flex items-start gap-4 rounded-lg border border-border bg-card-raised p-3">
      {/* White tile: a QR needs light quiet zone around dark modules on
          either theme, or phone cameras fail to lock on. */}
      <div className="bg-white rounded-md p-1.5 flex-shrink-0">
        <QRCodeSVG value={data.url} size={96} level="M" marginSize={1} />
      </div>
      <div className="min-w-0 space-y-1.5">
        <p className="text-sm font-medium text-gray-900">Housekeeping link</p>
        <p className="text-xs text-gray-500">
          Scan or send it to whoever cleans: they tick the list without logging in. If this stay has no list yet,
          the first scan attaches “Housekeeping turnover”. Works until {formatDate(data.valid_until)}.
        </p>
        <div className="flex items-center gap-2 flex-wrap">
          <Button size="sm" onClick={copy}>
            Copy link
          </Button>
          <a href={data.url} target="_blank" rel="noopener" className="text-sm text-accent-600 hover:underline">
            Open <Icon name="external" inline />
          </a>
        </div>
      </div>
    </div>
  );
}
