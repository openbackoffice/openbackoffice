import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import type { InboxResponse } from "@/lib/types";
import { formatMailDate, senderLabel } from "@/lib/mailFormat";
import { useAuth } from "@/contexts/AuthContext";
import Icon from "@/components/Icon";
import { Card, CardBody, CardHeader, ScrollArea } from "@/components/ui";

// Session 18 / D95, the contact side of "attach mails to CRM contacts": the
// correspondence with this person or company, on their own page.
//
// No new endpoint — the inbox filter `contact_person_id` / `contact_company_id`
// has been there since Session 8; it was only ever reachable from inside the
// mail workspace. Two calls rather than one because the filter is per folder
// and a conversation is only readable with both halves of it (the same reason
// GET /threads interleaves INBOX and Sent).

const LIMIT = 25;

interface Props {
  apiBase: "persons" | "companies";
  targetId: number;
}

export default function ContactMailsSection({ apiBase, targetId }: Props) {
  const { can } = useAuth();
  const paramName = apiBase === "persons" ? "contact_person_id" : "contact_company_id";

  const { data, isLoading } = useQuery({
    // "contact-mails" is the key the mail workspace invalidates after attaching
    // or detaching, so this card updates without a reload.
    queryKey: ["contact-mails", apiBase, targetId],
    queryFn: async () => {
      const [inbox, sent] = await Promise.all([
        api.get<InboxResponse>("/mail/inbox", {
          params: { [paramName]: targetId, folder: "INBOX", limit: LIMIT },
        }),
        api.get<InboxResponse>("/mail/inbox", {
          params: { [paramName]: targetId, folder: "Sent", limit: LIMIT },
        }),
      ]);
      const items = [...inbox.data.items, ...sent.data.items].sort(
        (a, b) => b.received_at.localeCompare(a.received_at),
      );
      return { items, total: inbox.data.total + sent.data.total };
    },
    // The mail module gates this card. Hiding it is a courtesy, not the
    // guard — the endpoint refuses on its own (Session 12 rule: hiding a nav
    // entry is not a permission).
    enabled: can("mail"),
  });

  if (!can("mail")) return null;

  const items = data?.items ?? [];

  return (
    <Card>
      <CardHeader
        title="Mail"
        subtitle={data && data.total > items.length ? `${items.length} of ${data.total}` : undefined}
      />
      <CardBody>
        {isLoading && <p className="text-xs text-gray-400">Loading…</p>}
        {!isLoading && items.length === 0 && (
          <p className="text-xs text-gray-400">
            No mail attached yet. Mails link themselves when the address matches
            {/* FB4 — a company also shows the mail of the people affiliated
                with it, which is where business correspondence actually
                arrives. Saying so here matters mainly in the empty case: it
                tells you that linking a person is a way to fill this card. */}
            {apiBase === "companies" && ", including mail to and from the people listed on this company"}
            ; you can also attach one by hand from the mail workspace.
          </p>
        )}
        {items.length > 0 && (
          <ScrollArea max="lg">
            <ul className="space-y-1">
              {items.map((m) => (
                <li key={m.id}>
                  <Link
                    to={`/mail?mail=${m.id}${m.imap_folder === "Sent" ? "&folder=Sent" : ""}`}
                    className="block text-sm py-1.5 px-2 bg-card-raised rounded-lg hover:bg-gray-100 transition-colors"
                  >
                    <span className="flex items-center justify-between gap-2">
                      <span className="text-gray-900 truncate">
                        {m.imap_folder === "Sent" && (
                          <span className="text-gray-400 mr-1" title="Sent by us"><Icon name="external" inline /></span>
                        )}
                        {m.subject || "(no subject)"}
                      </span>
                      <span className="text-xs text-gray-400 flex-shrink-0 tabular-nums">
                        {formatMailDate(m.received_at)}
                      </span>
                    </span>
                    <span className="block text-xs text-gray-400 truncate mt-0.5">
                      {senderLabel(m)}
                      {m.attachment_count > 0 && <span className="ml-1"><Icon name="paperclip" inline /></span>}
                    </span>
                  </Link>
                </li>
              ))}
            </ul>
          </ScrollArea>
        )}
      </CardBody>
    </Card>
  );
}
