import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { Tenant } from "@/lib/types";
import { Button, Field, Input, Textarea } from "@/components/ui";

/** The company's standard number (GS-1). One place, four uses: the invoice
 *  header and footer, the team signature under guest emails, every personal
 *  mail signature ("Main line", the own number below as "Direct"), and the
 *  {{contact_phone}} / {{whatsapp_url}} placeholders in guest emails. */
export default function CompanyContactSettings({ tenant }: { tenant: Tenant }) {
  const qc = useQueryClient();
  const [phone, setPhone] = useState(tenant.contact_phone ?? "");
  const [whatsapp, setWhatsapp] = useState(tenant.contact_whatsapp);
  const [fallback, setFallback] = useState(tenant.contact_fallback ?? "");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ type: "error" | "success"; text: string } | null>(null);

  useEffect(() => {
    setPhone(tenant.contact_phone ?? "");
    setWhatsapp(tenant.contact_whatsapp);
    setFallback(tenant.contact_fallback ?? "");
    setMessage(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tenant.id]);

  async function save() {
    setSaving(true);
    setMessage(null);
    try {
      await api.put(`/tenants/${tenant.id}`, {
        contact_phone: phone.trim() || null,
        contact_whatsapp: whatsapp,
        contact_fallback: fallback.trim() || null,
      });
      qc.invalidateQueries({ queryKey: ["tenants"] });
      setMessage({ type: "success", text: "Contact numbers saved." });
    } catch (err) {
      setMessage({
        type: "error",
        text: axios.isAxiosError(err) ? err.response?.data?.detail ?? "Could not save." : "Could not save.",
      });
    } finally {
      setSaving(false);
    }
  }

  return (
    <div>
      <h3 className="text-base font-medium text-gray-900 mb-3">Contact numbers</h3>
      <div className="space-y-3">
        <p className="text-xs text-gray-500">
          The standard number appears on invoices, in the team signature under guest emails and
          first in every personal mail signature, with the sender's own number below it.
        </p>
        <Field label="Standard number">
          <Input value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+27 …" />
        </Field>
        <label className="flex items-center gap-2 text-sm text-gray-700">
          <input type="checkbox" checked={whatsapp} onChange={(e) => setWhatsapp(e.target.checked)} />
          This number takes WhatsApp too (shown as “WhatsApp &amp; call” with a wa.me link)
        </label>
        <Field
          label="If nobody answers (guest emails only)"
          hint="One line per person, as guests should read it, e.g. “Name (role): number, WhatsApp or call”."
        >
          <Textarea rows={4} value={fallback} onChange={(e) => setFallback(e.target.value)} />
        </Field>
        {message && (
          <p className={`text-xs rounded px-3 py-2 ${message.type === "success" ? "text-emerald-700 bg-emerald-50" : "text-red-600 bg-red-50"}`}>
            {message.text}
          </p>
        )}
        <div className="flex justify-end">
          <Button variant="primary" size="sm" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save contact numbers"}
          </Button>
        </div>
      </div>
    </div>
  );
}
