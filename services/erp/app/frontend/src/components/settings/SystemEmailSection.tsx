import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import type { SystemEmail, SystemEmailUpdate } from "@/lib/types";
import { Badge, Button, Field, Input, Select } from "@/components/ui";

/** The mailbox the ERP itself writes from — password resets and HR
 *  notifications (Session 21).
 *
 *  It used to be a read-only mirror of `.env`, which meant changing the ERP's
 *  own sender required an SSH session. Now it is a record, following the exact
 *  pattern of the mailboxes (Session 18) and the AI key (Session 20): the
 *  password is stored encrypted and never returned, and the environment stays a
 *  working fallback that a stored value shadows.
 *
 *  It is deliberately NOT a mailbox in the Mail module: no IMAP, no inbox. Three
 *  people share that module, and password-reset mails addressed to one of them
 *  have no business appearing in a list the other two read.
 */
export default function SystemEmailSection() {
  const qc = useQueryClient();
  const [form, setForm] = useState({
    host: "",
    port: "",
    user: "",
    password: "",
    from_email: "",
    from_name: "",
    use_tls: "",
  });
  const [dirty, setDirty] = useState(false);
  const [message, setMessage] = useState<{ type: "success" | "error"; text: string } | null>(null);

  const { data, isLoading } = useQuery<SystemEmail>({
    queryKey: ["system-email"],
    queryFn: () => api.get("/settings/system-email").then((r) => r.data),
  });

  useEffect(() => {
    if (!data) return;
    // The password input always starts empty: it is the one value the form
    // cannot read back, so "left alone" has to be its default meaning.
    setForm({
      host: data.stored_host,
      port: data.stored_port,
      user: data.stored_user,
      password: "",
      from_email: data.stored_from_email,
      from_name: data.stored_from_name,
      use_tls: data.stored_use_tls,
    });
    setDirty(false);
  }, [data]);

  const save = useMutation({
    mutationFn: async () => {
      const body: SystemEmailUpdate = {
        host: form.host,
        user: form.user,
        from_email: form.from_email,
        from_name: form.from_name,
      };
      if (form.port.trim()) body.port = Number(form.port);
      if (form.use_tls !== "") body.use_tls = form.use_tls === "true";
      // Omitted = keep. Sending "" would clear a password nobody meant to touch.
      if (form.password.trim()) body.password = form.password.trim();
      return api.put("/settings/system-email", body).then((r) => r.data);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["system-email"] });
      setMessage({ type: "success", text: "System email saved." });
      // Reset `dirty` HERE, not only in the data-effect below. When the save
      // changes nothing the GET returns (the password is never echoed back,
      // and password_set was already true), react-query's structural sharing
      // keeps the previous object REFERENCE, the effect never re-fires, and
      // `dirty` stays true forever — leaving "Send test" permanently greyed
      // out with "Save first". That is precisely the password-only rotation
      // case, found in the T-3b acceptance the morning after SEC-ROT.
      setForm((f) => ({ ...f, password: "" }));
      setDirty(false);
    },
    onError: (err) => setMessage({ type: "error", text: errorText(err, "Could not save.") }),
  });

  const clearPassword = useMutation({
    mutationFn: () => api.put("/settings/system-email", { password: "" }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["system-email"] });
      setMessage({
        type: "success",
        text: "Password removed. The server environment value applies again, if set.",
      });
    },
  });

  const sendTest = useMutation({
    mutationFn: () => api.post("/settings/system-email/test", {}).then((r) => r.data),
    onSuccess: (result: { to_address: string }) =>
      setMessage({ type: "success", text: `Test message sent to ${result.to_address}.` }),
    onError: (err) => setMessage({ type: "error", text: errorText(err, "Could not send.") }),
  });

  function update(field: keyof typeof form, value: string) {
    setForm((f) => ({ ...f, [field]: value }));
    setDirty(true);
    setMessage(null);
  }

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-base font-medium text-gray-900">System email</h3>
        <p className="text-xs text-gray-500 mt-1">
          The outbound mailbox the ERP sends from: password resets and HR notifications. Send only,
          with no inbox, and separate from the shared mailboxes above. The password is stored
          encrypted and never shown again. Leave a field empty to fall back to the server
          environment.
        </p>
      </div>

      {message && (
        <p
          className={`text-xs rounded-lg px-3 py-2 ${
            message.type === "success" ? "text-emerald-700 bg-emerald-50" : "text-red-600 bg-red-50"
          }`}
        >
          {message.text}
        </p>
      )}

      {isLoading || !data ? (
        <p className="text-xs text-gray-400">Loading…</p>
      ) : (
        <div className="space-y-3 max-w-lg">
          <div className="flex items-center justify-between gap-3">
            <span className="text-xs text-gray-500">{data.status_detail}</span>
            {!data.credentials_readable ? (
              <Badge tone="danger">Password unreadable</Badge>
            ) : data.configured ? (
              <Badge tone="success">
                {data.password_from_settings ? "Connected" : "Connected from .env"}
              </Badge>
            ) : (
              <Badge tone="warning">Not configured</Badge>
            )}
          </div>

          <Field label="SMTP server" hint={`In effect: ${data.host ?? "—"}`}>
            <Input
              value={form.host}
              onChange={(e) => update("host", e.target.value)}
              placeholder={data.host ?? "mail.example.com"}
            />
          </Field>
          {/* The Encryption select's longest option is "From .env (STARTTLS)" and
              a <select> is as wide as its longest option, so at half of a 293px
              column it had 240px of content in 129. Port and Encryption belong
              side by side where there is room and under each other where there is
              not. The room is this CARD's: on a phone on its side the screen is
              wide enough for two and the card, beside another one, is not. */}
          <div className="grid grid-cols-[repeat(auto-fit,minmax(min(13rem,100%),1fr))] gap-3">
            <Field label="Port" hint={`In effect: ${data.port}`}>
              <Input
                type="number"
                value={form.port}
                onChange={(e) => update("port", e.target.value)}
                placeholder={String(data.port)}
              />
            </Field>
            {/* Port 465 means implicit TLS and ignores STARTTLS entirely — the
                provider's rule, which is why this is a choice and not a
                checkbox tied to the port. */}
            <Field label="Encryption" hint="465 uses implicit TLS regardless.">
              <Select
                value={form.use_tls}
                onChange={(e) => update("use_tls", e.target.value)}
              >
                <option value="">From .env ({data.use_tls ? "STARTTLS" : "none"})</option>
                <option value="true">STARTTLS</option>
                <option value="false">None</option>
              </Select>
            </Field>
          </div>
          <Field label="Username" hint={`In effect: ${data.user ?? "—"}`}>
            <Input
              value={form.user}
              onChange={(e) => update("user", e.target.value)}
              placeholder={data.user ?? "erp@example.com"}
              autoComplete="off"
            />
          </Field>
          <Field
            label="Password"
            hint={data.password_set ? "A password is stored. Type a new one to replace it." : "Not set."}
          >
            <div className="flex items-center gap-2">
              <Input
                fluid
                className="flex-1 min-w-0"
                type="password"
                autoComplete="new-password"
                value={form.password}
                onChange={(e) => update("password", e.target.value)}
                placeholder={data.password_set ? "••••••••" : ""}
              />
              {data.password_from_settings && (
                <Button size="sm" variant="danger-ghost" onClick={() => clearPassword.mutate()}>
                  Remove
                </Button>
              )}
            </div>
          </Field>
          <Field label="Sender address" hint={`In effect: ${data.from_email ?? "—"}`}>
            <Input
              type="email"
              value={form.from_email}
              onChange={(e) => update("from_email", e.target.value)}
              placeholder={data.from_email ?? "Defaults to the username"}
            />
          </Field>
          <Field label="Sender name" hint={`In effect: ${data.from_name || "—"}`}>
            <Input
              value={form.from_name}
              onChange={(e) => update("from_name", e.target.value)}
              placeholder={data.from_name}
            />
          </Field>

          <div className="flex items-center gap-2 justify-end">
            {/* Only offered once it could work — a test button on an
                unconfigured mailbox teaches you to expect an error. */}
            <Button
              onClick={() => sendTest.mutate()}
              disabled={!data.configured || sendTest.isPending || dirty}
              title={dirty ? "Save first, then send a test" : "Sends one message to your own address"}
            >
              {sendTest.isPending ? "Sending…" : "Send test email"}
            </Button>
            <Button variant="primary" onClick={() => save.mutate()} disabled={save.isPending || !dirty}>
              {save.isPending ? "Saving…" : "Save"}
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}

function errorText(err: unknown, fallback: string): string {
  return axios.isAxiosError(err) ? err.response?.data?.detail ?? fallback : fallback;
}
