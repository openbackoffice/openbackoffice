import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Card, CardBody, CardHeader, Segmented } from "@/components/ui";
import { INDEMNITY_SETTINGS_KEY, useIndemnityOnline } from "@/lib/useIndemnityOnline";

type Mode = "paper" | "online";

/** Settings → Instance → Guest indemnity (GS-IND-OFF, 2026-10-10).
 *
 *  the operator’s decision: the indemnity is signed on paper at check-in, not online
 *  before arrival. Online is switched off, not removed, so this card can bring
 *  the GS-1 flow back: the reminder mail, the bell and the copyable link return
 *  at once. The booking confirmation's paragraph does not; it was taken out of
 *  the template text and is pasted back by hand (the subtitle says so). */
export default function IndemnityCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const online = useIndemnityOnline();
  const [saving, setSaving] = useState(false);

  async function change(mode: Mode) {
    if ((mode === "online") === online || saving) return;
    setSaving(true);
    try {
      await api.put("/settings/indemnity_online", { value: mode === "online" ? "true" : "false" });
      await qc.invalidateQueries({ queryKey: INDEMNITY_SETTINGS_KEY });
      await qc.invalidateQueries({ queryKey: ["settings"] });
      toast(
        mode === "online"
          ? "Online indemnity on. Add the indemnity paragraph back to the booking confirmation in Guest templates."
          : "Online indemnity off. Guests sign the paper form at check-in.",
        "success",
      );
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <Card>
      <CardHeader
        title="Guest indemnity"
        subtitle="Online: guests confirm the indemnity on the guest site before arrival, the team gets a reminder mail and a bell three days out. Paper: guests sign at check-in; online forms that still come in are read and shown as confirmed."
      />
      <CardBody>
        <Segmented<Mode>
          ariaLabel="How guests sign the indemnity"
          value={online ? "online" : "paper"}
          options={[
            { value: "paper", label: "Paper at check-in" },
            { value: "online", label: "Online before arrival" },
          ]}
          onChange={change}
        />
      </CardBody>
    </Card>
  );
}
