import { Button, Field, Input } from "@/components/ui";

/** What the credential cards in Settings → Instance share (CRED-UI-1). */

/** A pasted secret. The server only ever says whether one is stored; leaving
 *  the field empty keeps it. `new-password`, not `off`: browsers ignore `off`
 *  on password fields and fill in the user's own login, which "Save" would then
 *  store as an API key. */
export function SecretField({
  id, label, hint, value, isSet, onChange, onRemove, disabled,
}: {
  id: string;
  label: string;
  hint?: string;
  value: string;
  isSet: boolean;
  onChange: (value: string) => void;
  onRemove: () => void;
  disabled?: boolean;
}) {
  return (
    <Field label={label} hint={hint} htmlFor={id}>
      <div className="flex items-center gap-2">
        <Input
          id={id}
          type="password"
          autoComplete="new-password"
          value={value}
          placeholder={isSet ? "Set" : "Not set"}
          onChange={(e) => onChange(e.target.value)}
        />
        {isSet && (
          <Button variant="ghost" size="sm" onClick={onRemove} disabled={disabled} aria-label={`Remove ${label}`}>
            Remove
          </Button>
        )}
      </div>
    </Field>
  );
}

/** Shown while the server's .env still answers for some of the fields. */
export function EnvNotice({
  fields, onMove, disabled,
}: {
  fields: string[];
  onMove: () => void;
  disabled?: boolean;
}) {
  if (fields.length === 0) return null;
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-sky-200 bg-sky-50 px-3 py-2">
      <p className="min-w-0 flex-1 basis-64 text-sm text-sky-700">
        From the server's .env: {fields.join(", ")}. Move them here and the lines in that file are no longer needed.
      </p>
      <Button size="sm" onClick={onMove} disabled={disabled}>
        Move into Settings
      </Button>
    </div>
  );
}

export function UnreadableNotice({ fields }: { fields: string[] }) {
  if (fields.length === 0) return null;
  return (
    <p className="text-sm text-red-700">
      Stored, but not readable on this machine: {fields.join(", ")}. Paste {fields.length === 1 ? "it" : "them"} again.
    </p>
  );
}

export function errorText(err: unknown, fallback: string): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
}
