import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { MailAccountDetail, MailAccountTestResult, TenantBasic } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Badge, Button, Input, Select, cx } from "@/components/ui";

// Session 18 — mailbox administration.
//
// One component, two homes, because the difference is one field: Company
// Settings → Integrations manages the SHARED mailboxes (admin only, the operator’s
// "im admin-bereich mit credentials bespielt werden können"), Settings →
// Profile manages the user's own. The backend enforces that split; this
// component only decides which form fields to show.
//
// Passwords are write-only throughout. The API never returns one, so an empty
// password field means "keep what is stored" — spelled out on screen, because
// a blank field that silently means "unchanged" is otherwise indistinguishable
// from one that means "clear it".

type Scope = "company" | "personal";

interface Props {
  scope: Scope;
  /** Companies the user may pick for a new mailbox. */
  tenants: TenantBasic[];
}

interface FormState {
  tenant_id: number | "";
  address: string;
  display_name: string;
  reply_to: string;
  imap_host: string;
  imap_port: number;
  imap_user: string;
  imap_password: string;
  smtp_host: string;
  smtp_port: number;
  smtp_user: string;
  smtp_password: string;
  active: boolean;
  hidden_in_mail_module: boolean;
}

function emptyForm(tenantId: number | ""): FormState {
  return {
    tenant_id: tenantId,
    address: "",
    display_name: "",
    reply_to: "",
    imap_host: "",
    imap_port: 993,
    imap_user: "",
    imap_password: "",
    smtp_host: "",
    smtp_port: 465,
    smtp_user: "",
    smtp_password: "",
    active: true,
    hidden_in_mail_module: false,
  };
}

function formFrom(account: MailAccountDetail): FormState {
  return {
    tenant_id: account.tenant_id ?? "",
    address: account.address,
    display_name: account.display_name,
    reply_to: account.reply_to ?? "",
    imap_host: account.imap_host,
    imap_port: account.imap_port,
    imap_user: account.imap_user,
    imap_password: "",
    smtp_host: account.smtp_host,
    smtp_port: account.smtp_port,
    smtp_user: account.smtp_user,
    smtp_password: "",
    active: account.active,
    hidden_in_mail_module: account.hidden_in_mail_module,
  };
}

function errorText(err: unknown, fallback: string): string {
  if (axios.isAxiosError(err)) {
    const detail = err.response?.data?.detail;
    if (typeof detail === "string") return detail;
  }
  return fallback;
}

function MailboxForm({
  scope,
  tenants,
  initial,
  existing,
  onCancel,
  onSaved,
}: {
  scope: Scope;
  tenants: TenantBasic[];
  initial: FormState;
  existing: MailAccountDetail | null;
  onCancel: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const [form, setForm] = useState<FormState>(initial);
  const [saving, setSaving] = useState(false);

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((f) => ({ ...f, [key]: value }));
  }

  /** Filling in the address fills the two login fields too — they are the same
   *  string on every host these mailboxes live on, and typing it three times is
   *  three chances to typo one of them. Both stay editable. */
  function setAddress(value: string) {
    setForm((f) => ({
      ...f,
      address: value,
      imap_user: f.imap_user === "" || f.imap_user === f.address ? value : f.imap_user,
      smtp_user: f.smtp_user === "" || f.smtp_user === f.address ? value : f.smtp_user,
    }));
  }

  async function save() {
    if (!form.address.includes("@")) {
      toast("Enter the full mailbox address.", "error");
      return;
    }
    if (form.tenant_id === "") {
      toast("Pick the company this mailbox belongs to.", "error");
      return;
    }
    setSaving(true);
    try {
      if (existing) {
        // Send passwords only when typed: an empty field keeps the stored one.
        const payload: Record<string, unknown> = {
          address: form.address,
          display_name: form.display_name,
          // Always sent, unlike the passwords: "" is a meaningful value here
          // (clear the header), not "keep what is stored".
          reply_to: form.reply_to,
          imap_host: form.imap_host,
          imap_port: form.imap_port,
          imap_user: form.imap_user,
          smtp_host: form.smtp_host,
          smtp_port: form.smtp_port,
          smtp_user: form.smtp_user,
          active: form.active,
          hidden_in_mail_module: form.hidden_in_mail_module,
        };
        if (form.imap_password) payload.imap_password = form.imap_password;
        if (form.smtp_password) payload.smtp_password = form.smtp_password;
        await api.patch(`/mail/accounts/${existing.config_id}`, payload);
        toast("Mailbox updated.");
      } else {
        await api.post("/mail/accounts", { ...form, scope, tenant_id: Number(form.tenant_id) });
        toast("Mailbox added. Test the connection before relying on it.");
      }
      onSaved();
    } catch (err) {
      toast(errorText(err, "Could not save the mailbox."), "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="border border-border rounded-lg p-4 space-y-4 bg-card-raised">
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(13rem,100%),1fr))] gap-3">
        <label className="space-y-1">
          <span className="text-xs text-gray-500">Mailbox address</span>
          <Input
            type="email"
            value={form.address}
            onChange={(e) => setAddress(e.target.value)}
            placeholder="info@example.com"
          />
        </label>
        <label className="space-y-1">
          <span className="text-xs text-gray-500">Sender name</span>
          <Input
            type="text"
            value={form.display_name}
            onChange={(e) => set("display_name", e.target.value)}
            placeholder="Company name"
          />
        </label>
        <label className="space-y-1 col-span-full">
          {/* MK-3. Empty is the normal state and means "no Reply-To header at
              all", so replies go to the mailbox itself. It matters for a
              send-only mailbox that nothing polls — the newsletter address —
              where a reply would otherwise land where nobody looks. Per
              mailbox: filling it in here changes nothing for any other one. */}
          <span className="text-xs text-gray-500">Send replies to</span>
          <Input
            type="text"
            value={form.reply_to}
            onChange={(e) => set("reply_to", e.target.value)}
            placeholder="Leave empty to receive replies at this address"
          />
          <span className="text-xs text-gray-400">
            Only needed for a mailbox nobody reads, such as a send-only
            newsletter address.
          </span>
        </label>
        <label className="space-y-1 col-span-full">
          <span className="text-xs text-gray-500">Company</span>
          {existing ? (
            // The key is derived from the company and is stamped on every mail
            // row; moving a mailbox would silently re-attribute its history.
            <p className="text-sm text-gray-700 py-1.5">
              {tenants.find((t) => t.id === form.tenant_id)?.display_name ?? "—"}
              <span className="text-xs text-gray-400 ml-2">
                fixed after creation, like a company on an invoice
              </span>
            </p>
          ) : (
            <Select
              value={String(form.tenant_id)}
              onChange={(e) => set("tenant_id", e.target.value === "" ? "" : Number(e.target.value))}
            >
              <option value="">Pick a company…</option>
              {tenants.map((t) => (
                <option key={t.id} value={t.id}>{t.display_name}</option>
              ))}
            </Select>
          )}
        </label>
      </div>

      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(13rem,100%),1fr))] gap-4">
        <fieldset className="min-w-0 space-y-2">
          <legend className="text-xs font-medium text-gray-700 mb-1">Incoming (IMAP)</legend>
          <Input
            type="text"
            value={form.imap_host}
            onChange={(e) => set("imap_host", e.target.value)}
            placeholder="Host, e.g. mail.example.com"
          />
          <div className="flex flex-wrap gap-2">
            <Input
              type="text"
              fluid
              className="flex-1 min-w-32"
              value={form.imap_user}
              onChange={(e) => set("imap_user", e.target.value)}
              placeholder="Username"
            />
            <Input
              type="number"
              value={form.imap_port}
              onChange={(e) => set("imap_port", Number(e.target.value))}
              fluid
              className="w-24"
              aria-label="IMAP port"
            />
          </div>
          <Input
            type="password"
            autoComplete="new-password"
            value={form.imap_password}
            onChange={(e) => set("imap_password", e.target.value)}
            placeholder={existing?.imap_password_set ? "Stored, leave blank to keep" : "Password"}
          />
        </fieldset>

        <fieldset className="min-w-0 space-y-2">
          <legend className="text-xs font-medium text-gray-700 mb-1">Outgoing (SMTP)</legend>
          <Input
            type="text"
            value={form.smtp_host}
            onChange={(e) => set("smtp_host", e.target.value)}
            placeholder="Host"
          />
          <div className="flex flex-wrap gap-2">
            <Input
              type="text"
              fluid
              className="flex-1 min-w-32"
              value={form.smtp_user}
              onChange={(e) => set("smtp_user", e.target.value)}
              placeholder="Username"
            />
            <Input
              type="number"
              value={form.smtp_port}
              onChange={(e) => set("smtp_port", Number(e.target.value))}
              fluid
              className="w-24"
              aria-label="SMTP port"
            />
          </div>
          <Input
            type="password"
            autoComplete="new-password"
            value={form.smtp_password}
            onChange={(e) => set("smtp_password", e.target.value)}
            placeholder={existing?.smtp_password_set ? "Stored, leave blank to keep" : "Password"}
          />
        </fieldset>
      </div>

      <p className="text-xs text-gray-400">
        Port 465 uses implicit TLS, 587 upgrades with STARTTLS. Certificates are verified either way,
        so a mail server with a broken certificate is refused rather than trusted.
      </p>

      {/* MK-2 Teil B. NOT an off switch, and the difference is worth the
          sentence on screen: the mailbox keeps working, it just stops appearing
          where somebody could pick it by mistake. The case it was built for is
          the newsletter mailbox, which can send and would otherwise sit in the
          composer's From: list next to the invoice address. */}
      <label className="flex items-start gap-2 text-xs text-gray-500">
        <input
          type="checkbox"
          className="mt-0.5"
          checked={form.hidden_in_mail_module}
          onChange={(e) => set("hidden_in_mail_module", e.target.checked)}
        />
        <span>
          Hide in the Mail module
          <span className="block text-gray-400">
            Keeps it out of the mailbox switcher and out of the sender list when
            writing a mail. It stays fully usable for whatever picks it by name,
            such as the newsletter.
          </span>
        </span>
      </label>

      <div className="flex items-center gap-3">
        <label className="flex items-center gap-2 text-xs text-gray-500">
          <input
            type="checkbox"
            checked={form.active}
            onChange={(e) => set("active", e.target.checked)}
          />
          Active
        </label>
        <Button className="ml-auto" onClick={onCancel} disabled={saving}>Cancel</Button>
        <Button variant="primary" onClick={save} disabled={saving}>
          {saving ? "Saving…" : existing ? "Save changes" : "Add mailbox"}
        </Button>
      </div>
    </div>
  );
}

function MailboxCard({
  account,
  tenants,
  scope,
  onChanged,
}: {
  account: MailAccountDetail;
  tenants: TenantBasic[];
  scope: Scope;
  onChanged: () => void;
}) {
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [result, setResult] = useState<MailAccountTestResult | null>(null);

  const test = useMutation({
    mutationFn: () =>
      api.post<MailAccountTestResult>(`/mail/accounts/${account.config_id}/test`).then((r) => r.data),
    onSuccess: setResult,
    onError: (err) => toast(errorText(err, "Connection test failed to run."), "error"),
  });

  async function remove() {
    const ok = window.confirm(
      `Remove ${account.address}?\n\nIts mails stay — only the connection is removed, and adding ` +
      `the mailbox back for the same company picks them up again.`,
    );
    if (!ok) return;
    try {
      await api.delete(`/mail/accounts/${account.config_id}`);
      toast("Mailbox removed.");
      onChanged();
    } catch (err) {
      toast(errorText(err, "Could not remove the mailbox."), "error");
    }
  }

  if (editing) {
    return (
      <MailboxForm
        scope={scope}
        tenants={tenants}
        initial={formFrom(account)}
        existing={account}
        onCancel={() => setEditing(false)}
        onSaved={() => { setEditing(false); onChanged(); }}
      />
    );
  }

  // A mailbox still configured in the environment (Session 7's .env path).
  // Shown, but not editable here — its credentials live in a file on the
  // server. The card says how to bring it under one roof.
  if (account.source === "env") {
    return (
      <div className="border border-dashed border-border rounded-lg p-4 space-y-2">
        <div className="flex items-start gap-2 flex-wrap">
          <div className="min-w-0">
            <p className="text-sm font-medium text-gray-900 truncate">{account.address}</p>
            <p className="text-xs text-gray-400">
              {account.display_name}
              {account.tenant_display_name && ` · ${account.tenant_display_name}`}
            </p>
          </div>
          <div className="flex items-center gap-1.5 ml-auto flex-wrap">
            <Badge tone="warning">From the server environment</Badge>
            <Badge tone={account.can_receive ? "success" : "neutral"}>
              {account.can_receive ? "Receives" : "No IMAP"}
            </Badge>
            <Badge tone={account.can_send ? "success" : "neutral"}>
              {account.can_send ? "Sends" : "No SMTP"}
            </Badge>
          </div>
        </div>
        <p className="text-xs text-gray-500">
          This mailbox is configured in the deployment's <code>.env</code> file, not here.
          Add it below with the same company to manage it in the app; the entry you create
          takes over, and the environment keys can then be removed.
        </p>
      </div>
    );
  }

  return (
    <div className="border border-border rounded-lg p-4 space-y-2">
      <div className="flex items-start gap-2 flex-wrap">
        <div className="min-w-0">
          <p className="text-sm font-medium text-gray-900 truncate">{account.address}</p>
          <p className="text-xs text-gray-400">
            {account.display_name}
            {account.tenant_display_name && ` · ${account.tenant_display_name}`}
          </p>
        </div>
        <div className="flex items-center gap-1.5 ml-auto flex-wrap">
          {!account.active && <Badge tone="warning">Inactive</Badge>}
          {!account.credentials_readable && <Badge tone="danger">Credentials unreadable</Badge>}
          <Badge tone={account.can_receive ? "success" : "neutral"}>
            {account.can_receive ? "Receives" : "No IMAP"}
          </Badge>
          <Badge tone={account.can_send ? "success" : "neutral"}>
            {account.can_send ? "Sends" : "No SMTP"}
          </Badge>
        </div>
      </div>

      {result && (
        <div className="text-xs space-y-1">
          <p className={cx(result.imap_ok ? "text-emerald-600" : "text-red-600")}>
            IMAP: {result.imap_ok ? "logged in" : result.imap_error}
          </p>
          <p className={cx(result.smtp_ok ? "text-emerald-600" : "text-red-600")}>
            SMTP: {result.smtp_ok ? "logged in" : result.smtp_error}
          </p>
        </div>
      )}

      <div className="flex items-center gap-2">
        <Button size="sm" onClick={() => test.mutate()} disabled={test.isPending}>
          {test.isPending ? "Testing…" : "Test connection"}
        </Button>
        <Button size="sm" onClick={() => { setResult(null); setEditing(true); }}>Edit</Button>
        <Button variant="danger-ghost" size="sm" className="ml-auto" onClick={remove}>Remove</Button>
      </div>
    </div>
  );
}

export default function MailAccountsSection({ scope, tenants }: Props) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);

  const { data: accounts = [], isLoading } = useQuery<MailAccountDetail[]>({
    queryKey: ["mail-accounts-manage", scope],
    queryFn: () => api.get("/mail/accounts/manage", { params: { scope } }).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["mail-accounts-manage", scope] });
    qc.invalidateQueries({ queryKey: ["mail-accounts"] });
    qc.invalidateQueries({ queryKey: ["mail-inbox"] });
  }

  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-base font-medium text-gray-900">
          {scope === "company" ? "Company mailboxes" : "My mailbox"}
        </h3>
        <p className="text-xs text-gray-500 mt-1">
          {scope === "company" ? (
            <>
              Shared mailboxes such as info@. Everyone who has access to the company sees this mail,
              and a reply by one of you shows as answered for all. Credentials are stored encrypted.
            </>
          ) : (
            <>
              Your own address at one of the companies. Only you see its mail; nobody else, including
              admins. Ask whoever manages the mail server for the credentials.
            </>
          )}
        </p>
      </div>

      {isLoading && <p className="text-xs text-gray-400">Loading…</p>}

      {!isLoading && accounts.length === 0 && !adding && (
        <p className="text-xs text-gray-400">
          {scope === "company"
            ? "No company mailbox configured yet."
            : "You have not connected a personal mailbox."}
        </p>
      )}

      <div className="space-y-3">
        {accounts.map((a) => (
          // Keyed by account_key, not config_id: environment mailboxes have no
          // config row and would all collide on a null id.
          <MailboxCard key={a.account_key} account={a} tenants={tenants} scope={scope} onChanged={refresh} />
        ))}
      </div>

      {adding ? (
        <MailboxForm
          scope={scope}
          tenants={tenants}
          initial={emptyForm(tenants.length === 1 ? tenants[0].id : "")}
          existing={null}
          onCancel={() => setAdding(false)}
          onSaved={() => { setAdding(false); refresh(); }}
        />
      ) : (
        <Button icon="plus" onClick={() => setAdding(true)}>Add mailbox</Button>
      )}
    </div>
  );
}
