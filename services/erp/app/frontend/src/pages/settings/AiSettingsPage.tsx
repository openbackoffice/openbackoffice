import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { AiProvider, AiTaskConfig } from "@/lib/types";
import { Badge, Card, Skeleton } from "@/components/ui";
import AiInstanceSection from "@/components/settings/AiInstanceSection";
import { AiTaskList } from "@/components/settings/AiProviderSection";
import AssistantRouteSection from "@/components/settings/AssistantRouteSection";
import AiUsageSection from "@/components/settings/AiUsageSection";
import AssistantCard from "@/components/settings/AssistantCard";
import MeetingVocabularyCard from "@/components/settings/MeetingVocabularyCard";
import { SettingsSection, useOpenSections } from "@/components/settings/SettingsSection";

/** Settings → AI.
 *
 *  2026-08-01 (the operator): AI got its own menu instead of living in Integrations,
 *  because routing decisions and a bill are touched for different reasons than
 *  mailbox passwords.
 *
 *  AI-SET-1 (the operator, 2026-11-30): the page had grown into one list of every
 *  task in the registry, in registry order, followed by the messenger rule,
 *  the machine and the bill. It is now one collapsible section per module,
 *  in the order of `ai_provider.GROUPS`, and a task nothing here can call is
 *  not shown at all: a module switched off, no company running the X search,
 *  no private (enclave) lane, no messenger bot. The server decides that
 *  (`in_use`, with its reason), so the rule exists once. Hiding never touches
 *  a stored row; switching the module back on brings the card back as it was.
 *
 *  Two cards moved here from Settings → Instance in the same round, because
 *  they are AI settings: "Assistant" (the name, and what the AI is told about
 *  the business) under General, and the transcription vocabulary under
 *  Meetings.
 *
 *  A section that needs attention (a task in use that is not configured) is
 *  open when the page loads; everything else starts closed, so the page reads
 *  as a table of contents first.
 */

/** Sections that are not task groups. */
const MACHINE = "machine";
const COSTS = "costs";

export default function AiSettingsPage() {
  const { user } = useAuth();
  const isAdmin = user?.role === "admin";
  const { data, isLoading } = useQuery<AiProvider>({
    queryKey: ["ai-provider"],
    queryFn: () => api.get("/settings/ai-provider").then((r) => r.data),
    enabled: isAdmin,
  });

  const shown = (data?.tasks ?? []).filter((t) => t.in_use);
  const byGroup = (key: string): AiTaskConfig[] => shown.filter((t) => t.group === key);
  const needsAttention = (data?.groups ?? [])
    .filter((g) => byGroup(g.key).some((t) => !t.configured))
    .map((g) => g.key);
  const { isOpen, toggle } = useOpenSections(needsAttention);

  if (!isAdmin) {
    return <p className="text-sm text-gray-400">Admin access required.</p>;
  }
  if (isLoading || !data) return <Skeleton className="h-64 max-w-4xl" />;

  /** What a group's section holds besides its task cards. */
  const extras: Record<string, ReactNode> = {
    general: <AssistantCard />,
    meetings: <MeetingVocabularyCard />,
    assistant: (
      <Card className="p-4 md:p-6">
        <AssistantRouteSection />
      </Card>
    ),
  };

  return (
    <div className="max-w-4xl space-y-2">
      <p className="text-sm text-gray-500 pb-2">
        Each kind of AI call is routed on its own, so the frequent cheap ones can run on the
        self-hosted model while others use the cloud. Only what this installation uses is shown.
        Keys are stored encrypted and never shown again; leave a field empty to inherit it.
      </p>

      <SettingsSection
        id={MACHINE}
        title="This machine"
        description="What this hardware can run, and whether cloud AI is allowed here."
        open={isOpen(MACHINE)}
        onToggle={toggle}
      >
        <Card className="p-4 md:p-6">
          <AiInstanceSection />
        </Card>
      </SettingsSection>

      {data.groups.map((group) => {
        const tasks = byGroup(group.key);
        // A group with nothing in use here is not drawn, its extras included:
        // the vocabulary is for meeting recordings and the rule for the
        // messenger, and neither means anything without them.
        if (tasks.length === 0) return null;
        const missing = tasks.filter((t) => !t.configured).length;
        return (
          <SettingsSection
            key={group.key}
            id={group.key}
            title={group.label}
            description={tasks.map((t) => t.label).join(" · ")}
            summary={<GroupSummary count={tasks.length} missing={missing} />}
            open={isOpen(group.key)}
            onToggle={toggle}
          >
            {extras[group.key]}
            <Card className="p-4 md:p-6">
              <AiTaskList tasks={tasks} presets={data.presets} />
            </Card>
          </SettingsSection>
        );
      })}

      <SettingsSection
        id={COSTS}
        title="Usage and cost"
        description="Calls, tokens and money per month, task and model, and the price list."
        open={isOpen(COSTS)}
        onToggle={toggle}
      >
        <Card className="p-4 md:p-6">
          <AiUsageSection />
        </Card>
      </SettingsSection>
    </div>
  );
}

function GroupSummary({ count, missing }: { count: number; missing: number }) {
  return (
    <>
      {missing > 0 && <Badge tone="warning">{missing} not configured</Badge>}
      <Badge tone="neutral">
        {count} {count === 1 ? "task" : "tasks"}
      </Badge>
    </>
  );
}
