import { useEffect, useState } from "react";
import { initials } from "@/lib/userFormat";
import { cx } from "@/components/ui";

/** Somebody's picture, or their initials.
 *
 *  The initials also stand in for a picture that does not load. A missing file
 *  used to leave the browser's torn-image icon in the page header, the largest
 *  and brightest thing in it. */
export default function Avatar({
  name,
  url,
  className = "w-8 h-8 text-xs",
}: {
  name: string;
  url?: string | null;
  className?: string;
}) {
  const [broken, setBroken] = useState(false);
  useEffect(() => setBroken(false), [url]);
  if (url && !broken) {
    return (
      <img
        src={url}
        alt=""
        onError={() => setBroken(true)}
        className={cx("flex-shrink-0 rounded-full object-cover", className)}
      />
    );
  }
  return (
    <span
      aria-hidden
      className={cx(
        "flex flex-shrink-0 items-center justify-center rounded-full bg-accent-50 font-semibold text-accent-700",
        className,
      )}
    >
      {name ? initials(name) : "?"}
    </span>
  );
}
