import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import { api } from "@/lib/api";

/**
 * The permanent "this instance is not armed" strip (SAFE-1b, E4).
 *
 * Shown to everyone, not only admins: the person who wonders why no mail
 * arrived is rarely the one who can arm the instance, and a silent no-op is
 * exactly what the 2026-09-10 incident taught us not to build. Admins get a
 * link to Settings → Instance; everyone else gets the plain fact.
 *
 * Nothing here is a hash — the banner endpoint does not return one.
 */

export interface InstanceBanner {
  identity_known: boolean;
  enforce: boolean;
  unarmed_channels: string[];
}

export const CHANNEL_LABEL: Record<string, string> = {
  mail: "Mail",
  ai_cloud: "AI (cloud)",
  ai_local: "AI (local)",
  social: "Social",
  website: "Company website",
  feeds: "Calendar feeds",
  btcpay: "BTCPay",
  boltcard: "Bolt Card",
  messenger: "Messenger bot",
};

export default function InstanceArmingBanner() {
  const { user } = useAuth();
  const { data } = useQuery<InstanceBanner>({
    queryKey: ["instance-banner"],
    queryFn: () => api.get("/instance/banner").then((r) => r.data),
    staleTime: 60_000,
    enabled: !!user,
  });

  if (!data) return null;
  if (data.identity_known && data.unarmed_channels.length === 0) return null;

  const what = data.identity_known
    ? data.unarmed_channels.map((c) => CHANNEL_LABEL[c] ?? c).join(", ")
    : "every channel — this machine has no identity";
  const effect = data.enforce
    ? "Nothing goes out on these channels."
    : "Observe mode: calls still go out and are logged.";

  return (
    <div
      role="status"
      className="bg-amber-50 border-b border-amber-200 text-amber-800 text-xs px-4 sm:px-6 py-1.5 flex flex-wrap items-center gap-x-2 gap-y-1"
    >
      <span className="font-medium">This instance is not armed for {what}.</span>
      <span>{effect}</span>
      {user?.role === "admin" && (
        <Link to="/settings/instance" className="underline underline-offset-2 hover:text-amber-900">
          Settings → Instance
        </Link>
      )}
    </div>
  );
}
