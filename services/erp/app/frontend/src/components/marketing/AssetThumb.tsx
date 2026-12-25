import { cx } from "@/components/ui";
import type { ContentAsset } from "@/lib/types";

/** One image or video from the catalogue, as a tile.
 *
 *  ⚠️ **This is ONE component because it used to be three, and the three had
 *  drifted apart while each claimed to be the same.** MK-5 taught the composer's
 *  copy to show a video; the catalogue's copy got half of it and the inbox's got
 *  none, so on 2026-09-10 the inbox still painted the black rectangle that MK-5
 *  was written to remove. The comment above the inbox copy said "Same shape as
 *  the catalogue's, and deliberately so" — which was true as an intention and
 *  false as a fact. Two copies of one rule diverge silently; the only fix that
 *  holds is not having two.
 *
 *  **Why a video needs both tricks.** `preload="metadata"` loads the header but
 *  decodes no frame, so the element paints black. `#t=0.1` is a media fragment
 *  that makes the browser seek to a tenth of a second and paint THAT — a real
 *  poster without `ffprobe` and without storing anything. The badge is the
 *  belt: it does not depend on the seek working, on the codec decoding, or on
 *  the file still being there, and it is the only part that is true even when
 *  the tile shows nothing at all.
 *
 *  **`controls` is the one real difference between the surfaces**, so it is a
 *  prop rather than a fork. In the composer's picker the tile IS a button, and a
 *  second set of controls inside it would be two things to press in one place.
 *  In the catalogue and the inbox the tile is not a button, and there somebody
 *  actually wants to watch the clip before reusing it. */
export default function AssetThumb({
  asset,
  className,
  controls = false,
  altFallback = "Image without a description",
}: {
  asset: ContentAsset;
  className?: string;
  controls?: boolean;
  altFallback?: string;
}) {
  if (asset.kind === "video") {
    return (
      <span className="relative block">
        <video
          src={`${asset.url}#t=0.1`}
          controls={controls}
          preload="metadata"
          muted
          playsInline
          className={cx(
            "block w-full rounded border border-border bg-card-raised object-cover",
            className,
          )}
        />
        <span className="absolute left-1 top-1 rounded bg-bg/80 px-1 py-0.5 text-xs text-gray-700">
          Video
        </span>
      </span>
    );
  }
  return (
    <img
      src={asset.url}
      alt={asset.alt_text ?? altFallback}
      loading="lazy"
      className={cx("rounded border border-border bg-card-raised object-cover", className)}
    />
  );
}
