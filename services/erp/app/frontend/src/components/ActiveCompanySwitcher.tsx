import { useAuth } from "@/contexts/AuthContext";
import { useTenants } from "@/components/TenantBadge";
import { useToast } from "@/components/Toast";
import { Select } from "@/components/ui";

/**
 * The active-company switcher shared by POS and Staff.
 *
 * ONE component since FB10 Teil 2b. It existed twice, character for character,
 * in `PosNav` and `StaffNav` — harmless while it was four lines, and exactly the
 * kind of duplicate that goes wrong the moment behaviour is added to it. This
 * round added behaviour.
 *
 * WHAT IT ACTUALLY DOES, which is more than the label suggests: it writes
 * `user.default_tenant_id`, the PROFILE default. Finance, the CRM defaults, the
 * dashboard and the theme all follow it. the operator met that as a surprise while
 * selling for the other company (FB10 durchspiel round) and chose to keep the
 * coupling rather than grow a second, module-local company state — that would
 * leave "I am on tenant B" meaning different things on different screens, which
 * is worse than a surprise you can undo.
 *
 * So the coupling stays and stops being silent: the toast says how far the
 * change reaches, and one click puts it back.
 */
export default function ActiveCompanySwitcher() {
  const { user, switchTenant } = useAuth();
  const tenants = useTenants();
  const toast = useToast();
  if (tenants.length === 0) return null;

  async function change(nextId: number) {
    const previous = user?.default_tenant_id ?? null;
    const previousName = tenants.find((t) => t.id === previous)?.display_name;
    await switchTenant(nextId);
    const nextName = tenants.find((t) => t.id === nextId)?.display_name ?? "another company";
    toast(
      `Active company is now ${nextName}, everywhere in the app.`,
      "success",
      previous !== null && previousName
        ? { label: `Back to ${previousName}`, onClick: () => void switchTenant(previous) }
        : undefined,
    );
  }

  return (
    <label className="flex items-center gap-2 text-xs text-gray-500 whitespace-nowrap">
      Active company
      <Select
        dense
        value={user?.default_tenant_id ?? ""}
        onChange={(e) => void change(Number(e.target.value))}
      >
        {tenants.map((t) => (
          <option key={t.id} value={t.id}>{t.display_name}</option>
        ))}
      </Select>
    </label>
  );
}
