import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Button, Card, CardBody, CardHeader, Field, Textarea } from "@/components/ui";

/** Settings → Instance → Meeting transcription vocabulary (MEET-1 feedback D,
 *  the operator 2026-10-16).
 *
 *  Places, company and product names whisper should spell right on THIS
 *  installation (step 0: a place and Kaaimans were wrong in every model). An
 *  instance value, `meeting_vocabulary`, comma-separated; the contact's name,
 *  its company and the participants are added per recording on their own.
 *  Until this card the value could only be changed through the API. */
const KEY = "meeting_vocabulary";

interface SettingRow {
  key: string;
  value: string | null;
}

export default function MeetingVocabularyCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<SettingRow[]>({
    queryKey: ["settings"],
    queryFn: () => api.get("/settings").then((r) => r.data),
  });
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  if (!data) return null;
  const current = data.find((s) => s.key === KEY)?.value ?? "";
  const value = draft ?? current;
  const dirty = draft !== null && draft !== current;
  const words = value.split(/[,;\n]+/).map((w) => w.trim()).filter(Boolean);

  async function save() {
    setSaving(true);
    try {
      // One comma-separated line, whatever was typed: the pipeline splits on
      // commas, semicolons and newlines alike, but the stored form stays tidy.
      await api.put(`/settings/${KEY}`, { value: words.join(", ") });
      await qc.invalidateQueries({ queryKey: ["settings"] });
      setDraft(null);
      toast("Saved. The next transcription uses the new words.", "success");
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
        title="Meeting transcription vocabulary"
        subtitle="Places, company and product names the transcription should spell right. The contact, its company and the participants are added for each recording automatically."
        actions={
          <Button variant="primary" onClick={save} disabled={!dirty || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody>
        <Field
          label="Words"
          hint={`${words.length} word${words.length === 1 ? "" : "s"}. Separate them with commas. Empty means only the names from the recording itself.`}
          htmlFor="meeting-vocabulary"
        >
          <Textarea
            id="meeting-vocabulary"
            rows={3}
            value={value}
            onChange={(e) => setDraft(e.target.value)}
            placeholder="e.g. place names, the company name, product names"
          />
        </Field>
      </CardBody>
    </Card>
  );
}
