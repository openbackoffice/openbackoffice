import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Badge, Button, buttonClass } from "@/components/ui";

/**
 * Messenger, Settings → Profile → Security (BOT-1a, D198).
 *
 * Here a person links their own messenger account to the instance's bot. The
 * bot then reads the ERP AS this person, with exactly their modules and
 * companies, and writes nothing.
 *
 *  - **A tap, not a typed code** (the operator: no cryptic IDs to type on a phone).
 *    The pairing code travels inside a Telegram link; on a desktop the same
 *    link is a QR code for the phone next to it. Ten minutes, single use, and
 *    making a new one kills the old one.
 *  - **On this page because every login has it.** "My page" exists only for a
 *    login linked to a personnel record, so a newcomer's first admin would not
 *    see it.
 *  - **Unlink acts at once:** the next message the bot sends on this account's
 *    behalf meets a 401 from the ERP.
 */

interface MessengerStatus {
  installed: boolean;
  armed: boolean;
  running: boolean;
  token_present: boolean;
  connected: boolean;
  username: string;
  last_error: string;
}

interface Binding {
  id: number;
  messenger: string;
  display: string;
  user_id: number;
  user_name: string;
  created_at: string;
  last_used_at: string | null;
}

interface PairingCode {
  code: string;
  expires_at: string;
  link: string;
  qr_svg: string;
}

function detail(err: unknown, fallback: string): string {
  if (axios.isAxiosError(err)) {
    const d = err.response?.data?.detail;
    if (typeof d === "string") return d;
  }
  return fallback;
}

function day(iso: string): string {
  return new Date(iso.endsWith("Z") ? iso : `${iso}Z`).toLocaleDateString();
}

function statusLine(s: MessengerStatus, linked: boolean): string {
  if (!s.armed) return "The bot is set up but not armed yet. An admin arms it in Settings → Instance.";
  if (!s.running) return "The bot is not running right now. Ask whoever runs this installation.";
  if (!s.token_present) return "The bot runs without a Telegram token, so it cannot connect.";
  if (!s.connected) return s.last_error ? `The bot cannot reach Telegram: ${s.last_error}` : "The bot is connecting to Telegram.";
  // Run-through 2026-11-23: after pairing, the invitation to pair read as if
  // the pairing had not worked.
  // BOT-1c (D200): "changes nothing" stopped being true. A voice message
  // becomes a CRM draft, and it is saved only when the person taps Save.
  if (linked) return `Linked with @${s.username}. Ask it on your phone; it sees exactly what you see here. A voice message after a meeting becomes a CRM draft, saved only when you tap Save. Connect another account if you use more than one.`;
  return `Ask the ERP from your phone: link your Telegram account with @${s.username}. The bot sees exactly what you see here, and saves nothing unless you tap Save under a draft.`;
}

export default function MessengerSection() {
  const qc = useQueryClient();
  const toast = useToast();
  const [pending, setPending] = useState<PairingCode | null>(null);
  const [busy, setBusy] = useState(false);

  const { data: status } = useQuery<MessengerStatus>({
    queryKey: ["messenger-status"],
    queryFn: () => api.get("/messenger/status").then((r) => r.data),
    refetchInterval: 30_000,
  });
  const { data: bindings = [] } = useQuery<Binding[]>({
    queryKey: ["messenger-bindings"],
    queryFn: () => api.get("/messenger/bindings").then((r) => r.data),
    // While a link is open, look for the new binding every few seconds, so
    // the page confirms the pairing the moment the phone did it.
    refetchInterval: pending ? 3_000 : false,
  });

  const [countAtStart, setCountAtStart] = useState(0);
  useEffect(() => {
    if (pending && bindings.length > countAtStart) {
      setPending(null);
      toast("Telegram connected.");
    }
  }, [bindings.length, pending, countAtStart, toast]);

  async function connect() {
    setBusy(true);
    try {
      const { data } = await api.post<PairingCode>("/messenger/pairing-codes");
      setCountAtStart(bindings.length);
      setPending(data);
    } catch (err) {
      toast(detail(err, "Could not create a link."), "error");
    } finally {
      setBusy(false);
    }
  }

  async function unlink(b: Binding) {
    try {
      await api.post(`/messenger/bindings/${b.id}/revoke`);
      toast("Unlinked. The bot no longer answers for this account.");
      qc.invalidateQueries({ queryKey: ["messenger-bindings"] });
    } catch (err) {
      toast(detail(err, "Could not unlink."), "error");
    }
  }

  // An installation without a bot (no shared secret) shows nothing at all:
  // the card would only explain a feature that is not there.
  if (!status || !status.installed) return null;
  const ready = status.armed && status.connected && !!status.username;

  return (
    <div className="pt-4 mt-4 border-t border-border">
      <div className="flex items-center justify-between gap-3 mb-2">
        <div className="flex items-center gap-2">
          <h4 className="text-sm font-medium text-gray-900">Messenger</h4>
          {bindings.length > 0 ? (
            <Badge tone="success">Linked</Badge>
          ) : (
            <Badge tone="neutral">Not linked</Badge>
          )}
        </div>
        {ready && !pending && (
          <Button size="sm" variant="secondary" onClick={connect} disabled={busy}>
            {busy ? "Creating link…" : "Connect Telegram"}
          </Button>
        )}
      </div>

      <p className="text-xs text-gray-400">{statusLine(status, bindings.length > 0)}</p>

      {pending && (
        <div className="space-y-3 pt-3">
          {pending.link ? (
            <>
              <p className="text-xs text-gray-500">
                On your phone, tap the button. On a computer, scan the code with your phone's
                camera. The link works once, for 10 minutes.
              </p>
              <a
                href={pending.link}
                target="_blank"
                rel="noreferrer"
                className={buttonClass("primary")}
              >
                Open in Telegram
              </a>
              <div
                className="bg-white rounded-lg p-3 w-fit"
                /* Server-rendered SVG; a white ground in both themes keeps it
                   scannable (same as the 2FA code above). */
                dangerouslySetInnerHTML={{ __html: pending.qr_svg }}
              />
            </>
          ) : (
            <p className="text-xs text-amber-700 bg-amber-50 rounded px-3 py-2">
              The bot has not told the ERP its name yet. Try again in a minute.
            </p>
          )}
          <Button size="sm" variant="ghost" onClick={() => setPending(null)}>
            Cancel
          </Button>
        </div>
      )}

      {bindings.length > 0 && (
        <ul className="mt-3 space-y-2">
          {bindings.map((b) => (
            <li key={b.id} className="flex items-center justify-between gap-3 text-sm">
              <div className="min-w-0">
                <span className="text-gray-900 capitalize">{b.messenger}</span>
                {b.display && <span className="text-gray-500"> {b.display}</span>}
                <span className="block text-xs text-gray-400">
                  Linked {day(b.created_at)}
                  {b.last_used_at ? `, last used ${day(b.last_used_at)}` : ", not used yet"}
                </span>
              </div>
              <Button size="sm" variant="ghost" onClick={() => unlink(b)}>
                Unlink
              </Button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
