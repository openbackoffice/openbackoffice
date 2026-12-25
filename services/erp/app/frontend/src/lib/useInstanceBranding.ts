import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { InstanceBranding } from "@/lib/types";
import type { Theme } from "@/lib/useAppearance";

/** The product's name — what an installation is called until its admin names it. */
export const PRODUCT_NAME = "OpenBackoffice";

/** ID-2: what the assistant is called until an admin names it (the
 *  server's `instance_values.DEFAULT_ASSISTANT_NAME`). Shown while loading. */
export const DEFAULT_ASSISTANT_NAME = "Assistant";

export const BRANDING_QUERY_KEY = ["branding"] as const;

/**
 * The installation's own name and logo (NI-2), for the login page and the app
 * header. GET /branding is public because the login page needs it before
 * anyone is signed in.
 *
 * Until NI-2 both screens showed a compiled-in company mark. Now a fresh
 * installation shows the product name as text, and a logo appears once the
 * admin uploads one in Settings → Instance. `logoFor` picks the variant for
 * the theme ON SCREEN and falls back to the other one: a single uploaded logo
 * is shown in both themes rather than not at all.
 */
export function useInstanceBranding() {
  const { data } = useQuery<InstanceBranding>({
    queryKey: BRANDING_QUERY_KEY,
    queryFn: () => api.get("/branding").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  const name = data?.name?.trim() ?? "";
  const assistantName = data?.assistant_name?.trim() || DEFAULT_ASSISTANT_NAME;
  return {
    loaded: data !== undefined,
    /** ID-2: the Streams assistant's name on this installation. */
    assistantName,
    /** How a post summons it: `@` + the name in lower case. */
    assistantMention: `@${assistantName.toLowerCase()}`,
    /** The chosen name, or "" when none is set. */
    name,
    /** What to call the installation in a label: the chosen name or the product's. */
    label: name || PRODUCT_NAME,
    logoFor(theme: Theme): string | null {
      if (!data) return null;
      return theme === "dark"
        ? data.logo_dark_url ?? data.logo_url
        : data.logo_url ?? data.logo_dark_url;
    },
  };
}
