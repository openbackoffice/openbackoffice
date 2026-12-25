import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Button, Card, CardBody, CardHeader, Field, Input } from "@/components/ui";

/** Settings → Instance → Needs-you alerts (RENT-MAIL-1, 2026-10-14).
 *
 *  Two booking mails waited in the review list for days because nobody opens a
 *  list nothing points to. Every case that needs a human (a booking mail
 *  without its unit, a cancellation without its booking, a guest mail that
 *  failed through its whole window, a mailbox the system switched off) is now
 *  mailed once to the first address, with a link. A switched-off mailbox also
 *  goes to the second, because then the company inbox itself may be unread.
 *  Instance values; empty = no mail, the bell still shows the case. */
const KEYS = { primary: "attention_email", ops: "ops_alert_email" } as const;
type Draft = Record<keyof typeof KEYS, string>;
const FIELDS = Object.keys(KEYS) as (keyof typeof KEYS)[];

interface SettingRow {
  key: string;
  value: string | null;
}

export default function AttentionAlertsCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<SettingRow[]>({
    queryKey: ["settings"],
    queryFn: () => api.get("/settings").then((r) => r.data),
  });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);

  if (!data) return null;
  const stored = (key: string) => data.find((s) => s.key === key)?.value ?? "";
  const current: Draft = { primary: stored(KEYS.primary), ops: stored(KEYS.ops) };
  const value = draft ?? current;
  const dirty = draft !== null && FIELDS.some((f) => draft[f] !== current[f]);

  async function save() {
    setSaving(true);
    try {
      for (const field of FIELDS) {
        if (value[field] !== current[field]) {
          await api.put(`/settings/${KEYS[field]}`, { value: value[field].trim() });
        }
      }
      await qc.invalidateQueries({ queryKey: ["settings"] });
      setDraft(null);
      toast("Saved. The next alert goes to the new address.", "success");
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
        title="Needs-you alerts"
        subtitle="One mail per case that needs a person: a booking mail without its unit, a cancellation without its booking, a guest mail that could not be sent, a mailbox the system switched off. Checked every ten minutes."
        actions={
          <Button variant="primary" onClick={save} disabled={!dirty || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Field
          label="Send alerts to"
          hint="Several addresses separated by commas. Empty means no mail; the bell still shows the case."
          htmlFor="alert-primary"
        >
          <Input
            id="alert-primary"
            type="text"
            value={value.primary}
            onChange={(e) => setDraft({ ...value, primary: e.target.value })}
          />
        </Field>
        <Field
          label="Also when a mailbox is switched off"
          hint="Then the company inbox may be the one nobody reads any more."
          htmlFor="alert-ops"
        >
          <Input
            id="alert-ops"
            type="text"
            value={value.ops}
            onChange={(e) => setDraft({ ...value, ops: e.target.value })}
          />
        </Field>
      </CardBody>
    </Card>
  );
}
