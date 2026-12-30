import { useLocation } from "react-router-dom";
import type { IconName } from "@/components/Icon";
import { useAuth } from "@/contexts/AuthContext";
import { topicForPath } from "@/lib/help-content";

export interface AccountLink {
  label: string;
  to: string;
  icon: IconName;
}

/** What hangs off a person rather than off a module: the desktop's account menu
 *  and the lower half of the phone's More sheet show the same entries, so they
 *  come from the same place.
 *
 *  "Edit layout" was in the dashboard's page header until FB6; the operator: "dafür
 *  soll man da rein nicht 1-click weg". Help lost its `?` icon in the same round
 *  and carries the CURRENT screen's topic instead of a generic index. */
export function useAccountLinks(): AccountLink[] {
  const { user, can } = useAuth();
  const { pathname } = useLocation();
  return [
    { label: "Profile", to: "/settings/profile", icon: "user" as const },
    ...(user?.role === "admin"
      ? [{ label: "Administration", to: "/settings/users", icon: "settings" as const }]
      : []),
    ...(can("dashboard") ? [{ label: "Edit layout", to: "/?edit=1", icon: "grid" as const }] : []),
    { label: "Help", to: `/help?topic=${topicForPath(pathname)}`, icon: "help" as const },
  ];
}
