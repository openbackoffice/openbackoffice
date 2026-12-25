import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import type { SocialSettings } from "@/lib/types";
import { Badge, Button, Card, CardBody, CardHeader, Field, Input } from "@/components/ui";
import { EnvNotice, SecretField, UnreadableNotice, errorText } from "@/components/settings/credentialFields";

/** Settings → Instance → Social channels (CRED-UI-1).
 *
 *  What the content catalogue reads Facebook, Instagram and X with. Five
 *  secrets, pasted, stored encrypted, never returned; three ids, shown. */
type Id = "facebook_page_id" | "instagram_account_id" | "x_user_id";
type Secret = "facebook_token" | "x_api_key" | "x_api_secret" | "x_access_token" | "x_access_secret";
const IDS: Id[] = ["facebook_page_id", "instagram_account_id", "x_user_id"];
const LABELS: Record<Id | Secret, string> = {
  facebook_page_id: "Facebook page ID",
  facebook_token: "Facebook access token",
  instagram_account_id: "Instagram account ID",
  x_api_key: "X API key",
  x_api_secret: "X API key secret",
  x_access_token: "X access token",
  x_access_secret: "X access token secret",
  x_user_id: "X user ID",
};
const label = (field: string) => LABELS[field as Id | Secret] ?? field;
const QUERY_KEY = ["settings-social"];

export default function SocialCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<SocialSettings>({
    queryKey: QUERY_KEY,
    queryFn: () => api.get("/settings/social").then((r) => r.data),
  });
  const [ids, setIds] = useState<Partial<Record<Id, string>>>({});
  const [secrets, setSecrets] = useState<Partial<Record<Secret, string>>>({});
  const [busy, setBusy] = useState(false);

  if (!data) return null;
  const body: Partial<Record<Id | Secret, string>> = {};
  for (const k of IDS) {
    const value = ids[k]?.trim();
    if (value !== undefined && value !== data[k]) body[k] = value;
  }
  for (const [k, v] of Object.entries(secrets) as [Secret, string][]) if (v.trim()) body[k] = v.trim();

  async function send(call: () => Promise<{ data: SocialSettings }>, done: string): Promise<boolean> {
    setBusy(true);
    try {
      qc.setQueryData(QUERY_KEY, (await call()).data);
      void qc.invalidateQueries({ queryKey: ["instance"] });
      toast(done, "success");
      return true;
    } catch (err) {
      toast(errorText(err, "Could not save."), "error");
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (await send(() => api.put("/settings/social", body), "Social channels saved.")) {
      setIds({});
      setSecrets({});
    }
  }

  const id = (k: Id, hint: string) => (
    <Field label={LABELS[k]} hint={hint} htmlFor={`social-${k}`}>
      <Input
        id={`social-${k}`}
        inputMode="numeric"
        value={ids[k] ?? data[k]}
        onChange={(e) => setIds({ ...ids, [k]: e.target.value })}
      />
    </Field>
  );
  const secret = (k: Secret, hint?: string) => (
    <SecretField
      id={`social-${k}`}
      label={LABELS[k]}
      hint={hint}
      value={secrets[k] ?? ""}
      isSet={data[`${k}_set`]}
      disabled={busy}
      onChange={(value) => setSecrets({ ...secrets, [k]: value })}
      onRemove={() => void send(() => api.put("/settings/social", { [k]: "" }), `${LABELS[k]} removed.`)}
    />
  );

  return (
    <Card>
      <CardHeader
        title="Social channels"
        subtitle="Reads your own published posts on Facebook, Instagram and X back into the content catalogue. Paste the secrets; an empty field keeps the stored one."
        actions={
          <Button variant="primary" onClick={() => void save()} disabled={Object.keys(body).length === 0 || busy}>
            {busy ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody className="space-y-5">
        <UnreadableNotice fields={data.undecryptable.map(label)} />
        <EnvNotice
          fields={data.from_env.map(label)}
          disabled={busy}
          onMove={() =>
            void send(
              () => api.post("/settings/social/adopt-env"),
              "Moved. The CONTENT_FACEBOOK_, CONTENT_INSTAGRAM_ and CONTENT_X_ lines in the server's .env can be deleted.",
            )
          }
        />

        <section className="space-y-4">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-medium text-gray-900">Facebook and Instagram</h3>
            <Badge tone={data.meta_configured ? "success" : "neutral"}>{data.meta_configured ? "Set up" : "Not set up"}</Badge>
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            {id("facebook_page_id", "The numeric id, not the page's name.")}
            {id("instagram_account_id", "The business account linked to the page. Empty leaves Instagram out.")}
            {secret("facebook_token", "A system user token from Meta Business Settings that can read the page.")}
          </div>
        </section>

        <section className="space-y-4 border-t border-border pt-4">
          <div className="flex items-center gap-2">
            <h3 className="text-sm font-medium text-gray-900">X</h3>
            <Badge tone={data.x_configured ? "success" : "neutral"}>{data.x_configured ? "Set up" : "Not set up"}</Badge>
          </div>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            {secret("x_api_key", "From the X developer portal, Keys and tokens. X needs all five values.")}
            {secret("x_api_secret")}
            {secret("x_access_token")}
            {secret("x_access_secret")}
            {id("x_user_id", "The numeric id, not the handle.")}
          </div>
        </section>
      </CardBody>
    </Card>
  );
}
