import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Button, Card, CardBody, CardHeader, Field, Input, Textarea } from "@/components/ui";
import { BRANDING_QUERY_KEY, DEFAULT_ASSISTANT_NAME } from "@/lib/useInstanceBranding";

/** Settings → Instance → Assistant (ID-2, 2026-11-18).
 *
 *  Three instance values the AI needs to speak for THIS installation. Until
 *  ID-2 they were written into the code as instance A's: the bot's name, its
 *  two companies and its town. Empty is a valid answer for each: the assistant
 *  is then "Assistant" and the prompts say nothing about the business. */
const KEYS = {
  name: "assistant_name",
  about: "ai_business_about",
  place: "place_name",
} as const;
type Draft = Record<keyof typeof KEYS, string>;

interface SettingRow {
  key: string;
  value: string | null;
}

export default function AssistantCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<SettingRow[]>({
    queryKey: ["settings"],
    queryFn: () => api.get("/settings").then((r) => r.data),
  });
  const [draft, setDraft] = useState<Draft | null>(null);
  const [saving, setSaving] = useState(false);

  if (!data) return null;
  const read = (key: string) => data.find((s) => s.key === key)?.value ?? "";
  const current: Draft = { name: read(KEYS.name), about: read(KEYS.about), place: read(KEYS.place) };
  const value = draft ?? current;
  const changed = (Object.keys(KEYS) as (keyof Draft)[]).filter((k) => value[k].trim() !== current[k].trim());
  const shownName = value.name.trim() || DEFAULT_ASSISTANT_NAME;

  async function save() {
    setSaving(true);
    try {
      // One PUT per changed value; the name is checked by the server (one word).
      for (const k of changed) {
        await api.put(`/settings/${KEYS[k]}`, { value: value[k].trim() });
      }
      await qc.invalidateQueries({ queryKey: ["settings"] });
      await qc.invalidateQueries({ queryKey: BRANDING_QUERY_KEY });
      setDraft(null);
      toast("Saved. The next answer uses the new values.", "success");
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save.", "error");
    } finally {
      setSaving(false);
    }
  }

  const set = (k: keyof Draft) => (e: { target: { value: string } }) =>
    setDraft({ ...value, [k]: e.target.value });

  return (
    <Card>
      <CardHeader
        title="Assistant"
        subtitle="What the assistant in Streams is called, and what the AI says about the business when it writes."
        actions={
          <Button variant="primary" onClick={save} disabled={changed.length === 0 || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody className="space-y-4">
        <Field
          label="Name"
          htmlFor="assistant-name"
          hint={`One word. People ask it in a channel with @${shownName.toLowerCase()}. Empty means "${DEFAULT_ASSISTANT_NAME}".`}
        >
          <Input
            id="assistant-name"
            value={value.name}
            onChange={set("name")}
            placeholder={DEFAULT_ASSISTANT_NAME}
            maxLength={32}
          />
        </Field>
        <Field
          label="About the business"
          htmlFor="assistant-about"
          hint="One sentence: who the companies are, what they do, where. Used in the channel assistant and in mail drafts. Empty means the AI is told nothing about the business."
        >
          <Textarea
            id="assistant-about"
            rows={2}
            value={value.about}
            onChange={set("about")}
            placeholder="e.g. Example Lodge Ltd, a guest farm in the hills"
          />
        </Field>
        <Field
          label="Place"
          htmlFor="assistant-place"
          hint="The town or area, as a reader would name it. Kept as it is in translations and named in one closing line of blog drafts. Empty leaves both out."
        >
          <Input id="assistant-place" value={value.place} onChange={set("place")} placeholder="e.g. the town's name" />
        </Field>
      </CardBody>
    </Card>
  );
}
