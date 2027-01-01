import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type {
  GuestMessageTemplate,
  GuestTemplatesResponse,
  GuestTouchpoint,
  Property,
  SuggestedGuestTemplate,
} from "@/lib/types";
import { useToast } from "@/components/Toast";
import { RentalsShell } from "@/components/rentals/RentalsNav";
import RichTextArea, { type RichTextAreaHandle } from "@/components/rentals/RichTextArea";
import { Button, Card, Field, Input, Segmented, Select, TOUCH_TARGET, cx, ROW_LEAD } from "@/components/ui";
import { SUGGESTED_FALLBACK, TOUCHPOINT_LABELS } from "@/lib/rentalsFormat";

/** Guest email templates (Session 9, D30): ONE default set for all
 *  properties; a property can override individual touchpoints — the same
 *  shadowing idea as checklist templates. Placeholders render per booking at
 *  send time; unknown ones are rejected on save so typos never reach guests. */
export default function GuestTemplatesPage() {
  const qc = useQueryClient();
  const [scope, setScope] = useState<string>("");   // "" = default set, else property id

  const { data } = useQuery<GuestTemplatesResponse>({
    queryKey: ["guest-templates"],
    queryFn: () => api.get("/guest-templates").then((r) => r.data),
  });
  const { data: properties = [] } = useQuery<Property[]>({
    queryKey: ["properties", "", false],
    queryFn: () => api.get("/properties").then((r) => r.data),
  });

  if (!data) {
    return (
      <RentalsShell>
        <div className="text-sm text-gray-400 p-8">Loading…</div>
      </RentalsShell>
    );
  }

  const scopePropertyId = scope ? Number(scope) : null;
  const byKey = new Map(
    data.templates.map((t) => [`${t.property_id ?? "default"}:${t.touchpoint}`, t]),
  );

  return (
    <RentalsShell>
      <div className="space-y-4 max-w-3xl">
        <Card className="p-4 space-y-2 text-xs text-gray-500">
          <p>
            One mail you send by hand when a booking comes in, then five on a schedule: 7 days
            before arrival · day before · mid-stay (stays of 3+ nights) · 3 days after departure ·
            review request a week after. The <strong>default set</strong> serves every property;
            switch to a property below to override individual touchpoints (its other touchpoints
            keep using the default).
          </p>
          <p>
            Two more: on a unit whose bed can be a double or two singles, the 7-day mail is
            replaced by one with the bed question, sent by itself. The{" "}
            <strong>payment reminder</strong> you send from the booking, with a fresh card link
            from NightsBridge, when the ERP tells you a balance is still open.
          </p>
          <p>
            Every touchpoint carries a suggested text based on established host practice: short,
            one job per message, and the review ask kept separate from the thank-you.
            <strong> Use suggested text</strong> loads it into the editor, it is not saved until
            you press Save.
          </p>
          <p>
            Placeholders fill in per booking:{" "}
            {data.placeholders.map((p) => (
              <code key={p} className="bg-gray-100 rounded px-1 py-0.5 mr-1">{`{{${p}}}`}</code>
            ))}
          </p>
          <p>
            Bitcoin is offered in <strong>Bitcoin payment link</strong>, a mail sent by hand to a
            guest who wants to pay that way. There{" "}
            <code className="bg-gray-100 rounded px-1 py-0.5">{"{{bitcoin_pay_url}}"}</code> and{" "}
            <code className="bg-gray-100 rounded px-1 py-0.5">{"{{bitcoin_amount}}"}</code> fill in the
            guest's link and the Bitcoin price, both taken from the booking.{" "}
            <code className="bg-gray-100 rounded px-1 py-0.5">{"{{bitcoin_offer}}"}</code> is a ready-made
            paragraph with both, for a mail of your own; put it on its own line. All three stay empty
            when nothing is open. The payment reminder carries that paragraph too, but it stays
            empty unless you tick "Also offer a Bitcoin link" on the booking.
          </p>
        </Card>

        <Field label="Editing scope">
          <Select fluid className="max-w-full" value={scope} onChange={(e) => setScope(e.target.value)}>
            <option value="">Default (all properties)</option>
            {properties.map((p) => (
              <option key={p.id} value={p.id}>{p.name}</option>
            ))}
          </Select>
        </Field>

        {data.touchpoints.map((tp) => (
          <TouchpointEditor
            key={`${scope}:${tp}`}
            touchpoint={tp as GuestTouchpoint}
            propertyId={scopePropertyId}
            own={byKey.get(`${scopePropertyId ?? "default"}:${tp}`)}
            fallback={scopePropertyId !== null ? byKey.get(`default:${tp}`) : undefined}
            suggestion={data.suggestions.find((s) => s.touchpoint === tp)}
            manual={data.manual_touchpoints.includes(tp as GuestTouchpoint)}
            placeholders={data.placeholders}
            onSaved={() => qc.invalidateQueries({ queryKey: ["guest-templates"] })}
          />
        ))}
      </div>
    </RentalsShell>
  );
}

function TouchpointEditor({
  touchpoint, propertyId, own, fallback, suggestion, manual, placeholders, onSaved,
}: {
  touchpoint: GuestTouchpoint;
  propertyId: number | null;
  /** The template stored for exactly this scope (may be undefined). */
  own: GuestMessageTemplate | undefined;
  /** On property scope: the default template this property inherits. */
  fallback: GuestMessageTemplate | undefined;
  /** The researched starting text for this touchpoint (Session 21). */
  suggestion: SuggestedGuestTemplate | undefined;
  /** Sent by hand from the booking rather than by the runner. */
  manual: boolean;
  placeholders: string[];
  onSaved: () => void;
}) {
  const toast = useToast();
  const editorRef = useRef<RichTextAreaHandle>(null);
  const editorRefDe = useRef<RichTextAreaHandle>(null);
  // RENT-FIN-3: these two send the suggested text while nobody saved one
  // (no migration seeds them), so the editor starts from what actually goes out.
  const fromSuggestion = SUGGESTED_FALLBACK.includes(touchpoint);
  // Editing an override starts from the inherited default as a working base.
  const base = own ?? fallback ?? (fromSuggestion ? suggestion : undefined);
  const [subject, setSubject] = useState(base?.subject ?? "");
  const [bodyHtml, setBodyHtml] = useState(base?.body_html ?? "");
  // GS-1: the German version, used for guests whose CRM contact is German.
  // Empty = they get the English text.
  const [subjectDe, setSubjectDe] = useState(base?.subject_de ?? "");
  const [bodyHtmlDe, setBodyHtmlDe] = useState(base?.body_html_de ?? "");
  const [lang, setLang] = useState<"en" | "de">("en");
  const [saving, setSaving] = useState(false);

  const inherits = propertyId !== null && !own;

  async function save() {
    if (!subject.trim()) {
      toast("Add a subject.", "error");
      return;
    }
    setSaving(true);
    try {
      await api.put("/guest-templates", {
        property_id: propertyId,
        touchpoint,
        subject: subject.trim(),
        body_html: bodyHtml,
        subject_de: subjectDe.trim() || null,
        body_html_de: bodyHtmlDe,
      });
      toast(propertyId !== null ? "Override saved." : "Default template saved.");
      onSaved();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save the template.", "error");
    } finally {
      setSaving(false);
    }
  }

  async function removeOwn() {
    if (!own) return;
    try {
      await api.delete(`/guest-templates/${own.id}`);
      toast(propertyId !== null
        ? "Override removed; this property inherits the default again."
        : "Default template removed.");
      setSubject(fallback?.subject ?? "");
      setBodyHtml(fallback?.body_html ?? "");
      setSubjectDe(fallback?.subject_de ?? "");
      setBodyHtmlDe(fallback?.body_html_de ?? "");
      onSaved();
    } catch {
      toast("Could not remove the template.", "error");
    }
  }

  return (
    <Card className="p-5 space-y-3">
      <div className="flex items-center justify-between gap-2 flex-wrap">
        <h2 className="text-sm font-semibold text-gray-900">
          {TOUCHPOINT_LABELS[touchpoint]}
          {(manual || touchpoint === "balance_reminder") && (
            <span className="text-xs font-normal text-gray-400 ml-2">
              you send this one from the booking
            </span>
          )}
          {touchpoint === "before_7d_beds" && (
            <span className="text-xs font-normal text-gray-400 ml-2">
              sent by itself, for units whose bed can be split
            </span>
          )}
        </h2>
        <span className="text-xs text-gray-400">
          {propertyId === null
            ? (own ? "Default template" : fromSuggestion
              ? "Not saved yet; the suggested text shown here is what goes out"
              : "Not set; this touchpoint cannot send until a template exists")
            : (own ? "Custom for this property" : (fallback ? "Inherits the default"
              : fromSuggestion ? "Inherits the suggested text" : "No default either; nothing would send"))}
        </span>
      </div>

      <div className="flex items-center gap-3 flex-wrap">
        <Segmented<"en" | "de">
          size="sm"
          ariaLabel="Language"
          value={lang}
          onChange={setLang}
          options={[
            { value: "en", label: "English" },
            { value: "de", label: bodyHtmlDe.replace(/<[^>]*>/g, "").trim() ? "German" : "German (empty)" },
          ]}
        />
        <span className="text-xs text-gray-400">
          {lang === "de"
            ? "For guests whose CRM contact is set to German. Leave empty to send them the English text."
            : "Default for every guest."}
        </span>
      </div>

      <Field label={lang === "de" ? "Subject (German)" : "Subject"}>
        {lang === "en" ? (
          <Input
            value={subject}
            onChange={(e) => setSubject(e.target.value)}
            placeholder="e.g. One week to go, {{guest_first_name}}!"
          />
        ) : (
          <Input
            value={subjectDe}
            onChange={(e) => setSubjectDe(e.target.value)}
            placeholder="e.g. Noch eine Woche, {{guest_first_name}}"
          />
        )}
      </Field>

      <div>
        <label className="block text-xs font-medium text-gray-500 mb-1.5">{lang === "de" ? "Body (German)" : "Body"}</label>
        {/* Both editors stay mounted and only one is shown: the rich-text
            editor owns its content once created, so swapping its value prop
            would not reliably replace what it shows. */}
        <div className={lang === "en" ? "" : "hidden"}>
          <RichTextArea ref={editorRef} value={bodyHtml} onChange={setBodyHtml} />
        </div>
        <div className={lang === "de" ? "" : "hidden"}>
          <RichTextArea ref={editorRefDe} value={bodyHtmlDe} onChange={setBodyHtmlDe} />
        </div>
        <div className="flex flex-wrap gap-1 mt-1.5">
          {placeholders.map((p) => (
            <button
              key={p}
              type="button"
              onClick={() => (lang === "de" ? editorRefDe : editorRef).current?.insertText(`{{${p}}}`)}
              // Twenty `{{placeholder}}` chips in a wrapped block, 25px tall
              // and 6px apart — the densest cluster left after the editor
              // toolbar, and inserting the wrong one silently writes the wrong
              // word into a mail that goes to a guest.
              className={cx(
                "text-xs bg-gray-100 hover:bg-gray-200 text-gray-600 rounded px-1.5 py-0.5",
                "inline-flex items-center justify-center",
                TOUCH_TARGET,
              )}
              title="Insert at the caret"
            >
              {`{{${p}}}`}
            </button>
          ))}
        </div>
      </div>

      <div className="flex items-center gap-3 flex-wrap">
        <span className={cx(ROW_LEAD, "text-xs text-gray-400")}>
          The team signature is appended automatically (Company settings).
        </span>
        {suggestion && (
          <Button
            size="sm"
            onClick={() => {
              setSubject(suggestion.subject);
              setBodyHtml(suggestion.body_html);
              setSubjectDe(suggestion.subject_de);
              setBodyHtmlDe(suggestion.body_html_de);
              toast("Suggested text loaded. Press Save to keep it.");
            }}
            title="Replace the editor contents with the suggested text"
          >
            Use suggested text
          </Button>
        )}
        {own && (
          <Button variant="danger-ghost" size="sm" onClick={removeOwn}>
            {propertyId !== null ? "Remove override" : "Remove template"}
          </Button>
        )}
        <Button variant="primary" size="sm" onClick={save} disabled={saving}>
          {saving ? "Saving…" : inherits ? "Save as override" : "Save"}
        </Button>
      </div>
    </Card>
  );
}
