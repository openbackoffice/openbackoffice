import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { CALENDAR_COLORS, CALENDAR_COLOR_STYLE } from "@/lib/calendarColors";
import type { SubscribedCalendar, TenantBasic } from "@/lib/types";
import ColorSwatch from "@/components/calendar/ColorSwatch";
import { useToast } from "@/components/Toast";
import { Badge, Button, Input, Select } from "@/components/ui";

// CAL-MULTI: calendars by address, one component with two homes like the
// mailboxes. Settings → Integrations keeps the shared ones (admin), Settings →
// Profile one's own.
//
// The address is write-only: whoever holds it reads the whole calendar without
// an account here, so the API never returns it. An empty field on an existing
// calendar means "keep the stored one", and the placeholder says so.

type Scope = SubscribedCalendar["scope"];

function errorText(err: unknown): string {
  const detail = axios.isAxiosError(err) ? err.response?.data?.detail : null;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail) && typeof detail[0]?.msg === "string") {
    return detail[0].msg.replace(/^Value error, /, "");
  }
  return "That did not work.";
}

function CalendarForm({ scope, tenants, existing, onClose, onSaved }: {
  scope: Scope;
  tenants: TenantBasic[];
  existing: SubscribedCalendar | null;
  onClose: () => void;
  onSaved: () => void;
}) {
  const toast = useToast();
  const [name, setName] = useState(existing?.name ?? "");
  const [color, setColor] = useState(existing?.color ?? "violet");
  const [tenantId, setTenantId] = useState(String(existing?.tenant_id ?? ""));
  const [url, setUrl] = useState("");

  const save = useMutation({
    mutationFn: () => {
      const fields = {
        name: name.trim(),
        color,
        ...(scope === "shared" && { tenant_id: tenantId ? Number(tenantId) : null }),
        ...(url.trim() && { url: url.trim() }),
      };
      const request = existing
        ? api.patch<SubscribedCalendar>(`/calendars/${existing.id}`, fields)
        : api.post<SubscribedCalendar>("/calendars", { ...fields, scope });
      return request.then((r) => r.data);
    },
    onSuccess: (saved) => {
      if (saved.error) toast(`Saved, but: ${saved.error}`, "error");
      else toast(existing ? "Calendar saved." : "Calendar added.");
      onSaved();
    },
    onError: (err) => toast(errorText(err), "error"),
  });

  return (
    <form
      className="border border-border rounded-lg p-4 space-y-3 bg-card-raised"
      onSubmit={(e) => { e.preventDefault(); save.mutate(); }}
    >
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <label className="space-y-1">
          <span className="block text-xs text-gray-500">Name</span>
          <Input
            required maxLength={60} value={name} onChange={(e) => setName(e.target.value)}
            placeholder={scope === "shared" ? "Team calendar" : "My calendar"}
          />
        </label>
        <label className="space-y-1">
          <span className="text-xs text-gray-500 flex items-center gap-1.5">
            Colour <ColorSwatch token={color} />
          </span>
          <Select value={color} onChange={(e) => setColor(e.target.value)}>
            {CALENDAR_COLORS.map((c) => (
              <option key={c} value={c}>{CALENDAR_COLOR_STYLE[c].label}</option>
            ))}
          </Select>
        </label>
        {scope === "shared" && (
          <label className="space-y-1 sm:col-span-2">
            <span className="block text-xs text-gray-500">Who sees it</span>
            <Select value={tenantId} onChange={(e) => setTenantId(e.target.value)}>
              <option value="">Everyone</option>
              {tenants.map((t) => (
                <option key={t.id} value={t.id}>Everyone with access to {t.display_name}</option>
              ))}
            </Select>
          </label>
        )}
        <label className="space-y-1 sm:col-span-2">
          <span className="block text-xs text-gray-500">Secret address in iCal format</span>
          <Input
            required={!existing} autoComplete="off" spellCheck={false}
            value={url} onChange={(e) => setUrl(e.target.value)}
            placeholder={existing ? "Stored, leave blank to keep" : "https://… or webcal://…"}
          />
          <span className="block text-xs text-gray-400">
            Google: calendar settings, “Integrate calendar”. Outlook: publish the calendar and copy
            the ICS link. Apple: share it as a public calendar. The address is stored encrypted and
            never shown again.
          </span>
        </label>
      </div>
      <div className="flex justify-end gap-2">
        <Button type="button" onClick={onClose} disabled={save.isPending}>Cancel</Button>
        <Button type="submit" variant="primary" disabled={save.isPending}>
          {save.isPending ? "Checking…" : existing ? "Save changes" : "Add calendar"}
        </Button>
      </div>
    </form>
  );
}

export default function CalendarsSection({ scope, tenants = [] }: { scope: Scope; tenants?: TenantBasic[] }) {
  const qc = useQueryClient();
  const toast = useToast();
  /** The calendar being edited, or "new". */
  const [open, setOpen] = useState<number | "new" | null>(null);
  const { data: calendars, isError } = useQuery<SubscribedCalendar[]>({
    queryKey: ["calendars", scope],
    queryFn: () => api.get("/calendars", { params: { scope } }).then((r) => r.data),
  });

  function refresh() {
    qc.invalidateQueries({ queryKey: ["calendars"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
  }
  const onError = (err: unknown) => toast(errorText(err), "error");
  const toggle = useMutation({
    mutationFn: (c: SubscribedCalendar) => api.patch(`/calendars/${c.id}`, { active: !c.active }),
    onError, onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: (c: SubscribedCalendar) => api.delete(`/calendars/${c.id}`),
    onSuccess: () => toast("Calendar removed."),
    onError, onSettled: refresh,
  });
  const busy = toggle.isPending || remove.isPending;

  const form = (existing: SubscribedCalendar | null) => (
    <CalendarForm
      scope={scope} tenants={tenants} existing={existing}
      onClose={() => setOpen(null)} onSaved={() => { setOpen(null); refresh(); }}
    />
  );

  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-base font-medium text-gray-900">
          {scope === "shared" ? "Shared calendars" : "My calendars"}
        </h3>
        <p className="text-xs text-gray-500 mt-1">
          {scope === "shared"
            ? "Shown on the dashboard calendar of everyone they are shared with, and in their weekly summary."
            : "Shown on your dashboard calendar and in your weekly summary. The assistant can read them when you ask it. Nobody else sees them, admins included."}
        </p>
      </div>

      {isError && <p className="text-sm text-red-600">Could not load the calendars.</p>}
      {calendars?.length === 0 && open === null && (
        <p className="text-sm text-gray-400">No calendar yet.</p>
      )}
      {!!calendars?.length && (
        <ul className="divide-y divide-border">
          {calendars.map((c) => (
            <li key={c.id} className="py-2">
              {open === c.id ? form(c) : (
                <div className="flex flex-wrap items-center gap-2">
                  <ColorSwatch token={c.color} />
                  <div className="min-w-0 flex-1 basis-40">
                    <p className="text-sm text-gray-900 break-words">{c.name}</p>
                    {scope === "shared" && (
                      <p className="text-xs text-gray-500">
                        {c.tenant_id === null
                          ? "Everyone"
                          : tenants.find((t) => t.id === c.tenant_id)?.display_name ?? "One company"}
                      </p>
                    )}
                    {c.error && <p className="text-xs text-red-600">{c.error}</p>}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    {!c.active
                      ? <Badge tone="neutral">Off</Badge>
                      : <Badge tone={c.error ? "danger" : "success"}>{c.error ? "Not readable" : "On"}</Badge>}
                    <Button size="sm" onClick={() => toggle.mutate(c)} disabled={busy}>
                      {c.active ? "Turn off" : "Turn on"}
                    </Button>
                    <Button size="sm" onClick={() => setOpen(c.id)} disabled={busy}>Edit</Button>
                    <Button
                      size="sm" variant="danger-ghost" disabled={busy}
                      onClick={() => {
                        if (window.confirm(`Remove ${c.name}? The calendar itself stays where it is.`)) remove.mutate(c);
                      }}
                    >
                      Remove
                    </Button>
                  </div>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
      {open === "new" ? form(null) : (
        <Button icon="plus" onClick={() => setOpen("new")}>Add calendar</Button>
      )}
    </div>
  );
}
