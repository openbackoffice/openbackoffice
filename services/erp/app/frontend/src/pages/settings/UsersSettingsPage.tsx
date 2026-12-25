import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { useAuth } from "@/contexts/AuthContext";
import { api } from "@/lib/api";
import ChangeLogList from "@/components/ChangeLogList";
import PermissionEditor, {
  PermissionMatrix,
  StaffListingPicker,
  usePermissionRegistry,
} from "@/components/settings/PermissionEditor";
import { Badge, Button, Card, CardBody, CardHeader, Eyebrow, Field, Input, Select, cx } from "@/components/ui";
import type { ModuleGrants, UserAdmin, Tenant } from "@/lib/types";
import { useInstanceBranding } from "@/lib/useInstanceBranding";

function RoleBadge({ role }: { role: string }) {
  return (
    <Badge tone={role === "admin" ? "accent" : "neutral"} className="capitalize">
      {role}
    </Badge>
  );
}

/** What `DELETE /users/{id}` would do, from the preview endpoint. `blocked`
 *  means some record still needs this user as its owner — the purge refuses
 *  rather than reassigning, which would move data nobody asked to move. */
interface PurgePlan {
  clears: { table: string; column: string; rows: number }[];
  deletes: { table: string; rows: number }[];
  blockers: { table: string; column: string; rows: number; hint: string }[];
  blocked: boolean;
}

function UserRow({ u, tenants, isSelf }: { u: UserAdmin; tenants: Tenant[]; isSelf: boolean }) {
  const qc = useQueryClient();
  const { assistantName } = useInstanceBranding();
  const [editing, setEditing] = useState(false);
  const [showPermissions, setShowPermissions] = useState(false);
  const [form, setForm] = useState({ name: u.name, email: u.email, role: u.role, default_tenant_id: u.default_tenant_id });
  const [newPassword, setNewPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [purgePlan, setPurgePlan] = useState<PurgePlan | null>(null);

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["users"] });
  }

  async function save() {
    setSaving(true);
    setError(null);
    try {
      await api.put(`/users/${u.id}`, form);
      invalidate();
      setEditing(false);
    } catch (err) {
      setError(
        axios.isAxiosError(err) ? err.response?.data?.detail ?? "Update failed." : "Update failed."
      );
    } finally {
      setSaving(false);
    }
  }

  async function toggleActive() {
    setError(null);
    try {
      await api.put(`/users/${u.id}`, { is_active: !u.is_active });
      invalidate();
    } catch (err) {
      setError(
        axios.isAxiosError(err) ? err.response?.data?.detail ?? "Update failed." : "Update failed."
      );
    }
  }

  // Show what deleting would do BEFORE asking to confirm it — "are you sure"
  // over an unknown blast radius is not a real question.
  async function loadPurgePreview() {
    setError(null);
    try {
      const { data } = await api.get<PurgePlan>(`/users/${u.id}/purge-preview`);
      setPurgePlan(data);
    } catch {
      setError("Could not check what deleting this account would affect.");
    }
  }

  async function purge() {
    setSaving(true);
    setError(null);
    try {
      await api.delete(`/users/${u.id}`);
      setPurgePlan(null);
      invalidate();
    } catch (err) {
      setError(
        axios.isAxiosError(err)
          ? err.response?.data?.detail?.message ?? err.response?.data?.detail ?? "Delete failed."
          : "Delete failed."
      );
    } finally {
      setSaving(false);
    }
  }

  // Kept next to "Set new password" rather than replacing it: an admin
  // resetting a password for somebody standing next to them is a real case,
  // and a link that expires needs a way to be sent again (a holiday outlasts
  // the seven days by design).
  async function sendInvitation() {
    setError(null);
    setNotice(null);
    try {
      const { data } = await api.post<{ sent_to: string }>(`/users/${u.id}/invite`);
      setNotice(`Invitation sent to ${data.sent_to}.`);
    } catch (err) {
      setError(
        axios.isAxiosError(err)
          ? err.response?.data?.detail ?? "Could not send the invitation."
          : "Could not send the invitation."
      );
    }
  }

  async function setPassword() {
    if (!newPassword) return;
    setError(null);
    try {
      await api.put(`/users/${u.id}/password`, { new_password: newPassword });
      setNewPassword("");
      setError(null);
    } catch (err) {
      setError(
        axios.isAxiosError(err) ? err.response?.data?.detail ?? "Could not set password." : "Could not set password."
      );
    }
  }

  const tenantName = tenants.find((t) => t.id === u.default_tenant_id)?.display_name ?? "—";

  if (u.role === "service") {
    // No `opacity-70` on this row (14-D): it dimmed the address to 2.94:1 on
    // the light theme, and the row is already unmistakable from its layout and
    // its "service account" line. Dimming a whole row is a contrast change
    // wearing the costume of a style.
    return (
      <div className="p-3 rounded-lg border border-border bg-card-raised flex items-center gap-3">
        <div className="w-8 h-8 rounded-full bg-gray-400 flex items-center justify-center text-xs font-bold text-bg flex-shrink-0">
          {u.name.slice(0, 2).toUpperCase()}
        </div>
        <div className="flex-1 min-w-0">
          <p className="text-sm font-medium text-gray-700">{u.name}</p>
          <p className="text-xs text-gray-400">{u.email} · service account (managed via {assistantName} bridge)</p>
        </div>
      </div>
    );
  }

  // A deactivated user is already marked three times over — grey initials, a
  // struck-through name, the word "deactivated". The `opacity-60` that used to
  // sit on this row added no information and took 40% of the contrast off every
  // one of those marks (14-D).
  return (
    <div className="p-3 rounded-lg border border-border bg-card-raised space-y-2">
      {editing ? (
        <div className="space-y-3">
          <div className="grid grid-cols-2 gap-3">
            <Field label="Name">
              <Input placeholder="Name" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />
            </Field>
            <Field label="Email">
              <Input placeholder="Email" type="email" value={form.email} onChange={(e) => setForm((f) => ({ ...f, email: e.target.value }))} />
            </Field>
            <Field label="Role">
              <Select
                value={form.role}
                onChange={(e) => setForm((f) => ({ ...f, role: e.target.value as "admin" | "user" }))}
              >
                <option value="user">User</option>
                <option value="admin">Admin</option>
              </Select>
            </Field>
            {/* This selector sets the ACTIVE company, not membership — it used
                to carry no label at all and read as an assignment (the operator’s
                find, round b). Membership is the companies list under
                Permissions; the backend keeps the active one inside it. */}
            <Field
              label="Active company"
              hint="Which company this user is currently working in. Membership is set under Permissions."
            >
              <Select
                value={form.default_tenant_id ?? ""}
                onChange={(e) => setForm((f) => ({ ...f, default_tenant_id: Number(e.target.value) }))}
              >
                {tenants.map((t) => (
                  <option key={t.id} value={t.id}>{t.display_name}</option>
                ))}
              </Select>
            </Field>
          </div>
          {error && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" size="sm" onClick={() => { setEditing(false); setError(null); }}>
              Cancel
            </Button>
            <Button variant="primary" size="sm" onClick={save} disabled={saving}>
              {saving ? "Saving…" : "Save"}
            </Button>
          </div>
        </div>
      ) : (
        <>
          {/* `flex-wrap` and a basis for the name block: the buttons on the
              right are `flex-shrink-0` and this column is `min-w-0 flex-1`, so
              on a phone the actions took the row and every user's NAME rendered
              at zero width. Nothing overflowed, so the sweep called the page
              clean while the list showed no names at all. */}
          <div className="flex items-center gap-3 flex-wrap">
            {u.avatar_url ? (
              <img src={u.avatar_url} alt={u.name} className="w-8 h-8 rounded-full object-cover flex-shrink-0" />
            ) : (
              <div className={cx(
                "w-8 h-8 rounded-full flex items-center justify-center text-xs font-bold flex-shrink-0",
                u.is_active ? "bg-accent-fill text-accent-fg" : "bg-gray-400 text-bg",
              )}>
                {u.name.slice(0, 2).toUpperCase()}
              </div>
            )}
            <div className="flex-1 min-w-0 max-md:basis-[60%]">
              <p className={cx("text-sm font-medium break-words", u.is_active ? "text-gray-900" : "text-gray-400 line-through")}>{u.name}</p>
              <div className="flex items-center gap-2 flex-wrap">
                <RoleBadge role={u.role} />
                <span className="text-xs text-gray-500">{u.email}</span>
                <span className="text-xs text-gray-400">·</span>
                <span className="text-xs text-gray-500" title="Active company (membership is under Permissions)">
                  {tenantName}
                </span>
                {isSelf && <span className="text-xs text-gray-400">(you)</span>}
                {!u.is_active && <span className="text-xs text-gray-500 font-medium">deactivated</span>}
                {/* Visibility, not control (SEC-2FA). Everyone turns their own
                    second factor on or off in Settings, Profile, Security. */}
                {u.totp_enabled && (
                  <Badge tone="success" title="This account signs in with a second factor">
                    2FA
                  </Badge>
                )}
              </div>
            </div>
            <button onClick={() => setEditing(true)} className="text-xs text-accent-500 hover:underline flex-shrink-0">
              Edit
            </button>
            <button
              onClick={() => setShowPermissions((v) => !v)}
              className="text-xs text-accent-500 hover:underline flex-shrink-0"
            >
              {showPermissions ? "Hide permissions" : "Permissions"}
            </button>
            {!isSelf && (
              <Button size="sm" onClick={toggleActive}>
                {u.is_active ? "Deactivate" : "Reactivate"}
              </Button>
            )}
            {/* Delete only appears once an account is deactivated — the
                two-step is deliberate, this cannot be undone (2026-07-25).
                Service accounts never reach here: they return their own row
                above, which is also why no `role !== "service"` guard is
                needed (and TypeScript rejects one as dead code). */}
            {!isSelf && !u.is_active && (
              <Button variant="danger-ghost" size="sm" onClick={loadPurgePreview}>
                Delete permanently…
              </Button>
            )}
          </div>

          {purgePlan && (
            <div className="border border-red-200 bg-red-50 rounded-lg p-3 space-y-2">
              <p className="text-xs font-medium text-red-800">
                Delete {u.name} permanently?
              </p>
              {purgePlan.blocked ? (
                <>
                  <p className="text-xs text-red-700">
                    Not possible yet — these records need an owner:
                  </p>
                  <ul className="text-xs text-red-700 list-disc pl-4 space-y-0.5">
                    {purgePlan.blockers.map((b) => (
                      <li key={`${b.table}.${b.column}`}>
                        {b.rows} in {b.table}: {b.hint}
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <>
                  <p className="text-xs text-red-700">
                    {purgePlan.clears.length === 0 && purgePlan.deletes.length === 0
                      ? "Nothing else references this account."
                      : "Their name is removed from the records below. The records themselves stay."}
                  </p>
                  {purgePlan.clears.length > 0 && (
                    <ul className="text-xs text-red-700 list-disc pl-4 space-y-0.5">
                      {purgePlan.clears.map((c) => (
                        <li key={`${c.table}.${c.column}`}>
                          {c.rows} in {c.table} lose the "{c.column}" reference
                        </li>
                      ))}
                    </ul>
                  )}
                </>
              )}
              <div className="flex gap-2 items-center pt-1">
                {!purgePlan.blocked && (
                  <Button variant="danger" size="sm" onClick={purge} disabled={saving}>
                    {saving ? "Deleting…" : "Delete permanently"}
                  </Button>
                )}
                <Button variant="ghost" size="sm" onClick={() => setPurgePlan(null)}>
                  Cancel
                </Button>
              </div>
            </div>
          )}

          {u.is_active && (
            <div className="flex gap-2 flex-wrap">
              <Input
                dense
                fluid
                type="password"
                placeholder="Set new password…"
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                className="flex-1 min-w-[10rem]"
              />
              <Button variant="primary" size="sm" onClick={setPassword} disabled={!newPassword}>
                Set
              </Button>
              <Button size="sm" onClick={sendInvitation}>
                Email a set-password link
              </Button>
            </div>
          )}
          {error && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{error}</p>}
          {notice && <p className="text-xs text-green-700 bg-green-50 rounded px-2 py-1.5">{notice}</p>}

          {showPermissions && (
            <PermissionEditor
              userId={u.id}
              tenants={tenants}
              onClose={() => setShowPermissions(false)}
            />
          )}
        </>
      )}
    </div>
  );
}

function AddUserForm({ tenants }: { tenants: Tenant[] }) {
  const qc = useQueryClient();
  const firstTenant = tenants[0]?.id ?? 0;
  const empty = { name: "", email: "", role: "user", default_tenant_id: firstTenant, password: "" };
  const [form, setForm] = useState(empty);
  // Invitation is the default (24-PRE-2): the alternative is inventing a
  // password for somebody else and then telling it to them over WhatsApp,
  // which is both awkward and the weakest link in the whole login story.
  const [invite, setInvite] = useState(true);
  // Rights are part of creating the account, not a second trip through the list
  // (feedback the operator 2026-07-25). Default: the company being created for, no
  // modules — which is exactly the backend's deny-by-default.
  const [modules, setModules] = useState<ModuleGrants>({});
  const [tenantIds, setTenantIds] = useState<number[]>(firstTenant ? [firstTenant] : []);
  // Empty by default (D169): being given a login is not evidence that somebody
  // works for that company — an accountant with access to tenant A does not belong
  // on tenant A's contact card.
  const [staffTenantIds, setStaffTenantIds] = useState<number[]>([]);
  const [preset, setPreset] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);

  const { data: registry } = usePermissionRegistry();

  // The default company must be one of the granted ones (the backend enforces
  // the same rule) — picking it in the dropdown therefore grants it.
  function chooseDefaultTenant(id: number) {
    setForm((f) => ({ ...f, default_tenant_id: id }));
    setTenantIds((ids) => (ids.includes(id) ? ids : [...ids, id]));
  }

  async function create() {
    if (!form.name.trim() || !form.email.trim()) {
      setError("Name and email are required.");
      return;
    }
    if (!invite && !form.password) {
      setError("Set a password, or switch on the invitation email.");
      return;
    }
    setCreating(true);
    setError(null);
    setNotice(null);
    try {
      // `password` is omitted entirely when inviting — the backend rejects a
      // payload carrying both, so that the "who chose this password" question
      // always has one answer.
      const { password, ...rest } = form;
      await api.post("/users", {
        ...rest,
        ...(invite ? { send_invitation: true } : { password }),
        role_preset: preset,
        modules,
        tenant_ids: tenantIds,
        crm_staff_tenant_ids: staffTenantIds,
      });
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["companies"] });
      setNotice(
        invite
          ? `Invitation sent to ${form.email}. The link is valid for 7 days.`
          : `${form.name} can sign in now.`
      );
      setForm(empty);
      setModules({});
      setTenantIds(firstTenant ? [firstTenant] : []);
      setStaffTenantIds([]);
      setPreset(null);
    } catch (err) {
      setError(
        axios.isAxiosError(err) ? err.response?.data?.detail ?? "Could not create user." : "Could not create user."
      );
    } finally {
      setCreating(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-3">
        <Field label="Name">
          <Input placeholder="Name" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />
        </Field>
        <Field label="Email">
          <Input placeholder="Email" type="email" value={form.email} onChange={(e) => setForm((f) => ({ ...f, email: e.target.value }))} />
        </Field>
        <Field label="Role">
          <Select value={form.role} onChange={(e) => setForm((f) => ({ ...f, role: e.target.value }))}>
            <option value="user">User</option>
            <option value="admin">Admin</option>
          </Select>
        </Field>
        <Field label="Active company" hint="Picking it also grants membership of that company below.">
          <Select
            value={form.default_tenant_id}
            onChange={(e) => chooseDefaultTenant(Number(e.target.value))}
          >
            {tenants.map((t) => (
              <option key={t.id} value={t.id}>{t.display_name}</option>
            ))}
          </Select>
        </Field>
        <div className="col-span-2 space-y-2">
          <label className="flex items-start gap-2 cursor-pointer">
            <input
              type="checkbox"
              checked={invite}
              onChange={(e) => setInvite(e.target.checked)}
              className="mt-0.5 accent-accent-fill"
            />
            <span className="text-sm text-gray-700">
              Email an invitation instead of setting a password
              <span className="block text-xs text-gray-500">
                They choose their own password from a link that is valid for 7 days.
                Sent from the system mailbox under Integrations.
              </span>
            </span>
          </label>
          {!invite && (
            <Field label="Password">
              <Input
                placeholder="Min. 10 characters"
                type="password"
                value={form.password}
                onChange={(e) => setForm((f) => ({ ...f, password: e.target.value }))}
              />
            </Field>
          )}
        </div>
      </div>

      {registry && (
        <div className="border border-border rounded-lg p-3 bg-card-raised">
          <Eyebrow className="mb-2">Permissions</Eyebrow>
          <PermissionMatrix
            registry={registry}
            tenants={tenants}
            modules={modules}
            tenantIds={tenantIds}
            preset={preset}
            compact
            onChange={({ modules: m, tenantIds: t, preset: p }) => {
              setModules(m);
              setTenantIds(t);
              setPreset(p);
            }}
          />
          <div className="border-t border-border mt-3 pt-3">
            <StaffListingPicker
              tenants={tenants}
              value={staffTenantIds}
              onChange={setStaffTenantIds}
            />
          </div>
        </div>
      )}

      {error && <p className="text-xs text-red-600 bg-red-50 rounded px-2 py-1.5">{error}</p>}
      {notice && <p className="text-xs text-green-700 bg-green-50 rounded px-2 py-1.5">{notice}</p>}
      <div className="flex justify-end">
        <Button variant="primary" onClick={create} disabled={creating}>
          {creating ? (invite ? "Inviting…" : "Creating…") : invite ? "Create and invite" : "Create user"}
        </Button>
      </div>
    </div>
  );
}

export default function UsersSettingsPage() {
  const { user: self } = useAuth();

  const { data: users = [], isLoading: usersLoading } = useQuery<UserAdmin[]>({
    queryKey: ["users"],
    queryFn: () => api.get("/users").then((r) => r.data),
  });
  const { data: tenants = [], isLoading: tenantsLoading } = useQuery<Tenant[]>({
    queryKey: ["tenants"],
    queryFn: () => api.get("/tenants").then((r) => r.data),
  });

  if (self?.role !== "admin") {
    return <p className="text-sm text-gray-400">Admin access required.</p>;
  }

  if (usersLoading || tenantsLoading) {
    return <div className="text-sm text-gray-400">Loading…</div>;
  }

  // Managing existing accounts and creating a new one are different jobs —
  // since 14-C they sit in their own cards, existing users left, "Add new
  // user" on the right edge (the operator 2026-07-27).
  return (
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-4 items-start">
      <Card as="section">
        <CardHeader
          title="Users"
          subtitle="Admin only. Users are deactivated, not deleted. A new user starts with no modules until you assign them under Permissions."
        />
        <CardBody className="space-y-2">
          {users.map((u) => (
            <UserRow key={u.id} u={u} tenants={tenants} isSelf={u.id === self?.id} />
          ))}
        </CardBody>
      </Card>

      <div className="space-y-4">
        <Card as="section">
          <CardHeader
            title="Add new user"
            subtitle="Rights are part of creating the account; the default is no modules at all."
          />
          <CardBody>
            <AddUserForm tenants={tenants} />
          </CardBody>
        </Card>

        {/* Rights changes only. Personnel changes (bank details, pay, contract
            terms) live on the personnel file behind Staff, because `admin` is
            not a general key in this app — an admin who does not hold Staff
            reads grants here and pay history nowhere. */}
        <Card as="section">
          <CardHeader
            title="Permission changes"
            subtitle="Who changed whose access, and what it was before. Personnel changes are on the employee's own page."
          />
          <CardBody>
            <ChangeLogList
              url="/users/change-log"
              queryKey={["users", "change-log"]}
              emptyTitle="No permission changes recorded yet."
              emptyHint="Entries appear from the next time somebody's module or company access is edited."
            />
          </CardBody>
        </Card>
      </div>
    </div>
  );
}
