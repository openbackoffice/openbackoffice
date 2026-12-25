import type { AiPreset, AiTaskConfig } from "@/lib/types";

const trim = (url: string) => url.trim().replace(/\/$/, "").toLowerCase();

/** Which preset the Provider dropdown shows for the URL in the form.
 *
 *  For the STORED URL the backend's answer (`preset_key`) wins: since NI-1 it
 *  recognises any local endpoint on Ollama's port, not only the preset's own
 *  prefill address — the bot's rows carry the box's LAN IP, the preset says
 *  localhost. Comparing strings here as well would be a second copy of that
 *  rule, and the two copies had already disagreed ("Custom…" on a row the
 *  backend called Ollama). Only a URL the user is still typing is matched
 *  literally, because the backend has not seen it yet. */
export function activePresetFor(
  presets: AiPreset[],
  formBaseUrl: string,
  task: Pick<AiTaskConfig, "stored_base_url" | "preset_key">,
): AiPreset | undefined {
  if (task.preset_key && trim(formBaseUrl) === trim(task.stored_base_url)) {
    return presets.find((p) => p.key === task.preset_key);
  }
  return presets.find((p) => trim(p.base_url) === trim(formBaseUrl));
}
