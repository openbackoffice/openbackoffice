import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import type { BtcpaySettings } from "@/lib/types";
import { Badge, Button, Card, CardBody, CardHeader, Field, FilePicker, Input, Textarea } from "@/components/ui";
import { EnvNotice, SecretField, UnreadableNotice, errorText } from "@/components/settings/credentialFields";

/** Settings → Instance → BTCPay Server (CRED-UI-1).
 *
 *  The server that tells the ERP whether a Bitcoin payment arrived. Any change
 *  here takes the channel's arming away, so the card always says what to do
 *  next. The API key is pasted and never comes back; the certificate is public
 *  and is named, not printed. */
const LABELS: Record<string, string> = {
  url: "server address", store_id: "store ID", api_key: "API key", ca_pem: "certificate authority",
};
const QUERY_KEY = ["settings-btcpay"];

type Body = { url?: string; store_id?: string; api_key?: string; ca_pem?: string; confirm_open_payments?: boolean };
type OpenPayments = { open_payments: number; message: string };

export default function BtcpayCard() {
  const qc = useQueryClient();
  const toast = useToast();
  const { data } = useQuery<BtcpaySettings>({
    queryKey: QUERY_KEY,
    queryFn: () => api.get("/settings/btcpay").then((r) => r.data),
  });
  const [draft, setDraft] = useState<{ url?: string; store_id?: string }>({});
  const [apiKey, setApiKey] = useState("");
  const [ca, setCa] = useState("");
  const [caFile, setCaFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);

  if (!data) return null;
  const url = draft.url ?? data.url;
  const storeId = draft.store_id ?? data.store_id;
  const body: Body = {};
  if (url.trim() !== data.url) body.url = url.trim();
  if (storeId.trim() !== data.store_id) body.store_id = storeId.trim();
  if (apiKey.trim()) body.api_key = apiKey.trim();
  if (ca.trim()) body.ca_pem = ca;
  const dirty = Object.keys(body).length > 0;

  function accept(saved: BtcpaySettings) {
    qc.setQueryData(QUERY_KEY, saved);
    // The channel list above shows this channel's state, and the invoice
    // screens ask whether Bitcoin can be offered.
    void qc.invalidateQueries({ queryKey: ["instance"] });
    void qc.invalidateQueries({ queryKey: ["invoice-bitcoin-offer"] });
  }

  async function put(change: Body, done: string): Promise<boolean> {
    setBusy(true);
    try {
      let saved: BtcpaySettings;
      try {
        saved = (await api.put<BtcpaySettings>("/settings/btcpay", change)).data;
      } catch (err) {
        const response = (err as { response?: { status?: number; data?: { detail?: OpenPayments | string } } }).response;
        const detail = response?.data?.detail;
        if (response?.status !== 409 || typeof detail !== "object") throw err;
        if (!window.confirm(`${detail.message}\n\nChange it anyway?`)) return false;
        saved = (await api.put<BtcpaySettings>("/settings/btcpay", { ...change, confirm_open_payments: true })).data;
      }
      accept(saved);
      toast(saved.configured && !saved.armed ? `${done} Now press "Test & arm" for BTCPay.` : done, "success");
      return true;
    } catch (err) {
      toast(errorText(err, "Could not save."), "error");
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!(await put(body, "BTCPay saved."))) return;
    setDraft({});
    setApiKey("");
    setCa("");
    setCaFile(null);
  }

  async function moveFromEnv() {
    setBusy(true);
    try {
      accept((await api.post<BtcpaySettings>("/settings/btcpay/adopt-env")).data);
      toast("Moved. The BTCPAY_ lines in the server's .env can be deleted.", "success");
    } catch (err) {
      toast(errorText(err, "Could not move the values."), "error");
    } finally {
      setBusy(false);
    }
  }

  async function removeAll() {
    if (!window.confirm("Remove the BTCPay address, store, key and certificate? Bitcoin is then off everywhere.")) return;
    if (await put({ url: "", store_id: "", api_key: "", ca_pem: "" }, "BTCPay removed.")) setDraft({});
  }

  async function readFile(file: File | null) {
    setCaFile(file);
    if (file) setCa(await file.text());
  }

  const anything = data.url || data.store_id || data.api_key_set || data.ca_set;
  const state = data.problem
    ? { tone: "danger" as const, label: "Not usable" }
    : !data.configured
      ? { tone: "neutral" as const, label: "Not set up" }
      : data.armed
        ? { tone: "success" as const, label: "Armed" }
        : { tone: "warning" as const, label: "Needs Test & arm" };

  return (
    <Card>
      <CardHeader
        title="BTCPay Server"
        subtitle="Your own BTCPay Server, for Bitcoin at the till, on invoices and on guest pay links. It tells the ERP whether a payment arrived, so after every change here the BTCPay channel has to pass Test & arm again."
        actions={
          <>
            {anything && (
              <Button variant="ghost" onClick={() => void removeAll()} disabled={busy}>
                Remove all
              </Button>
            )}
            <Button variant="primary" onClick={() => void save()} disabled={!dirty || busy}>
              {busy ? "Saving…" : "Save"}
            </Button>
          </>
        }
      />
      <CardBody className="space-y-5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={state.tone}>{state.label}</Badge>
          {data.open_payments > 0 && (
            <span className="text-xs text-gray-500">
              {data.open_payments === 1 ? "1 Bitcoin payment is open." : `${data.open_payments} Bitcoin payments are open.`}
            </span>
          )}
        </div>
        {data.problem && <p className="text-sm text-red-700">{data.problem}</p>}
        <UnreadableNotice fields={data.undecryptable.map((f) => LABELS[f] ?? f)} />
        <EnvNotice fields={data.from_env.map((f) => LABELS[f] ?? f)} onMove={() => void moveFromEnv()} disabled={busy} />

        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Field label="Server address" hint="https only, with the port if it needs one." htmlFor="btcpay-url">
            <Input
              id="btcpay-url"
              value={url}
              placeholder="https://btcpay.example.org"
              onChange={(e) => setDraft({ ...draft, url: e.target.value })}
            />
          </Field>
          <Field label="Store ID" hint="In BTCPay under Store settings, General." htmlFor="btcpay-store">
            <Input
              id="btcpay-store"
              value={storeId}
              onChange={(e) => setDraft({ ...draft, store_id: e.target.value })}
            />
          </Field>
          <SecretField
            id="btcpay-key"
            label="API key"
            hint="For this one store, with only Create invoice and View invoices. Test & arm refuses a key that can do more. Paste it; empty keeps the stored one."
            value={apiKey}
            isSet={data.api_key_set}
            disabled={busy}
            onChange={setApiKey}
            onRemove={() => void put({ api_key: "" }, "API key removed.")}
          />
        </div>

        <div className="space-y-3 border-t border-border pt-4">
          <Field
            label="Certificate authority"
            hint="Only for a server with its own certificate authority, such as a StartOS box: its root certificate as PEM text. Leave it empty when the server has a normal public certificate."
            htmlFor="btcpay-ca"
          >
            <Textarea
              id="btcpay-ca"
              value={ca}
              rows={4}
              spellCheck={false}
              className="font-mono"
              placeholder="-----BEGIN CERTIFICATE-----"
              onChange={(e) => setCa(e.target.value)}
            />
          </Field>
          <div className="flex flex-wrap items-center justify-between gap-3">
            <FilePicker
              file={caFile}
              onChange={(file) => void readFile(file)}
              accept=".pem,.crt,.cer"
              emptyLabel="or paste it above"
            />
            <div className="flex flex-wrap items-center gap-2 text-xs text-gray-500">
              <span>
                {data.ca_set
                  ? data.ca_subject
                    ? `Trusted: ${data.ca_subject}, valid until ${data.ca_expires_at ? formatDateTime(data.ca_expires_at) : "unknown"}`
                    : "Set, but not readable"
                  : "Trusted: the public certificate authorities"}
              </span>
              {data.ca_set && (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  aria-label="Remove certificate authority"
                  onClick={() => void put({ ca_pem: "" }, "Certificate removed.")}
                >
                  Remove
                </Button>
              )}
            </div>
          </div>
        </div>
      </CardBody>
    </Card>
  );
}
