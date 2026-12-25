import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Segmented } from "@/components/ui";

/** Where the messenger assistant plans and writes its answer (BOT-1b, D199;
 *  BOT-1e, E105).
 *
 *  Reading and condensing always run on this machine. Planning goes to the
 *  cloud ("Assistant: planning (cloud)") while cloud AI is armed, and sees only
 *  the question, the list of what the user may read and, for a follow-up, the
 *  earlier question and its plan; otherwise it runs locally. This rule decides
 *  only the last stage. "auto" is the operator's choice of 2026-11-25: local when one or two
 *  sources are enough, the cloud when facts from several sources have to be
 *  brought together. The cloud only ever receives the condensed facts, and only
 *  while cloud AI is armed on this machine; otherwise the answer stays local and
 *  the bot's status line says so. The server refuses any other value, so a typo
 *  cannot quietly become "auto". */

type Route = "local" | "auto" | "cloud";
const KEY = "bot_answer_route";

export default function AssistantRouteSection() {
  const qc = useQueryClient();
  const { data } = useQuery<{ key: string; value: string | null }[]>({
    queryKey: ["settings"],
    queryFn: () => api.get("/settings").then((r) => r.data),
  });
  const stored = data?.find((s) => s.key === KEY)?.value;
  const value: Route = stored === "local" || stored === "cloud" ? stored : "auto";

  const save = useMutation({
    mutationFn: (next: Route) => api.put(`/settings/${KEY}`, { value: next }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["settings"] }),
  });

  return (
    <div>
      {/* AI-SET-1: the section around this is titled "Messenger assistant"
          now, so the card says which decision it holds. */}
      <h3 className="text-base font-medium text-gray-900">Who writes the answer</h3>
      <p className="text-xs text-gray-500 mt-1 mb-3">
        Free questions to the messenger bot are read and condensed on this machine. While cloud
        AI is armed here, the cloud plans what to read: it sees the question, the list of data
        the user may read and, for a follow-up, the earlier question, never anything read from
        the ERP. This rule decides who writes the answer; the cloud then receives the condensed
        facts, never whole mails or documents.
      </p>
      <p className="text-xs text-gray-500 mb-3">
        Meeting notes sent to the bot become CRM drafts in the cloud too while cloud AI is armed:
        the cloud gets the typed text or the transcript, never the audio, and nothing is saved
        until the user taps Save.
      </p>
      <Segmented<Route>
        ariaLabel="Who writes the assistant's answer"
        value={value}
        onChange={(next) => save.mutate(next)}
        options={[
          { value: "local", label: "Always local" },
          { value: "auto", label: "Cloud for several sources" },
          { value: "cloud", label: "Always cloud" },
        ]}
      />
      {save.isError && (
        <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2 mt-3">
          Could not save that. The previous rule is still in force.
        </p>
      )}
    </div>
  );
}
