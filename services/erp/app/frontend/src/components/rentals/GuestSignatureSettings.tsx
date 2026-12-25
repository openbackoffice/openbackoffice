import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { Tenant } from "@/lib/types";
import { sanitizeMailHtml } from "@/components/mail/sanitize";
import RichTextArea from "@/components/rentals/RichTextArea";
import { Button, Eyebrow, Input } from "@/components/ui";

/** Company-settings section (below LeaveSettings): the TEAM signature under
 *  automated guest mails (Session 9, D33). Deliberately impersonal — no one
 *  signs a mail they never saw; the image slot is for the planned WhatsApp
 *  Business QR / invite link (host it e.g. on the website, paste the URL). */
export default function GuestSignatureSettings({ tenant }: { tenant: Tenant }) {
  const qc = useQueryClient();
  const [html, setHtml] = useState(tenant.guest_signature_html ?? "");
  const [imageUrl, setImageUrl] = useState(tenant.guest_signature_image_url ?? "");
  const [saving, setSaving] = useState(false);
  const [message, setMessage] = useState<{ type: "error" | "success"; text: string } | null>(null);

  useEffect(() => {
    setHtml(tenant.guest_signature_html ?? "");
    setImageUrl(tenant.guest_signature_image_url ?? "");
    setMessage(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tenant.id]);

  async function save() {
    setSaving(true);
    setMessage(null);
    try {
      await api.put(`/tenants/${tenant.id}`, {
        guest_signature_html: html.trim() ? html : null,
        guest_signature_image_url: imageUrl.trim() ? imageUrl.trim() : null,
      });
      qc.invalidateQueries({ queryKey: ["tenants"] });
      setMessage({ type: "success", text: "Guest signature saved." });
    } catch (err) {
      setMessage({
        type: "error",
        text: axios.isAxiosError(err) ? err.response?.data?.detail ?? "Could not save." : "Could not save.",
      });
    } finally {
      setSaving(false);
    }
  }

  const hasCustom = Boolean(html.trim());

  return (
    <div>
      {/* Own container since 14-C (the operator 2026-07-27) — the heading no longer
          needs a separator to mark it off from the leave settings above. */}
      <h3 className="text-base font-medium text-gray-900 mb-3">Team signature for guest emails</h3>
      <div className="space-y-3">
        <p className="text-xs text-gray-500">
          Appended to every automated guest email of this company's rentals. Kept impersonal on
          purpose; the mails are sent by the system, not a person. Leave empty for the default
          ("The … Team" with the mailbox address).
        </p>
        <RichTextArea value={html} onChange={setHtml} minHeightClass="min-h-20" />
        <div>
          <label className="block text-xs font-medium text-gray-500 mb-1.5">
            Image URL (optional, e.g. a WhatsApp Business QR code hosted on the website)
          </label>
          <Input
            type="url"
            value={imageUrl}
            onChange={(e) => setImageUrl(e.target.value)}
            placeholder="https://…/whatsapp-qr.png"
          />
        </div>

        <div className="border border-dashed border-border rounded-lg px-3 py-2">
          <Eyebrow className="mb-1">Preview</Eyebrow>
          <div className="text-sm text-gray-600 border-t border-border pt-2">
            {hasCustom ? (
              <div dangerouslySetInnerHTML={{ __html: sanitizeMailHtml(html) }} />
            ) : (
              <div>
                <strong>The {tenant.display_name} Team</strong><br />
                <span className="text-accent-500">{tenant.invoice_email ?? "mailbox address"}</span>
                {/* GS-1: the default block carries the contact numbers. */}
                {tenant.contact_phone && (
                  <>
                    <br />
                    <span className="text-accent-500">
                      {tenant.contact_phone}{tenant.contact_whatsapp ? " (WhatsApp & call)" : ""}
                    </span>
                    {tenant.contact_fallback && (
                      <span className="block text-xs whitespace-pre-line">
                        If nobody answers:{"\n"}{tenant.contact_fallback}
                      </span>
                    )}
                  </>
                )}
              </div>
            )}
            {imageUrl.trim() && (
              <img src={imageUrl.trim()} alt="" className="max-w-[220px] mt-2" />
            )}
          </div>
        </div>

        {message && (
          <p className={`text-xs rounded px-3 py-2 ${message.type === "success" ? "text-emerald-700 bg-emerald-50" : "text-red-600 bg-red-50"}`}>
            {message.text}
          </p>
        )}
        <div className="flex justify-end">
          <Button variant="primary" size="sm" onClick={save} disabled={saving}>
            {saving ? "Saving…" : "Save signature"}
          </Button>
        </div>
      </div>
    </div>
  );
}
