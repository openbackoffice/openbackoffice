import { ReactNode } from "react";
import { Card, Stat } from "@/components/ui";

// The clickable counter tile. Task counters and the staff inbox both used to
// hand-write this shell with slightly different padding and number sizes, so
// two tiles sitting next to each other never quite lined up. One component now
// owns the shape; the widgets only supply label, figure and destination.
export default function StatTile({
  label,
  value,
  hint,
  tone,
  badge,
  onClick,
  title,
}: {
  label: string;
  value: number | string | null | undefined;
  hint?: ReactNode;
  tone?: string;
  badge?: ReactNode;
  onClick: () => void;
  title?: string;
}) {
  return (
    <Card className="h-full">
      <button
        type="button"
        onClick={onClick}
        title={title}
        className="text-left w-full h-full p-4 rounded-xl transition-colors hover:bg-card-raised focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
      >
        <Stat label={label} value={value} hint={hint} tone={tone} badge={badge} />
      </button>
    </Card>
  );
}
