import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { useTenants } from "@/components/TenantBadge";
import { Button, Card, CardBody, CardHeader, Field, Input, Select } from "@/components/ui";

/** Settings → Instance → Bitcoin pricing (GS-BTC).
 *
 *  the operator’s rule: Bitcoin is always cheaper than card or EFT, told to the guest
 *  as a discount; Lightning up to an amount the channel can carry and on-chain
 *  above it, exactly one of the two per amount (BTC-GAP). These are
 *  instance values (`app_settings`), read live by the till, the booking card and
 *  the guest pay page, so a change here reaches all three without a deploy. The
 *  server refuses a value it would otherwise read as "off". GS-2 added the third,
 *  how many days a guest pay link works. */
const KEYS = {
  percent: "bitcoin_discount_percent",
  limit: "bitcoin_lightning_max_amount",
  // GS-2: "nur 14 Tage gültig, sie müssen ja im Voraus bezahlen".
  days: "bitcoin_link_valid_days",
  // INV-BTC-1: the company the BTCPay store belongs to; only its outgoing
  // invoices can offer Bitcoin. Stored as the company's slug (`tenants.name`).
  invoices: "bitcoin_invoice_tenant",
} as const;
type Draft = Record<keyof typeof KEYS, string>;
const FIELDS = Object.keys(KEYS) as (keyof typeof KEYS)[];

interface SettingRow {
  key: string;
  value: string | null;
}

export default function BitcoinPricingCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<SettingRow[]>({
    queryKey: ["settings"],
    queryFn: () => api.get("/settings").then((r) => r.data),
  });
  const stored = (key: string) => data?.find((s) => s.key === key)?.value ?? "";
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);
  const tenants = useTenants();

  if (!data) return null;
  const current: Draft = {
    percent: stored(KEYS.percent),
    limit: stored(KEYS.limit),
    days: stored(KEYS.days),
    invoices: stored(KEYS.invoices),
  };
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
      await qc.invalidateQueries({ queryKey: ["invoice-bitcoin-offer"] });
      setDraft(null);
      toast("Saved. The till, bookings and pay links use the new values now.", "success");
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
        title="Bitcoin pricing"
        subtitle="Bitcoin is cheaper than card or EFT by this percentage, at the till and on the guest pay page. The Bitcoin price is rounded down to whole units, in the guest's favour."
        actions={
          <Button variant="primary" onClick={save} disabled={!dirty || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <Field label="Bitcoin discount (%)" hint="Empty means no discount." htmlFor="btc-percent">
          <Input
            id="btc-percent"
            type="number"
            min="0"
            max="50"
            step="0.5"
            value={value.percent}
            onChange={(e) => setDraft({ ...value, percent: e.target.value })}
          />
        </Field>
        <Field
          label="Lightning up to (amount)"
          hint="Up to this amount Bitcoin goes over Lightning, above it on-chain, never both. Offering both would derive an on-chain address that nobody pays, and enough of those make the wallet's own app stop finding its coins. Set it to what the channel can receive, with room to spare. Empty means on-chain only at every amount."
          htmlFor="btc-limit"
        >
          <Input
            id="btc-limit"
            type="number"
            min="0"
            step="100"
            value={value.limit}
            onChange={(e) => setDraft({ ...value, limit: e.target.value })}
          />
        </Field>
        <Field
          label="Pay link valid (days)"
          hint="A guest's Bitcoin link works this many days from when it is made, never past the arrival day. Then the bell says it ran out unpaid. Empty means until the arrival day."
          htmlFor="btc-days"
        >
          <Input
            id="btc-days"
            type="number"
            min="1"
            max="365"
            step="1"
            value={value.days}
            onChange={(e) => setDraft({ ...value, days: e.target.value })}
          />
        </Field>
        <Field
          label="Bitcoin on invoices"
          hint="The company the BTCPay store belongs to. Only its invoices can offer Bitcoin, switched on per invoice; the bank details stay on the PDF."
          htmlFor="btc-invoices"
        >
          <Select
            id="btc-invoices"
            value={value.invoices}
            onChange={(e) => setDraft({ ...value, invoices: e.target.value })}
          >
            <option value="">No company</option>
            {tenants.map((t) => (
              <option key={t.id} value={t.name}>{t.display_name}</option>
            ))}
          </Select>
        </Field>
      </CardBody>
    </Card>
  );
}
