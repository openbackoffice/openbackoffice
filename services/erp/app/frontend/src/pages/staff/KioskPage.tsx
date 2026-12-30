import { useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import Icon from "@/components/Icon";
import { Button, Card, Field, Input, Select, Textarea } from "@/components/ui";

// Public, UNAUTHENTICATED kiosk form (Session 4b QR idea). Reached via a QR code
// in each coffee room; the tenant is in the URL path. It posts to a review inbox
// (never into the leave workflow directly) and gets an opaque receipt. Lives
// OUTSIDE the auth layout — uses a bare axios call, not the authed `api` client.

const KINDS: { value: string; label: string }[] = [
  { value: "leave", label: "Leave / holiday request" },
  { value: "sick", label: "Sick day" },
  { value: "document", label: "Document / paperwork" },
  { value: "other", label: "Something else" },
];

export default function KioskPage() {
  const { tenantName } = useParams<{ tenantName: string }>();
  const [name, setName] = useState("");
  const [kind, setKind] = useState("leave");
  const [note, setNote] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    if (name.trim().length < 2) {
      setError("Please enter your name.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      await axios.post(`/api/v1/public/staff-inbox/${tenantName}`, {
        name: name.trim(),
        request_kind: kind,
        note: note.trim() || null,
      });
      setSent(true);
    } catch {
      setError("Could not send. Please tell the office directly.");
    } finally {
      setSubmitting(false);
    }
  }

  function reset() {
    setName("");
    setKind("leave");
    setNote("");
    setSent(false);
  }

  return (
    <div className="min-h-screen bg-bg flex items-center justify-center p-4">
      <Card className="w-full max-w-md p-8 space-y-5">
        <div className="text-center">
          <h1 className="text-xl font-semibold text-gray-900">Staff request</h1>
          <p className="text-sm text-gray-400 mt-1">Leave a message for the office; they will follow up with you.</p>
        </div>

        {sent ? (
          <div className="text-center space-y-4 py-6">
            <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
            <p className="text-sm text-gray-700">Thanks, your message has been received. The office will get back to you.</p>
            <button onClick={reset} className="text-sm text-accent-500 hover:underline">Send another</button>
          </div>
        ) : (
          <div className="space-y-4">
            <Field label="Your name *">
              <Input
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoFocus
              />
            </Field>
            <Field label="What do you need?">
              <Select value={kind} onChange={(e) => setKind(e.target.value)}>
                {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
              </Select>
            </Field>
            <Field label="Details (optional)">
              <Textarea
                rows={3}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="e.g. dates you'd like off, or what you need"
              />
            </Field>
            {error && <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>}
            {/* One action, full width: this is a phone form at a QR code, not
                a desktop dialog with a cancel path. */}
            <Button variant="primary" onClick={submit} disabled={submitting} className="w-full">
              {submitting ? "Sending…" : "Send"}
            </Button>
          </div>
        )}
      </Card>
    </div>
  );
}
