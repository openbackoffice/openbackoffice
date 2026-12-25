import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import { Button, Eyebrow, TOUCH_TARGET, cx } from "@/components/ui";
import type {
  ModuleGrants,
  ModuleKey,
  PermissionLevel,
  PermissionRegistry,
  Tenant,
  UserPermissions,
} from "@/lib/types";

/**
 * Per-user permission matrix (Session 12, D42).
 *
 * Presets are a starting point, not a stored role: applying one fills in the
 * checkboxes, which stay editable. What gets saved is always the module list,
 * so the operator’s original wording ("anklickbar, welcher user welches modul") holds
 * without making an admin tick twelve boxes for the fourth bookkeeper.
 *
 * The module list and the presets come from the BACKEND registry, not from a
 * copy here — the same source the API gate reads, so the boxes cannot drift
 * away from what the server enforces.
 *
 * `PermissionMatrix` is the controlled, presentational half. It is shared by
 * the "Add new user" form and by the editor below, so rights can be set while
 * CREATING an account (feedback the operator 2026-07-25: having to create the user,
 * find it in the list and come back was a step too many) and the two screens
 * cannot drift apart.
 */

/** One look for all three chip rows here (preset, level, company) — they are
 *  the same control answering three questions, and before 14-C each carried
 *  its own slightly different class string. */
function chipCls(active: boolean): string {
  return cx(
    "text-xs px-2 py-1 rounded-lg border transition-colors",
    "focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
    // Three rows of these — preset, level, company — at 32px and a few pixels
    // apart. Granting the wrong permission by mis-tap is the one mistake on
    // this screen nobody notices until it matters.
    "inline-flex items-center justify-center",
    TOUCH_TARGET,
    active
      ? "border-accent-500 bg-accent-50 text-accent-700 font-medium"
      : "border-border bg-card-raised text-gray-500 hover:border-border-strong hover:text-gray-900",
  );
}

export function usePermissionRegistry() {
  return useQuery<PermissionRegistry>({
    queryKey: ["permission-registry"],
    queryFn: () => api.get("/users/permission-registry").then((r) => r.data),
    staleTime: Infinity, // static registry — refetching it per user is noise
  });
}

export function PermissionMatrix({
  registry,
  tenants,
  modules,
  tenantIds,
  preset,
  onChange,
  compact = false,
}: {
  registry: PermissionRegistry;
  tenants: Tenant[];
  modules: ModuleGrants;
  tenantIds: number[];
  preset: string | null;
  onChange: (next: {
    modules: ModuleGrants;
    tenantIds: number[];
    preset: string | null;
  }) => void;
  compact?: boolean;
}) {
  function setLevel(module: ModuleKey, level: PermissionLevel | null) {
    const next = { ...modules };
    if (level === null) delete next[module];
    else next[module] = level;
    // The selection no longer matches the preset it came from — say so rather
    // than keeping a label that has become a lie.
    onChange({ modules: next, tenantIds, preset: null });
  }

  function applyPreset(key: string) {
    const found = registry.presets.find((p) => p.key === key);
    if (!found) return;
    onChange({ modules: { ...found.modules }, tenantIds, preset: key });
  }

  function toggleTenant(tenantId: number) {
    onChange({
      modules,
      preset,
      tenantIds: tenantIds.includes(tenantId)
        ? tenantIds.filter((id) => id !== tenantId)
        : [...tenantIds, tenantId],
    });
  }

  const noModules = Object.keys(modules).length === 0;

  return (
    <div className="space-y-3">
      <div>
        <label className="text-xs text-gray-500">Start from a preset</label>
        <div className="flex flex-wrap gap-1.5 mt-1">
          {registry.presets.map((p) => (
            <button
              key={p.key}
              type="button"
              title={p.description}
              onClick={() => applyPreset(p.key)}
              className={chipCls(preset === p.key)}
            >
              {p.label}
            </button>
          ))}
        </div>
        {preset === null && !noModules && (
          <p className="text-xs text-gray-400 mt-1">Custom selection</p>
        )}
      </div>

      <div>
        <label className="text-xs text-gray-500">Modules</label>
        <div className={`mt-1 ${compact ? "space-y-0.5" : "space-y-1"}`}>
          {registry.modules.map((m) => {
            const held = modules[m.key] ?? null;
            return (
              <div key={m.key} className="flex items-center gap-2">
                <span className="text-sm text-gray-800 flex-1">{m.label}</span>
                {([null, "view", "manage"] as const).map((level) => (
                  <button
                    key={String(level)}
                    type="button"
                    onClick={() => setLevel(m.key, level)}
                    className={chipCls(held === level)}
                  >
                    {level === null ? "No access" : level === "view" ? "View" : "Manage"}
                  </button>
                ))}
              </div>
            );
          })}
        </div>
        {noModules && (
          // FB6: the second sentence used to stop at "that is the right
          // setting", which was true of the modules and silent about the half
          // that actually makes the account work. It read as confirmation while
          // the login was heading for an empty screen.
          // The place, not a direction: this matrix is rendered BOTH in the
          // edit dialog (where the link block sits below it) and in the "add
          // user" form (where it cannot, because the account does not exist
          // yet). "See below" was true in one of the two — caught by clicking,
          // not by the type checker.
          <p className="text-xs text-gray-500 bg-card-raised border border-border rounded px-2 py-1.5 mt-1.5">
            With no modules, this user sees only their own profile — plus the self-service
            page, but only once a personnel record is linked to the login, under
            Staff → the person → Master Data → “Login account”.
          </p>
        )}
      </div>

      <div>
        <label className="text-xs text-gray-500">Companies</label>
        <div className="flex flex-wrap gap-1.5 mt-1">
          {tenants.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => toggleTenant(t.id)}
              className={chipCls(tenantIds.includes(t.id))}
            >
              {t.display_name}
            </button>
          ))}
        </div>
        {tenantIds.length === 0 && (
          <p className="text-xs text-amber-700 bg-amber-50 rounded px-2 py-1.5 mt-1.5">
            Without a company this user sees no records at all, whatever modules are ticked.
          </p>
        )}
      </div>
    </div>
  );
}

/** "Who works here", as opposed to "what may this login open" (D169).
 *
 *  A deliberately separate control from the Companies chips above, because the
 *  two answer different questions and the real cases pull them apart: the operator
 *  holds rights at both companies and belongs on tenant A's card only, a colleague
 *  belongs on both. Folding this into the rights chips would have made the org
 *  chart a side effect of an access decision. */
export function StaffListingPicker({
  tenants,
  value,
  onChange,
}: {
  tenants: Tenant[];
  value: number[];
  onChange: (next: number[]) => void;
}) {
  return (
    <div>
      <label className="text-xs text-gray-500">Listed as staff at</label>
      <div className="flex flex-wrap gap-1.5 mt-1">
        {tenants.map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() =>
              onChange(
                value.includes(t.id) ? value.filter((id) => id !== t.id) : [...value, t.id]
              )
            }
            className={chipCls(value.includes(t.id))}
          >
            {t.display_name}
          </button>
        ))}
      </div>
      <p className="text-xs text-gray-400 mt-1">
        Puts this person on that company's contact card, so colleagues who cannot
        open Settings still find them. Separate from the companies above: those
        decide what this login may see.
      </p>
    </div>
  );
}

export default function PermissionEditor({
  userId,
  tenants,
  onClose,
}: {
  userId: number;
  tenants: Tenant[];
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [modules, setModules] = useState<ModuleGrants>({});
  const [tenantIds, setTenantIds] = useState<number[]>([]);
  const [staffTenantIds, setStaffTenantIds] = useState<number[]>([]);
  const [preset, setPreset] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const { data: registry } = usePermissionRegistry();

  const { data: current, isLoading } = useQuery<UserPermissions>({
    queryKey: ["user-permissions", userId],
    queryFn: () => api.get(`/users/${userId}/permissions`).then((r) => r.data),
  });

  useEffect(() => {
    if (current) {
      setModules(current.modules);
      setTenantIds(current.tenant_ids);
      setStaffTenantIds(current.crm_staff_tenant_ids);
      setPreset(current.role_preset);
    }
  }, [current]);

  async function save() {
    setSaving(true);
    try {
      const res = await api.put<UserPermissions>(`/users/${userId}/permissions`, {
        role_preset: preset,
        modules,
        tenant_ids: tenantIds,
        crm_staff_tenant_ids: staffTenantIds,
      });
      // A listing that carries dates or notes is kept rather than deleted, and
      // saying so beats a screen that quietly disagrees with the tickbox.
      for (const warning of res.data.crm_staff_warnings ?? []) toast(warning, "error");
      toast("Permissions saved");
      qc.invalidateQueries({ queryKey: ["user-permissions", userId] });
      qc.invalidateQueries({ queryKey: ["users"] });
      qc.invalidateQueries({ queryKey: ["companies"] });
      onClose();
    } catch (err) {
      toast(
        axios.isAxiosError(err)
          ? err.response?.data?.detail ?? "Could not save permissions."
          : "Could not save permissions.",
        "error"
      );
    } finally {
      setSaving(false);
    }
  }

  if (isLoading || !registry || !current) {
    return <p className="text-xs text-gray-400">Loading permissions…</p>;
  }

  // Read off the EDITED state, not off `current`: the admin who just picked the
  // Employee preset is exactly the person who needs the note below, and they
  // have not saved yet.
  const noModules = Object.keys(modules).length === 0;

  return (
    <div className="border border-border rounded-lg p-3 bg-card-raised space-y-3">
      <div>
        <Eyebrow>Permissions</Eyebrow>
        <p className="text-xs text-gray-400 mt-0.5">
          Modules decide what this user can open. Companies decide which firm's data they see.
          The two are independent.
        </p>
      </div>

      <PermissionMatrix
        registry={registry}
        tenants={tenants}
        modules={modules}
        tenantIds={tenantIds}
        preset={preset}
        onChange={({ modules: m, tenantIds: t, preset: p }) => {
          setModules(m);
          setTenantIds(t);
          setPreset(p);
        }}
      />

      <div className="border-t border-border pt-2">
        <StaffListingPicker
          tenants={tenants}
          value={staffTenantIds}
          onChange={setStaffTenantIds}
        />
      </div>

      {/* FB6 — this block used to render ONLY when the link already existed,
          which is the exact opposite of when it is needed. An admin ticking the
          Employee preset saw nothing here, and the note above the module list
          confirmed the setting was right ("With no modules, this user sees only
          their own profile"). Both were true and together they were misleading:
          without the link there is no self-service page either, so the account
          landed on "No modules assigned yet". Now it appears whenever it can be
          the missing piece, and says what is missing — D137 in reverse: not
          hiding what does not work, but showing what is absent. */}
      {(current.employee_links.length > 0 || preset === "employee" || noModules) && (
        <div className="border-t border-border pt-2">
          <p className="text-xs text-gray-500">Linked personnel record</p>
          {current.employee_links.length > 0 ? (
            <>
              {current.employee_links.map((link) => (
                <p key={link.employee_id} className="text-xs text-gray-700">
                  {link.full_name}
                  {link.position && ` · ${link.position}`}
                  {!link.is_active && (
                    <span className="text-amber-700"> · record deactivated</span>
                  )}
                </p>
              ))}
              <p className="text-xs text-gray-400 mt-0.5">
                This login sees its own master data, documents, leave and review under
                My page. Change the link on the employee's Master data tab
                (Staff → the person → Master Data → Login account).
              </p>
              {current.employee_links.some((link) => !link.is_active) && (
                <p className="text-xs text-amber-700 bg-amber-50 rounded px-2 py-1.5 mt-1.5">
                  The personnel record is deactivated, so My page stays empty and the menu
                  entry does not appear. Reactivate the record to restore it.
                </p>
              )}
            </>
          ) : (
            <p className="text-xs text-amber-700 bg-amber-50 rounded px-2 py-1.5 mt-1">
              No personnel record is linked to this login, so there is no self-service
              page — with no modules either, this account will see “No modules assigned
              yet”. Link it under Staff → the person → Master Data → “Login account”.
            </p>
          )}
        </div>
      )}

      <div className="flex items-center justify-end gap-2">
        <Button variant="ghost" size="sm" onClick={onClose}>
          Close
        </Button>
        <Button variant="primary" size="sm" onClick={save} disabled={saving}>
          {saving ? "Saving…" : "Save permissions"}
        </Button>
      </div>
    </div>
  );
}
