import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import type { WebsiteSettings } from "@/lib/types";
import { Badge, Button, Card, CardBody, CardHeader, Field, Input } from "@/components/ui";

/** Settings → Instance → Company website (tenant B-WEB-1).
 *
 *  Where the blog goes (a GitHub repository, by pull request), where the ERP
 *  reads it back (`<site>/blog/feed.json`), and where public pictures for
 *  Instagram and X are uploaded (an FTP account restricted to one folder).
 *
 *  The token and the FTP password are PASTED, never typed (CLAUDE.md §3), are
 *  stored encrypted, and never come back: the card only says whether one is
 *  set. Leaving a secret field empty keeps the stored value. */
type Plain = "base_url" | "repo" | "ftp_host" | "ftp_user" | "ftp_dir" | "media_base_url";
const PLAIN: Plain[] = ["base_url", "repo", "ftp_host", "ftp_user", "ftp_dir", "media_base_url"];

export default function WebsiteCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<WebsiteSettings>({
    queryKey: ["settings-website"],
    queryFn: () => api.get("/settings/website").then((r) => r.data),
  });
  const [draft, setDraft] = useState<Partial<Record<Plain, string>>>({});
  const [token, setToken] = useState("");
  const [ftpPassword, setFtpPassword] = useState("");
  const [saving, setSaving] = useState(false);

  if (!data) return null;
  const value = (k: Plain) => draft[k] ?? data[k];
  const changed = PLAIN.filter((k) => draft[k] !== undefined && draft[k] !== data[k]);
  const dirty = changed.length > 0 || token !== "" || ftpPassword !== "";

  async function save() {
    setSaving(true);
    try {
      const body: Record<string, string> = {};
      for (const k of changed) body[k] = (draft[k] ?? "").trim();
      if (token) body.github_token = token.trim();
      if (ftpPassword) body.ftp_password = ftpPassword.trim();
      const { data: saved } = await api.put<WebsiteSettings>("/settings/website", body);
      qc.setQueryData(["settings-website"], saved);
      setDraft({});
      setToken("");
      setFtpPassword("");
      toast("Company website saved.", "success");
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save.", "error");
    } finally {
      setSaving(false);
    }
  }

  async function clearSecret(field: "github_token" | "ftp_password") {
    const { data: saved } = await api.put<WebsiteSettings>("/settings/website", { [field]: "" });
    qc.setQueryData(["settings-website"], saved);
    toast("Removed.", "success");
  }

  const input = (k: Plain, id: string, placeholder?: string) => (
    <Input
      id={id}
      value={value(k)}
      placeholder={placeholder}
      onChange={(e) => setDraft({ ...draft, [k]: e.target.value })}
    />
  );

  return (
    <Card>
      <CardHeader
        title="Company website"
        subtitle="Blog posts go to the site's GitHub repository as a pull request; merging it publishes. The ERP reads the published posts back from the site's blog feed. Public pictures for Instagram and X are uploaded to one folder on the web server."
        actions={
          <Button variant="primary" onClick={save} disabled={!dirty || saving}>
            {saving ? "Saving…" : "Save"}
          </Button>
        }
      />
      <CardBody className="space-y-5">
        {data.undecryptable.length > 0 && (
          <p className="text-sm text-red-600">
            A stored secret cannot be read on this machine ({data.undecryptable.join(", ")}). Paste it again.
          </p>
        )}
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Site address" hint="Where /blog/feed.json is served." htmlFor="web-base">
            {input("base_url", "web-base", "https://example.org")}
          </Field>
          <Field label="GitHub repository" hint="owner/name" htmlFor="web-repo">
            {input("repo", "web-repo", "my-org/my-site")}
          </Field>
          <Field
            label="GitHub token"
            hint="Fine-grained, this repository only: Contents and Pull requests, read and write. Paste it; empty keeps the stored one."
            htmlFor="web-token"
          >
            <div className="flex items-center gap-2">
              <Input
                id="web-token"
                type="password"
                autoComplete="off"
                value={token}
                placeholder={data.github_token_set ? "Stored" : "Not set"}
                onChange={(e) => setToken(e.target.value)}
              />
              {data.github_token_set && (
                <Button variant="ghost" size="sm" onClick={() => void clearSecret("github_token")}>
                  Remove
                </Button>
              )}
            </div>
          </Field>
          <div className="flex items-end">
            <Badge tone={data.github_token_set && data.repo ? "success" : "neutral"}>
              {data.github_token_set && data.repo ? "Blog publishing ready" : "Blog publishing off"}
            </Badge>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 border-t border-border pt-4 sm:grid-cols-2">
          <Field label="Picture upload: FTP host" hint="Explicit FTPS (TLS) on port 21." htmlFor="web-ftp-host">
            {input("ftp_host", "web-ftp-host")}
          </Field>
          <Field label="FTP user" hint="An account restricted to the picture folder." htmlFor="web-ftp-user">
            {input("ftp_user", "web-ftp-user")}
          </Field>
          <Field label="FTP password" hint="Paste it; empty keeps the stored one." htmlFor="web-ftp-pw">
            <div className="flex items-center gap-2">
              <Input
                id="web-ftp-pw"
                type="password"
                autoComplete="off"
                value={ftpPassword}
                placeholder={data.ftp_password_set ? "Stored" : "Not set"}
                onChange={(e) => setFtpPassword(e.target.value)}
              />
              {data.ftp_password_set && (
                <Button variant="ghost" size="sm" onClick={() => void clearSecret("ftp_password")}>
                  Remove
                </Button>
              )}
            </div>
          </Field>
          <Field label="Folder on the server" hint="Relative to the account's home; empty if the account starts there." htmlFor="web-ftp-dir">
            {input("ftp_dir", "web-ftp-dir")}
          </Field>
          <Field
            label="Public address of that folder"
            hint="Instagram and X fetch the pictures from here."
            htmlFor="web-media-base"
            className="sm:col-span-2"
          >
            {input("media_base_url", "web-media-base", "https://example.org/erp-media")}
          </Field>
        </div>
      </CardBody>
    </Card>
  );
}
