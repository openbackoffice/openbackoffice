import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { AiInstance, AiKeyFileState } from "@/lib/types";
import { Badge, TableWrap, Td, Th } from "@/components/ui";
import { appLocale } from "@/lib/regional";

/** What this machine can do with AI, and whether it may use the cloud (AI-1b).
 *
 *  Read-only on purpose. The tier is MEASURED on the host by ai-hwprobe.py and
 *  changed there with `--accept`; offering a dropdown here would let someone
 *  pick "L" on a box that cannot load the L models. The cloud part is not a
 *  switch either: arming lives in Settings → Instance, the key in the routing
 *  form next door. This panel answers the question both of them together
 *  decide — can the bot, the night jobs and the ERP reach the cloud from here?
 */
const KEY_FILE_TEXT: Record<AiKeyFileState, string> = {
  written: "Handed to the bot and night jobs on this machine.",
  unarmed: "Not handed out: AI (cloud) is not armed for this machine.",
  no_key: "Not handed out: no PPQ key is stored in the routing form.",
  no_dir: "Not handed out: the key directory is not mounted on this host.",
  error: "Could not be written — see the backend log.",
  pending: "Not checked yet since the backend started (within 30 seconds).",
};

const PLACEMENT_TEXT: Record<string, string> = {
  gpu: "GPU",
  cpu: "CPU only",
  any: "any",
};

function formatMeasured(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(appLocale(), { dateStyle: "medium", timeStyle: "short" });
}

export default function AiInstanceSection() {
  const { data, isLoading } = useQuery<AiInstance>({
    queryKey: ["ai-instance"],
    queryFn: () => api.get("/settings/ai-instance").then((r) => r.data),
  });

  const cloudOn = !!data && data.cloud_armed && data.cloud_key_set && data.key_file === "written";

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-base font-medium text-gray-900">AI on this machine</h3>
        <p className="text-xs text-gray-500 mt-1">
          The tier is measured on the host, not chosen here. Cloud AI runs only when it is armed
          for this machine and a key is stored — for the ERP and for every program on the box.
        </p>
      </div>

      {isLoading || !data ? (
        <p className="text-xs text-gray-400">Loading…</p>
      ) : (
        <div className="space-y-4">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
            <dt className="text-gray-500">Cloud AI</dt>
            <dd className="flex flex-wrap items-center gap-2">
              <Badge tone={cloudOn ? "success" : "warning"}>
                {cloudOn ? "Available" : "Local only"}
              </Badge>
              <Badge tone={data.cloud_armed ? "success" : "neutral"}>
                {data.cloud_armed ? "Armed" : "Not armed"}
              </Badge>
              <Badge tone={data.cloud_key_set ? "success" : "neutral"}>
                {data.cloud_key_set ? "Key stored" : "No key"}
              </Badge>
            </dd>
            <dt className="text-gray-500">Key for the box</dt>
            <dd className="text-gray-700">{KEY_FILE_TEXT[data.key_file]}</dd>
            <dt className="text-gray-500">Local AI</dt>
            <dd>
              <Badge tone={data.local_armed ? "success" : "neutral"}>
                {data.local_armed ? "Armed" : "Not armed"}
              </Badge>
            </dd>
          </dl>

          {!data.catalog ? (
            <p className="text-sm text-red-700">
              The model catalog is not mounted, so no tier or local model can be shown.
            </p>
          ) : !data.profile ? (
            <p className="text-sm text-gray-700">
              This machine has not been measured yet. Run <code>python3 ai/ai-hwprobe.py</code> on
              the host; until then the bot has no local model.
            </p>
          ) : (
            <div className="space-y-3">
              <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 text-sm">
                <dt className="text-gray-500">Tier</dt>
                <dd className="flex flex-wrap items-center gap-2">
                  <Badge tone="accent">{data.profile.tier}</Badge>
                  {data.profile.tier_proposed !== data.profile.tier && (
                    <Badge tone="warning" title={data.profile.tier_reasons.join("; ")}>
                      Probe proposes {data.profile.tier_proposed}
                    </Badge>
                  )}
                </dd>
                <dt className="text-gray-500">Measured</dt>
                <dd className="text-gray-700">{formatMeasured(data.profile.measured_at)}</dd>
                <dt className="text-gray-500">Hardware</dt>
                <dd className="text-gray-700 min-w-0 break-words">
                  {data.profile.cpu}
                  {data.profile.ram_gb != null && ` · ${data.profile.ram_gb} GB RAM`}
                  {` · ${data.profile.accelerator}`}
                  {data.profile.accelerator_mem_gb != null &&
                    data.profile.accelerator !== "none" &&
                    ` (${data.profile.accelerator_mem_gb} GB usable)`}
                </dd>
                <dt className="text-gray-500">Why</dt>
                <dd className="text-xs text-gray-500">{data.profile.tier_reasons.join(" · ")}</dd>
              </dl>

              <TableWrap>
                <table className="w-full text-sm">
                  <thead>
                    <tr>
                      <Th>Job</Th>
                      <Th>Model</Th>
                      <Th>Runs on</Th>
                      <Th className="text-right">Measured</Th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.local_lanes.map((l) => (
                      <tr key={l.lane}>
                        <Td className="text-gray-500">{l.lane}</Td>
                        <Td title={l.model}>{l.label}</Td>
                        <Td>{PLACEMENT_TEXT[l.placement] ?? "?"}</Td>
                        <Td className="text-right tabular-nums">
                          {l.error
                            ? "failed"
                            : l.gen_tps != null
                              ? `${l.gen_tps} tok/s`
                              : l.docs_per_s != null
                                ? `${l.docs_per_s} docs/s`
                                : "—"}
                        </Td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableWrap>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
