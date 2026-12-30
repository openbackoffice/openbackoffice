import { SkeletonRows } from "@/components/ui";

/** A screen whose file is still on its way. Nothing for the first moment, so that
 *  the usual case, which is a few milliseconds, does not flicker. */
export default function PagePending() {
  return (
    <div className="appear-late pt-16">
      <SkeletonRows className="" />
    </div>
  );
}
