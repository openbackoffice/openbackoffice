import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { BOOKING_CHANNEL_LABELS } from "@/lib/rentalsFormat";
import { Input, Select } from "@/components/ui";

// A real <select> instead of the datalist the operator’s test round flagged (#20:
// "das dropdown-icon ist da, aber die möglichkeiten tauchen nicht auf" — a
// datalist only offers entries matching the current text, so a prefilled
// field looked empty). Known channels are options; "Custom…" opens free text.

const CUSTOM = "__custom__";

export default function ChannelSelect({ value, onChange, className = "" }: {
  value: string;
  onChange: (v: string) => void;
  className?: string;
}) {
  const { data: suggestions = [] } = useQuery<string[]>({
    queryKey: ["booking-channels"],
    queryFn: () => api.get("/bookings/channels").then((r) => r.data),
    staleTime: 5 * 60_000,
  });

  // Free-text values (e.g. "walk-in") land in custom mode automatically.
  const [customMode, setCustomMode] = useState(
    () => value !== "" && !["direct", "airbnb", "booking_com", "referral"].includes(value),
  );
  const showCustom = customMode || (value !== "" && !suggestions.includes(value) && suggestions.length > 0);

  return (
    <div className={`space-y-1.5 ${className}`}>
      <Select
        value={showCustom ? CUSTOM : value}
        onChange={(e) => {
          if (e.target.value === CUSTOM) {
            setCustomMode(true);
            onChange("");
          } else {
            setCustomMode(false);
            onChange(e.target.value);
          }
        }}
      >
        <option value="">(not set)</option>
        {suggestions.map((c) => (
          <option key={c} value={c}>{BOOKING_CHANNEL_LABELS[c] ?? c}</option>
        ))}
        <option value={CUSTOM}>Custom…</option>
      </Select>
      {showCustom && (
        <Input
          value={value}
          onChange={(e) => onChange(e.target.value)}
          placeholder="e.g. walk-in, agency…"
        />
      )}
    </div>
  );
}
