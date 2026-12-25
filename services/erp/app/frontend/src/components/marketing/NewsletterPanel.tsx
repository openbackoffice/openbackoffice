import { useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "@/lib/api";
import { useToast } from "@/components/Toast";
import type { ContentCampaignCreated, ContentItem } from "@/lib/types";
import { Button, Card, CardBody, Eyebrow, Modal } from "@/components/ui";

/** From a newsletter draft to a campaign draft (Session BLOG-4).
 *
 *  WHAT THIS SCREEN IS FOR, IN the operator’s OWN WORDS
 *  ---------------------------------------------
 *  *"Aus Idea-Items auch Newsletter machen können, dann haben wir den Kreis
 *  wirklich geschlossen: Social, Newsletter, Blog — alles aus einer zentralen
 *  Content- und Kommunikationsplattform."* (Durchspielrunde 2026-08-28.)
 *
 *  It is deliberately the twin of `WebsitePanel` (was `WordPressPanel`) and sits in the same place
 *  for the same reason: the last step of the work, below the drafting panel,
 *  after the final pass rather than before it.
 *
 *  ⚠️ **What it creates is a campaign DRAFT and nothing is sent.** The
 *  confirmation says so in as many words, because "Create the campaign" beside
 *  a list of 92 subscribers is a sentence a person can read two ways, and only
 *  one of them is recoverable. The send lives in Marketing, behind its own
 *  screen, its own mailbox choice and its own progress view.
 *
 *  ⚠️ **The German half is left empty on purpose** (the operator, 2026-08-29: *"Nur
 *  EN generieren, DE schreibst du"*). That is stated here rather than
 *  discovered in the campaign composer, because the campaign will not go out
 *  without it: `POST /send` refuses a campaign whose text is missing in a
 *  language it would render, and a person who was not told would meet that
 *  refusal minutes before sending.
 */
export default function NewsletterPanel({
  item,
  dirty,
}: {
  /** The SAVED entry. Null while the composer holds an unsaved draft — the
   *  route reads the stored body, and there is none yet. */
  item: ContentItem | null;
  /** Whether the text field differs from what is stored. The route copies the
   *  SAVED body, so creating with unsaved edits would mail yesterday's text. */
  dirty: boolean;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [confirming, setConfirming] = useState(false);
  const [result, setResult] = useState<ContentCampaignCreated | null>(null);

  const create = useMutation({
    mutationFn: async () => {
      const { data } = await api.post<ContentCampaignCreated>(
        `/content/items/${item?.id}/campaign`,
        {},
      );
      return data;
    },
    onSuccess: (data) => {
      setConfirming(false);
      setResult(data);
      // The campaign lists are another module's cache and they are now stale by
      // exactly one row.
      queryClient.invalidateQueries({ queryKey: ["campaigns"] });
      toast("Campaign draft created. Nothing has been sent.", "success");
    },
    onError: (error: unknown) => {
      setConfirming(false);
      const detail =
        (error as { response?: { data?: { detail?: string } } })?.response?.data
          ?.detail ?? "The campaign could not be created.";
      toast(detail, "error");
    },
  });

  const blocker = !item
    ? "Save the newsletter first. The campaign is written from the stored text."
    : dirty
      ? "Save your changes first, or the campaign would carry the stored text rather than what is on screen."
      : !(item.title ?? "").trim()
        ? "Give the newsletter a title. It becomes the subject line."
        : null;

  return (
    <Card>
      <CardBody className="space-y-3">
        <Eyebrow>Send as a newsletter</Eyebrow>

        {blocker ? (
          <p className="text-sm text-gray-400">{blocker}</p>
        ) : (
          <>
            <p className="text-xs text-gray-400">
              Creates a campaign draft in Marketing with this text as the
              English version and the title as the subject. The German version
              is left for you to write, and the campaign will not send without
              it. Nothing goes out from here.
            </p>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => setConfirming(true)}
              disabled={create.isPending || result !== null}
            >
              {create.isPending ? "Creating…" : "Create the campaign draft"}
            </Button>
          </>
        )}

        {result && (
          <div className="space-y-1 text-sm">
            <p className="text-gray-600">
              Campaign #{result.campaign_id} · {result.channel_name}
            </p>
            <p className="text-xs text-gray-400">
              Subject: {result.subject}
            </p>
            {/* `/marketing` and not a deep link to the campaign: the campaign
                composer is a dialog inside `MarketingPage`, opened from the
                list, and there is no route that addresses one. Inventing a
                query parameter for it would be a second way into a screen whose
                only way in is the list. */}
            <Link className="text-xs underline" to="/marketing">
              Open Marketing to write the German version and send it
            </Link>
          </div>
        )}
      </CardBody>

      {confirming && (
        <Modal
          title="Create a campaign draft?"
          onClose={() => setConfirming(false)}
          footer={
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setConfirming(false)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                onClick={() => create.mutate()}
                disabled={create.isPending}
              >
                {create.isPending ? "Creating…" : "Create the draft"}
              </Button>
            </div>
          }
        >
          <div className="space-y-3 text-sm">
            <p>
              This copies the newsletter into Marketing as a{" "}
              <strong>draft</strong>. No mail is sent, and no recipient is
              contacted.
            </p>
            <p className="text-gray-500">
              The subject will be "{(item?.title ?? "").trim()}". The German
              version is left empty for you to write in the campaign composer,
              and the campaign will not send without it.
            </p>
          </div>
        </Modal>
      )}
    </Card>
  );
}
