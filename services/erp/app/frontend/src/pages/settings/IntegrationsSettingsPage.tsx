import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@/contexts/AuthContext";
import { api } from "@/lib/api";
import type { TenantBasic } from "@/lib/types";
import CalendarsSection from "@/components/settings/CalendarsSection";
import MailAccountsSection from "@/components/settings/MailAccountsSection";
import ApiTokensSection from "@/components/settings/ApiTokensSection";
import BackupStatusSection from "@/components/settings/BackupStatusSection";
import DocumentIntakeSection from "@/components/settings/DocumentIntakeSection";
import SystemEmailSection from "@/components/settings/SystemEmailSection";
import InvitationEmailSection from "@/components/settings/InvitationEmailSection";
import { Card } from "@/components/ui";

/** Calendars by address, shared with a company or everyone (CAL-MULTI). */
function SharedCalendarsCard() {
  const { data: tenants = [] } = useQuery<TenantBasic[]>({
    queryKey: ["tenants-basic"],
    queryFn: () => api.get("/tenants/basic").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  return (
    <Card className="p-4 md:p-6">
      <CalendarsSection scope="shared" tenants={tenants} />
    </Card>
  );
}

/** The shared mailboxes (Session 18). Their own card rather than a section of
 *  another: this is the screen the operator asked for by name, and a mailbox list with
 *  its own add/edit/test flows is not a two-field integration. */
function CompanyMailboxesCard() {
  const { data: tenants = [] } = useQuery<TenantBasic[]>({
    queryKey: ["tenants-basic"],
    queryFn: () => api.get("/tenants/basic").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  return (
    <Card className="p-4 md:p-6">
      <MailAccountsSection scope="company" tenants={tenants} />
    </Card>
  );
}

function DocumentIntakeCard() {
  const { data: tenants = [] } = useQuery<TenantBasic[]>({
    queryKey: ["tenants-basic"],
    queryFn: () => api.get("/tenants/basic").then((r) => r.data),
  });
  return (
    <Card className="p-4 md:p-6">
      <DocumentIntakeSection tenants={tenants} />
    </Card>
  );
}

/** Two columns on a wide screen, grouped by subject (D128, the operator 2026-07-31:
 *  "emails rechte seite, damit übersichtlicher […] auch rechte seite nutzen,
 *  damit man nicht so weit scrollen muss").
 *
 *  Everything that sends or receives mail goes right; the machinery — documents,
 *  tokens, calendar — goes left. That split is what makes the column headings
 *  honest rather than decorative, and it is why the cards were NOT simply dealt
 *  out alternately: a two-column layout whose columns mean nothing is just a
 *  narrower single column. (AI moved to its own page on 2026-08-01.)
 *
 *  The breakpoint is a rem measure, not a px one (14-D): `2xl:` is a media query
 *  and a media query cannot see the text scale, so at 150% the two columns would
 *  still apply at a width where each is too narrow for its own form. Asking "do
 *  two 24rem columns still fit?" re-answers itself at every scale. The cards
 *  drop their max-width because the column now provides it.
 *
 *  24rem, not 28: measured rather than guessed. The default text scale is 125%,
 *  which makes 1rem = 20px, so 28rem asks for 1136px of content area — more than
 *  a 1440px window has beside the sidebar, and the layout the operator asked for would
 *  never have appeared on his screen. At 150% one column is still the right
 *  answer and this threshold produces it.
 */
export default function IntegrationsSettingsPage() {
  const { user } = useAuth();
  if (user?.role !== "admin") {
    return <p className="text-sm text-gray-400">Admin access required.</p>;
  }

  return (
    <div className="grid grid-cols-[repeat(auto-fit,minmax(min(24rem,100%),1fr))] gap-4 items-start max-w-6xl">
      <div className="space-y-4 min-w-0">
        <DocumentIntakeCard />
        {/* The AI provider and usage cards moved to Settings → AI on
            2026-08-01. This page had become "everything with a credential",
            and the AI settings are not one integration among those. */}
        <Card className="p-4 md:p-6">
          <ApiTokensSection />
        </Card>
        <SharedCalendarsCard />
        {/* Left column: this is machinery, not correspondence. It is also the
            only card on the page that reports rather than configures, which is
            why it sits last — nothing here needs saving. */}
        <Card className="p-4 md:p-6">
          <BackupStatusSection />
        </Card>
      </div>
      <div className="space-y-4 min-w-0">
        <CompanyMailboxesCard />
        <Card className="p-4 md:p-6">
          <SystemEmailSection />
        </Card>
        {/* Directly under the account that sends it: the invitation is the one
            piece of correspondence this system writes on its own behalf, and
            when it fails the two cards are read together. */}
        <Card className="p-4 md:p-6">
          <InvitationEmailSection />
        </Card>
      </div>
    </div>
  );
}
