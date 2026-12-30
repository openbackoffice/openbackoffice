import Icon from "@/components/Icon";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import type { ChannelResource } from "@/lib/types";

/**
 * Screenshots attached to one post, rendered inline (Session 23-X).
 *
 * Fetched as a blob and shown through an object URL rather than pointed at with
 * a plain `<img src>`, for the same reason as `EmployeePhoto`: these files are
 * deliberately NOT on the public /media mount, because a screenshot of this ERP
 * can contain a bank field or a salary. There is no URL a browser could load on
 * its own — the bytes come through the API, with its token and its channel
 * check. The object URL is revoked on unmount, otherwise every poll of a busy
 * channel would leak one.
 */

function ScreenshotImage({
  channelId,
  resource,
  onOpen,
}: {
  channelId: number;
  resource: ChannelResource;
  onOpen: (url: string) => void;
}) {
  const [url, setUrl] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let objectUrl: string | null = null;
    let cancelled = false;
    api
      .get(`/channels/${channelId}/images/${resource.id}`, { responseType: "blob" })
      .then((res) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(res.data);
        setUrl(objectUrl);
      })
      .catch(() => {
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [channelId, resource.id]);

  if (failed) {
    return (
      <p className="text-xs text-gray-400 italic">
        This screenshot is no longer available.
      </p>
    );
  }
  if (!url) {
    return <div className="h-24 w-40 rounded-lg bg-card-raised animate-pulse" />;
  }
  return (
    <button
      type="button"
      onClick={() => onOpen(url)}
      className="block rounded-lg border border-border overflow-hidden hover:border-border-strong transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
      // A thumbnail, because a full-width 1440px capture would push the rest of
      // the conversation off the screen. Full size is one click away.
      title={`${resource.label} — click to enlarge`}
    >
      <img src={url} alt={resource.label} className="block max-h-64 w-auto max-w-full" />
    </button>
  );
}

export default function PostImages({
  channelId,
  images,
}: {
  channelId: number;
  images: ChannelResource[];
}) {
  const [lightbox, setLightbox] = useState<string | null>(null);
  if (images.length === 0) return null;

  return (
    <>
      <div className="mt-2 flex flex-wrap gap-2">
        {images.map((image) => (
          <ScreenshotImage
            key={image.id}
            channelId={channelId}
            resource={image}
            onOpen={setLightbox}
          />
        ))}
      </div>
      {lightbox && (
        // Not the `Modal` primitive: that one caps at max-w-2xl and adds a
        // header, and the whole point here is to see the pixels at their own
        // size. `role="dialog"` is present so the audit's measure-inside-the-
        // dialog rule (trap 8) recognises it as one.
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Screenshot"
          className="fixed inset-0 z-50 bg-black/80 p-4 flex items-center justify-center !m-0"
          onClick={() => setLightbox(null)}
        >
          <img
            src={lightbox}
            alt="Screenshot, full size"
            className="max-h-full max-w-full object-contain rounded-lg"
          />
          <button
            type="button"
            onClick={() => setLightbox(null)}
            aria-label="Close"
            className="absolute top-4 right-4 w-11 h-11 rounded-lg bg-card text-gray-700 hover:text-gray-900"
          >
            <Icon name="close" inline />
          </button>
        </div>
      )}
    </>
  );
}
