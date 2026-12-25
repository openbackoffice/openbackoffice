import { Link } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import type { ModuleKey } from "@/lib/types";

/**
 * Route guard for a module (Session 12).
 *
 * This is UI courtesy, NOT the permission: a user who types the URL anyway gets
 * a readable card instead of a page full of failed requests, but what actually
 * protects the data is `require_module` on the backend router — every route is
 * checked server-side whether or not this component rendered.
 *
 * Deliberately not a redirect: sending someone to the dashboard they may not
 * hold either would bounce them around. Say what happened and who can fix it.
 */
export default function RequireModule({
  module,
  label,
  children,
}: {
  module: ModuleKey;
  label: string;
  children: JSX.Element;
}) {
  const { can, user } = useAuth();
  if (can(module)) return children;

  const hasNothing = Object.keys(user?.modules ?? {}).length === 0;
  // NI-2 b: a module switched off for the whole installation is refused to
  // admins too, and "ask an administrator for the right" would send an admin
  // looking for a right they already hold.
  const switchedOff = (user?.modules_switched_off ?? []).includes(module);
  if (switchedOff) {
    return (
      <div className="max-w-md mx-auto mt-16 bg-card border border-gray-200 rounded-xl p-6 text-center space-y-3">
        <h1 className="text-sm font-semibold text-gray-900">{label} is switched off</h1>
        <p className="text-xs text-gray-500 leading-relaxed">
          This installation does not run the {label} module. Its data is kept.{" "}
          {user?.role === "admin"
            ? "You can switch it back on under Settings, Instance."
            : "An administrator can switch it back on."}
        </p>
        {user?.role === "admin" && (
          <Link to="/settings/instance" className="inline-block text-xs text-accent-500 hover:underline">
            Open Settings, Instance
          </Link>
        )}
      </div>
    );
  }

  return (
    <div className="max-w-md mx-auto mt-16 bg-card border border-gray-200 rounded-xl p-6 text-center space-y-3">
      <h1 className="text-sm font-semibold text-gray-900">
        {hasNothing ? "No modules assigned yet" : `No access to ${label}`}
      </h1>
      <p className="text-xs text-gray-500 leading-relaxed">
        {hasNothing
          ? "Your account has not been given access to any module yet. An administrator can assign them under Settings, Users."
          : `Your account does not have access to the ${label} module. An administrator can grant it under Settings, Users.`}
      </p>
      <Link
        to="/settings/profile"
        className="inline-block text-xs text-accent-500 hover:underline"
      >
        Go to your profile
      </Link>
    </div>
  );
}
