import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { InvitationEmail } from "@/lib/types";
import { Badge, Button, Field, Input, TOUCH_TARGET, cx } from "@/components/ui";
import RichTextArea, { type RichTextAreaHandle } from "@/components/rentals/RichTextArea";

/** The welcome mail new colleagues get (Session 24-ONB).
 *
 *  the operator asked for it on the day the first two were invited: "die
 *  invitation-email bearbeitbar machen, ich kenne das aus vielen saas
 *  lösungen". Same editor and same shape as the guest templates, because it is
 *  the same job — a text with `{{placeholders}}` that somebody who is not a
 *  developer needs to be able to change.
 *
 *  Two things are deliberately not in this editor:
 *
 *  - **The password link.** The mail always ends with the button and a
 *    copy-paste fallback, appended after the body the way the guest mails
 *    append the team signature. An invitation that lost its link is a
 *    colleague who cannot get in, so it is made impossible rather than
 *    validated against.
 *  - **The styling.** The shell owns it, so a saved text cannot arrive looking
 *    broken in a mail client.
 */
export default function InvitationEmailSection() {
  const qc = useQueryClient();
  const editorRef = useRef<RichTextAreaHandle>(null);
  const [subject, setSubject] = useState("");
  const [bodyHtml, setBodyHtml] = useState("");
  const [dirty, setDirty] = useState(false);
  const [showPreview, setShowPreview] = useState(false);
  const [message, setMessage] = useState<{ type: "success" | "error"; text: string } | null>(null);

  const { data, isLoading } = useQuery<InvitationEmail>({
    queryKey: ["invitation-email"],
    queryFn: () => api.get("/settings/invitation-email").then((r) => r.data),
  });

  // Only seed the editor while it is untouched — a background refetch must not
  // overwrite half-typed copy.
  useEffect(() => {
    if (!data || dirty) return;
    setSubject(data.subject);
    setBodyHtml(data.body_html);
  }, [data, dirty]);

  const save = useMutation({
    mutationFn: () =>
      api
        .put("/settings/invitation-email", { subject, body_html: bodyHtml })
        .then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["invitation-email"] });
      setDirty(false);
      setMessage({ type: "success", text: "Saved. New invitations use this text." });
    },
    onError: (err) => {
      const detail = axios.isAxiosError(err) ? err.response?.data?.detail : null;
      setMessage({ type: "error", text: detail || "Could not save." });
    },
  });

  const reset = useMutation({
    mutationFn: () => api.delete("/settings/invitation-email").then((r) => r.data),
    onSuccess: (fresh: InvitationEmail) => {
      qc.invalidateQueries({ queryKey: ["invitation-email"] });
      setSubject(fresh.subject);
      setBodyHtml(fresh.body_html);
      setDirty(false);
      setMessage({ type: "success", text: "Back to the suggested text." });
    },
  });

  if (isLoading || !data) {
    return <p className="text-sm text-gray-400">Loading…</p>;
  }

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <h2 className="text-base font-semibold text-gray-800">Invitation email</h2>
          <p className="text-sm text-gray-500 mt-1">
            What a new colleague receives. The password button and its fallback
            link are added automatically at the end, so they cannot go missing.
          </p>
        </div>
        <Badge tone={data.customised ? "accent" : "neutral"}>
          {data.customised ? "Customised" : "Suggested text"}
        </Badge>
      </div>

      <Field label="Subject">
        <Input
          value={subject}
          onChange={(e) => {
            setSubject(e.target.value);
            setDirty(true);
          }}
          placeholder="Welcome to OpenBackoffice"
        />
      </Field>

      <div>
        <label className="block text-xs font-medium text-gray-500 mb-1.5">Body</label>
        <RichTextArea
          ref={editorRef}
          value={bodyHtml}
          onChange={(html) => {
            setBodyHtml(html);
            setDirty(true);
          }}
          minHeightClass="min-h-64"
        />
        <div className="flex flex-wrap gap-1 mt-1.5">
          {data.placeholders.map((p) => (
            <button
              key={p}
              type="button"
              onClick={() => editorRef.current?.insertText(`{{${p}}}`)}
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

      {message && (
        <p
          className={cx(
            "text-sm",
            message.type === "success" ? "text-green-600" : "text-red-600",
          )}
        >
          {message.text}
        </p>
      )}

      <div className="flex items-center gap-3 flex-wrap">
        <Button size="sm" onClick={() => setShowPreview((v) => !v)}>
          {showPreview ? "Hide preview" : "Preview"}
        </Button>
        <span className="flex-1" />
        {data.customised && (
          <Button
            variant="danger-ghost"
            size="sm"
            onClick={() => reset.mutate()}
            disabled={reset.isPending}
            title="Drop the saved text and go back to the one shipped with the app"
          >
            Reset to suggested
          </Button>
        )}
        <Button
          size="sm"
          onClick={() => {
            setSubject(data.suggested_subject);
            setBodyHtml(data.suggested_body_html);
            setDirty(true);
            setMessage({ type: "success", text: "Suggested text loaded. Press Save to keep it." });
          }}
          title="Replace the editor contents with the suggested text"
        >
          Use suggested text
        </Button>
        <Button
          variant="primary"
          size="sm"
          onClick={() => save.mutate()}
          disabled={save.isPending || !dirty}
        >
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </div>

      {showPreview && (
        <div>
          <p className="text-xs text-gray-500 mb-1.5">
            Rendered by the same code that sends, with example values. Save
            first to preview your edits.
          </p>
          {/* srcDoc, not dangerouslySetInnerHTML: the mail carries its own
              <style>, and injecting that into the settings page would leak
              rules like `a { color: … }` into the whole app. An iframe is the
              only way to show a mail as a mail. */}
          <iframe
            title="Invitation email preview"
            srcDoc={data.preview_html}
            sandbox=""
            className="w-full h-96 rounded-lg border border-gray-300 bg-white"
          />
        </div>
      )}
    </div>
  );
}
