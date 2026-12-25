import { Outlet } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import ModuleNav from "@/components/ModuleNav";
import { PageHeader } from "@/components/ui";

// Full width since 14-C: Users and Company lay their sections out in two
// columns (the operator 2026-07-27 — "Add new user" on the right edge, the Company
// sub-sections on the right half), which a max-w-4xl shell made impossible.
// Pages that want a readable line length cap themselves.

export default function SettingsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";

  const links = [
    { to: "profile", label: "Profile" },
    // Not admin-only (FB10): the trash shows you what YOU deleted, and the
    // person who needs it most is the one who just made the mistake.
    { to: "trash", label: "Trash" },
    ...(isAdmin
      ? [
          { to: "users", label: "Users" },
          { to: "company", label: "Company" },
          { to: "integrations", label: "Integrations" },
          { to: "ai", label: "AI" },
          { to: "instance", label: "Instance" },
        ]
      : []),
  ];

  return (
    <div className="space-y-4">
      <PageHeader title="Settings" />

      <ModuleNav ariaLabel="Settings sections" links={links} />

      <Outlet />
    </div>
  );
}
