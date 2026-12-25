import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import RichTextArea, { type RichTextAreaHandle } from "@/components/rentals/RichTextArea";
import { useTenants } from "@/components/TenantBadge";
import type {
  CampaignStatus,
  NewsletterCampaign,
  NewsletterCampaignDetail,
  NewsletterCampaignClicks,
  NewsletterCampaignProgress,
  NewsletterCampaignRecipient,
  NewsletterCampaignSend,
  NewsletterChannel,
  NewsletterSendingAccount,
  NewsletterTestSendResult,
} from "@/lib/types";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Field,
  Input,
  Modal,
  ScrollArea,
  Select,
  Stat,
  cx,
} from "@/components/ui";

/** The newsletter composer (MK-2 Teil B).
 *
 *  Nothing here is built from scratch that already existed:
 *
 *  - `RichTextArea` is the TipTap wrapper the guest templates and the team
 *    signature use, unchanged, including its `insertText` handle for the
 *    placeholder chips.
 *  - **The preview comes from the SERVER**, through the same `render_html` the
 *    send uses. It is not rebuilt here, and that is the mistake
 *    `services/email.py:136-141` already paid for once: a preview approximated
 *    in the frontend is subtly wrong and nobody finds out until the mail is in
 *    somebody's inbox.
 *  - It renders in an **iframe with `sandbox=""`**, not `dangerouslySetInnerHTML`
 *    — the mail carries its own `<style>` block and those rules would otherwise
 *    apply to the whole app (`InvitationEmailSection.tsx:191-200`).
 *
 *  The polling interval is the one adaptive `refetchInterval` in the repo
 *  besides `CollaborationPage.tsx:100`: 10 seconds while a run is going, off
 *  afterwards. A run takes 16-25 minutes, which is far past what "button
 *  disabled plus a toast at the end" can carry. */

const STATUS_LABEL: Record<CampaignStatus, string> = {
  draft: "Draft",
  sending: "Sending",
  sent: "Sent",
  cancelled: "Cancelled",
  failed: "Failed",
  automation: "Welcome mail",
};

const STATUS_TONE: Record<CampaignStatus, "neutral" | "info" | "success" | "danger"> = {
  draft: "neutral",
  sending: "info",
  sent: "success",
  cancelled: "neutral",
  failed: "danger",
  automation: "info",
};

/** The placeholder chips. Kept to the two the backend knows — the list is a
 *  promise the send loop has to keep for every recipient. */
const PLACEHOLDERS = ["{{first_name}}", "{{email}}"] as const;

function errorText(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: string } } })?.response?.data
    ?.detail;
  return detail ?? fallback;
}

function BodyEditor({
  label,
  hint,
  value,
  onChange,
  disabled,
}: {
  label: string;
  hint: string;
  value: string;
  onChange: (html: string) => void;
  disabled: boolean;
}) {
  const ref = useRef<RichTextAreaHandle>(null);
  return (
    <Field label={label} hint={hint}>
      {disabled ? (
        // A sent campaign is a record. Showing it read-only rather than in an
        // editor that silently refuses to save is the honest shape.
        <div
          className="rounded-lg border border-border bg-card-raised px-3 py-2 text-sm text-gray-500 rich-text max-h-48 overflow-y-auto"
          dangerouslySetInnerHTML={{ __html: value || "<p><em>empty</em></p>" }}
        />
      ) : (
        <>
          {/* `allowImages` is set HERE and nowhere else: the same editor serves
              the guest templates and the team signature, where a remote image
              is a liability rather than a feature. A newsletter is the one
              place that needs photographs. */}
          <RichTextArea
            ref={ref}
            value={value}
            onChange={onChange}
            minHeightClass="min-h-40"
            allowImages
          />
          <div className="mt-1 flex flex-wrap gap-1">
            {PLACEHOLDERS.map((p) => (
              <button
                key={p}
                type="button"
                onClick={() => ref.current?.insertText(p)}
                className="rounded bg-card-raised px-1.5 py-0.5 text-xs text-gray-500 hover:text-gray-900"
              >
                {p}
              </button>
            ))}
          </div>
        </>
      )}
    </Field>
  );
}

function SendsList({ campaignId }: { campaignId: number }) {
  const { data = [] } = useQuery<NewsletterCampaignSend[]>({
    // Loaded once, deliberately NOT polled: it is the only place that says who
    // got what, and it does not change fast enough to watch.
    queryKey: ["campaign-sends", campaignId],
    queryFn: () =>
      api.get(`/marketing/campaigns/${campaignId}/sends`).then((r) => r.data),
  });
  if (data.length === 0) return null;
  const stuck = data.filter((r) => r.status === "sending");
  return (
    <div className="space-y-1">
      <p className="text-xs font-medium text-gray-700">Recipients ({data.length})</p>
      {stuck.length > 0 && (
        // Named rather than hidden. Such a row was committed as 'sending' before
        // the handoff and is never retried — a person has to decide whether that
        // mail went out, and `retry-failed` deliberately does not touch it.
        <p className="text-xs text-amber-700">
          {stuck.length} {stuck.length === 1 ? "mail was" : "mails were"} still in
          flight when the run stopped. Whether they arrived is not known here, so
          they are left alone rather than sent again.
        </p>
      )}
      <ScrollArea className="max-h-48">
        <ul className="space-y-1 text-xs">
          {data.map((row) => (
            <li key={row.id} className="flex items-start justify-between gap-2">
              <span className="truncate text-gray-500">{row.email}</span>
              <span
                className={cx(
                  "shrink-0",
                  row.status === "sent" && "text-gray-400",
                  row.status === "failed" && "text-red-700",
                  row.status === "sending" && "text-amber-700",
                  row.status === "pending" && "text-gray-400",
                )}
                title={row.error ?? undefined}
              >
                {row.status}
              </span>
            </li>
          ))}
        </ul>
      </ScrollArea>
    </div>
  );
}

/** Who the draft would reach if it went out now (MK-3 6.5).
 *
 *  Show only, no de-selecting (the operator, 2026-08-17). It answers the same
 *  `_recipients` the estimate and the send use, so it is a live forecast rather
 *  than a record — which is exactly why it is DRAFT-ONLY here. Once a run has
 *  started, `SendsList` is the truth: that one says what was actually attempted,
 *  with the address as it stood at the time. */
function RecipientsPreview({ campaignId }: { campaignId: number }) {
  const [open, setOpen] = useState(false);
  const { data = [] } = useQuery<NewsletterCampaignRecipient[]>({
    queryKey: ["campaign-recipients", campaignId],
    queryFn: () =>
      api.get(`/marketing/campaigns/${campaignId}/recipients`).then((r) => r.data),
    enabled: open,
  });
  return (
    <div className="space-y-1">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="text-xs text-gray-500 underline-offset-2 hover:text-gray-900 hover:underline"
      >
        {open ? "Hide the recipient list" : "Show who would receive this"}
      </button>
      {open && (
        <ScrollArea className="max-h-48">
          <ul className="space-y-1 text-xs">
            {data.map((r) => (
              <li key={r.id} className="flex items-start justify-between gap-2">
                <span className="truncate text-gray-500">
                  {r.first_name || r.last_name
                    ? `${[r.first_name, r.last_name].filter(Boolean).join(" ")} · ${r.email}`
                    : r.email}
                </span>
                <span className="shrink-0 text-gray-400">{r.language}</span>
              </li>
            ))}
          </ul>
        </ScrollArea>
      )}
    </div>
  );
}

function CampaignEditor({
  campaignId,
  onClose,
  onOpen,
}: {
  campaignId: number;
  onClose: () => void;
  /** Switch the dialog to another campaign — the clone opens for editing. */
  onOpen: (id: number) => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const tenants = useTenants();


  const [subjectEn, setSubjectEn] = useState("");
  const [subjectDe, setSubjectDe] = useState("");
  const [bodyEn, setBodyEn] = useState("");
  const [bodyDe, setBodyDe] = useState("");
  const [accountKey, setAccountKey] = useState("");
  const [testTo, setTestTo] = useState("");
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);

  const { data: campaign } = useQuery<NewsletterCampaignDetail>({
    queryKey: ["campaign", campaignId, accountKey],
    queryFn: () =>
      api
        .get(
          `/marketing/campaigns/${campaignId}${accountKey ? `?account=${encodeURIComponent(accountKey)}` : ""}`,
        )
        .then((r) => r.data),
  });

  // ⚠️ Scoped to THIS CAMPAIGN, not to the active company. Without the
  // parameter the list answers for whichever company is currently selected,
  // while the send path checks the campaign's own — so switching company with a
  // campaign open offered a mailbox that `POST /send` then refused with a 422.
  // Measured on production, 2026-08-17.
  const { data: accounts = [] } = useQuery<NewsletterSendingAccount[]>({
    queryKey: ["campaign-sending-accounts", campaignId],
    queryFn: () =>
      api
        .get(`/marketing/campaigns/sending-accounts?campaign=${campaignId}`)
        .then((r) => r.data),
  });

  // MK-4. Every channel the caller may see; filtered to the campaign's company
  // below, because `GET /channels` answers for all companies the user holds and
  // a campaign belongs to exactly one.
  const { data: allChannels = [] } = useQuery<NewsletterChannel[]>({
    queryKey: ["marketing-channels"],
    queryFn: () => api.get("/marketing/channels").then((r) => r.data),
  });
  const channels = allChannels.filter(
    (c) => campaign && c.tenant_id === campaign.tenant_id,
  );

  const { data: progress } = useQuery<NewsletterCampaignProgress>({
    queryKey: ["campaign-progress", campaignId],
    queryFn: () =>
      api.get(`/marketing/campaigns/${campaignId}/progress`).then((r) => r.data),
    // The one adaptive interval besides CollaborationPage's: poll while the run
    // is going, stop when it is over. `/progress` is slim on purpose — asking
    // `GET /campaigns/{id}` here would re-render the mail template 96 times a
    // run for nothing.
    refetchInterval: (query) =>
      query.state.data?.status === "sending" ? 10_000 : false,
  });

  // Seed the form once, and never over a half-typed edit. Same guard as
  // `InvitationEmailSection.tsx:44`: a background refetch must not replace text
  // somebody is in the middle of writing.
  useEffect(() => {
    if (!campaign || dirty) return;
    setSubjectEn(campaign.subject_en);
    setSubjectDe(campaign.subject_de);
    setBodyEn(campaign.body_en);
    setBodyDe(campaign.body_de);
    if (!accountKey && campaign.preview_account_key) {
      setAccountKey(campaign.preview_account_key);
    }
  }, [campaign, dirty, accountKey]);

  const status = progress?.status ?? campaign?.status ?? "draft";
  const isDraft = status === "draft";
  // tenant B-WEB-1: the welcome mail. Edited like a draft, never sent as a whole:
  // each new sign-up on the company site gets it once, from the send job.
  const isAutomation = status === "automation";
  const editable = isDraft || isAutomation;
  const isSending = status === "sending";
  const finished = status === "sent" || status === "cancelled" || status === "failed";

  // Click tracking (MK-6). Only once the run is over: while it is sending, the
  // numbers change under the reader for a reason that has nothing to do with
  // readers, and a figure that moves while nobody clicks teaches the wrong
  // thing about what it measures.
  const { data: clicks } = useQuery<NewsletterCampaignClicks>({
    queryKey: ["campaign-clicks", campaignId],
    queryFn: () =>
      api.get(`/marketing/campaigns/${campaignId}/clicks`).then((r) => r.data),
    enabled: Boolean(campaignId) && finished,
  });

  function invalidate() {
    queryClient.invalidateQueries({ queryKey: ["campaign", campaignId] });
    queryClient.invalidateQueries({ queryKey: ["campaign-progress", campaignId] });
    queryClient.invalidateQueries({ queryKey: ["campaign-sends", campaignId] });
    queryClient.invalidateQueries({ queryKey: ["campaign-recipients", campaignId] });
    // The sender list is scoped to the campaign's COMPANY, so a company switch
    // changes its answer. Refetched here rather than only in the switch handler
    // so the two cannot drift apart.
    queryClient.invalidateQueries({
      queryKey: ["campaign-sending-accounts", campaignId],
    });
    queryClient.invalidateQueries({ queryKey: ["campaigns"] });
    // MK-4. The list picker shows each channel's subscriber count beside its
    // name, and that number is the only thing telling somebody whether they are
    // about to write to 94 people or to 6. Refetched here rather than in the
    // switch handler alone, the same argument the sender list above records.
    queryClient.invalidateQueries({ queryKey: ["marketing-channels"] });
  }

  async function run<T>(fn: () => Promise<T>, fallback: string): Promise<T | null> {
    setBusy(true);
    try {
      const result = await fn();
      invalidate();
      return result;
    } catch (error) {
      // The server's own wording wherever it has one: these endpoints refuse for
      // reasons a generic message hides ("this campaign is already 'sent'",
      // "unknown placeholders: firstname").
      toast(errorText(error, fallback), "error");
      return null;
    } finally {
      setBusy(false);
    }
  }

  const save = useMutation({
    mutationFn: () =>
      api.patch(`/marketing/campaigns/${campaignId}`, {
        subject_en: subjectEn,
        subject_de: subjectDe,
        body_en: bodyEn,
        body_de: bodyDe,
        // MK-3 6.1. The chosen mailbox is saved WITH the text rather than held
        // in local state until `POST /send`. Closing the dialog and reopening it
        // used to lose the selection.
        ...(accountKey ? { sent_from_account_key: accountKey } : {}),
      }),
  });

  async function onSave() {
    const ok = await run(() => save.mutateAsync(), "The campaign could not be saved.");
    if (ok) {
      setDirty(false);
      toast("Saved.", "success");
    }
  }

  /** Move a draft to another company (MK-3 6.3).
   *
   *  Saved immediately rather than folded into the Save button, because it is
   *  not text being typed: the server re-resolves the channel, clears the
   *  mailbox and re-checks that the destination has a list at all. Holding that
   *  in local state would show a recipient count and a sender list belonging to
   *  a company the draft is not in yet. */
  /** Move a draft to another channel (MK-4).
   *
   *  Saved immediately, for the same reason the company switch is: it is a
   *  choice rather than typing, and it changes the recipient set wholesale.
   *  Holding it locally would show an estimate belonging to the channel the
   *  draft is not on yet — and that estimate is the only figure telling
   *  somebody whether they are about to write to 94 people or to 6. */
  async function onSwitchChannel(channelId: number) {
    const ok = await run(
      () => api.patch(`/marketing/campaigns/${campaignId}`, { channel_id: channelId }),
      "The campaign could not be moved to that list.",
    );
    if (ok) toast("List changed.", "success");
  }

  async function onSwitchCompany(tenantId: number) {
    const ok = await run(
      () => api.patch(`/marketing/campaigns/${campaignId}`, { tenant_id: tenantId }),
      "The campaign could not be moved to that company.",
    );
    if (ok) {
      // The old company's mailbox is cleared server-side; the local copy has to
      // go with it, or the picker would show a sender the send would refuse.
      setAccountKey("");
      toast("Moved. The mailbox has to be chosen again.", "success");
    }
  }

  /** Throw a draft away (MK-3 feedback, 2026-08-18).
   *
   *  ⚠️ The endpoint existed since MK-2 Teil B and was verified in MK-3 — but
   *  **nothing called it**, so a person could not delete anything. A checked
   *  endpoint with no control reaching it is not a feature; that is the same
   *  lesson CLAUDE.md's acceptance rule states for host mechanisms.
   *
   *  Draft-only, like the endpoint: a campaign that went out is the only record
   *  of who received it, since the newsletter writes no `Mail` rows. The button
   *  is therefore absent rather than disabled once it has been sent — there is
   *  nothing to explain, it is simply not a thing you may do.
   */
  async function onDelete() {
    if (
      !window.confirm(
        "Delete this draft? What you have written will be lost.",
      )
    ) {
      return;
    }
    const ok = await run(
      () => api.delete(`/marketing/campaigns/${campaignId}`),
      "The draft could not be deleted.",
    );
    if (ok) {
      toast("Draft deleted.", "success");
      onClose();
    }
  }

  /** Copy this campaign into a fresh draft and open it (MK-3 6.2).
   *
   *  Works on a SENT campaign, which is the point — "last month's newsletter as
   *  a starting point". The clone carries no run and no ledger. */
  async function onClone() {
    const result = await run(
      () =>
        api
          .post<NewsletterCampaign>(`/marketing/campaigns/${campaignId}/clone`)
          .then((r) => r.data),
      "The campaign could not be copied.",
    );
    if (result) {
      toast("Copied into a new draft.", "success");
      onOpen(result.id);
    }
  }

  async function onTest() {
    if (!accountKey || !testTo) return;
    const result = await run(
      () =>
        api
          .post<NewsletterTestSendResult>(`/marketing/campaigns/${campaignId}/test`, {
            account_key: accountKey,
            to_email: testTo,
          })
          .then((r) => r.data),
      "The test mail could not be sent.",
    );
    if (result) {
      toast(
        `Test sent to ${result.sent_to} from ${result.from_display_name} <${result.from_address}>.`,
        "success",
      );
    }
  }

  async function onSend() {
    if (!accountKey) return;
    const ok = await run(
      () =>
        api.post(`/marketing/campaigns/${campaignId}/send`, { account_key: accountKey }),
      "The send could not be started.",
    );
    if (ok) toast("Sending started. This takes about twenty minutes.", "success");
  }

  async function onCancel() {
    const ok = await run(
      () => api.post(`/marketing/campaigns/${campaignId}/cancel`),
      "The run could not be stopped.",
    );
    if (ok) toast("Stopped. Nothing further will go out.", "success");
  }

  async function onRetry() {
    const ok = await run(
      () => api.post(`/marketing/campaigns/${campaignId}/retry-failed`),
      "The failed recipients could not be re-queued.",
    );
    if (ok) toast("The failed recipients are queued again.", "success");
  }

  const unsaved = dirty && editable;

  /** Closing must never silently discard a written newsletter.
   *
   *  Two things happened to the operator on 2026-08-17, and they had one root and one
   *  extra: the dialog closed while he was SELECTING text (a Modal bug, fixed
   *  in the primitive), and a click on the dark area threw the draft away
   *  without asking. The second is this guard.
   *
   *  `dismissOnBackdrop={false}` below is the other half: a body of rich text is
   *  not something you should be able to lose by clicking slightly off target.
   *  Closing is deliberate here — the ✕, the Close button, and both ask first. */
  function requestClose() {
    if (
      unsaved &&
      !window.confirm("Close without saving? What you have written will be lost.")
    ) {
      return;
    }
    onClose();
  }

  return (
    <Modal
      onClose={requestClose}
      title="Newsletter"
      wide
      dismissOnBackdrop={false}
    >
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={STATUS_TONE[status]}>{STATUS_LABEL[status]}</Badge>
          {/* The company, NAMED. A campaign belongs to one, and its subscribers,
              its mailbox and its consent all follow from that — it is not a
              detail. Without this line a campaign created under the wrong
              company looks exactly like a correct one, right up to a 422 at the
              moment of sending (the operator, production, 2026-08-17). */}
          {campaign && (
            <span className="text-xs text-gray-500">
              {campaign.tenant_display_name}
            </span>
          )}
          {isDraft && campaign && (
            <span className="text-xs text-gray-400">
              {campaign.recipient_estimate}{" "}
              {campaign.recipient_estimate === 1 ? "recipient" : "recipients"}
            </span>
          )}
          {campaign?.sent_from_account_key && (
            <span className="text-xs text-gray-400">
              via {campaign.sent_from_account_key}
            </span>
          )}
        </div>

        {/* The dead end, said out loud instead of discovered at the send button.
            A campaign only ever reaches its OWN company's subscribers, so one
            created under a company that has none can never go anywhere.

            Since MK-3 a company with no list cannot receive a campaign in the
            first place, so this can now only be reached by everyone
            unsubscribing after it was written — rare, and still worth naming. */}
        {isDraft && campaign && campaign.recipient_estimate === 0 && (
          <p className="text-xs text-amber-700">
            {campaign.tenant_display_name} has no subscriber who could receive
            this. A newsletter only reaches its own company's list.
          </p>
        )}
        {isAutomation && (
          <p className="text-xs text-gray-500">
            The welcome mail. Every new sign-up on the company website gets it
            once, in the language they chose, a few minutes after signing up.
            Changes apply to the next sign-up; the list below shows who received it.
          </p>
        )}

        {/* MK-4. WHICH list this goes to. Only for a draft: after the first send
            the ledger records who actually received it, and re-pointing the
            campaign would make that record describe a different set of people
            than the campaign claims to address.

            The hint names the consequence rather than the mechanism, because
            the mechanism is invisible and the consequence is the whole point:
            changing the list changes who gets this. */}
        {isDraft && campaign && channels.length > 1 && (
          <Field
            label="List"
            hint="Each list has its own subscribers. Changing it changes who receives this."
          >
            <Select
              value={String(campaign.channel_id)}
              disabled={busy}
              onChange={(e) => onSwitchChannel(Number(e.target.value))}
            >
              {channels.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({c.subscriber_count})
                </option>
              ))}
            </Select>
          </Field>
        )}

        {/* MK-3 6.3. Only for a draft, and only where there is somewhere to move
            it to. The server carries the channel KEY across to the destination
            company and clears the mailbox — neither is something this screen
            should be trusted to remember. */}
        {isDraft && campaign && tenants.length > 1 && (
          <Field
            label="Company"
            hint="Moving a draft re-points it at that company's list and clears the chosen mailbox."
          >
            <Select
              value={String(campaign.tenant_id)}
              disabled={busy}
              onChange={(e) => onSwitchCompany(Number(e.target.value))}
            >
              {tenants.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.display_name}
                </option>
              ))}
            </Select>
          </Field>
        )}

        {isDraft && campaign && campaign.recipient_estimate > 0 && (
          <RecipientsPreview campaignId={campaignId} />
        )}

        {progress && progress.total > 0 && (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <Stat size="xs" label="Recipients" value={String(progress.total)} />
            <Stat size="xs" label="Sent" value={String(progress.sent)} />
            <Stat size="xs" label="Failed" value={String(progress.failed)} />
            <Stat size="xs" label="Waiting" value={String(progress.pending)} />
          </div>
        )}

        {/* Click tracking (MK-6). ⚠️ BOTH numbers, side by side, and the
            sentence between them is part of the feature rather than decoration:
            a single "clicks" figure gets read as "people who were interested",
            and this one cannot mean that. `newsletter_public.py` documents why
            (gateways fetch every URL in a mail), and the gap between the two
            figures is itself the signal that it is happening here. */}
        {finished && clicks && clicks.fetches > 0 && (
          <div className="space-y-2 rounded border border-border bg-card-raised p-3">
            <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              <Stat size="xs" label="Link fetches" value={String(clicks.fetches)} />
              <Stat
                size="xs"
                label="Likely human"
                value={String(clicks.human_fetches)}
              />
              <Stat
                size="xs"
                label="Readers who clicked"
                value={`${clicks.human_people} of ${clicks.recipients}`}
              />
              <Stat size="xs" label="Links" value={String(clicks.links.length)} />
            </div>
            <p className="text-xs text-gray-400">
              A fetch is not a click. Mail gateways and preview services request
              every link in a message without anybody pressing it, so read
              "likely human". A wide gap between the two figures means this list
              is being scanned rather than that nobody was interested.
            </p>
            <ul className="space-y-1">
              {clicks.links.map((link) => (
                <li
                  key={link.url}
                  className="flex items-baseline justify-between gap-3 text-xs"
                >
                  <span className="truncate text-gray-500" title={link.url}>
                    {link.url}
                  </span>
                  <span className="shrink-0 text-gray-700">
                    {link.human_people} of {link.people}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* TWO subject fields since MK-5. The hints carry the rule rather than
            leaving it to be discovered: which one a reader gets is not obvious
            from two boxes, and the answer ("their language, or both joined")
            is the same answer the bodies already give. */}
        <Field
          label="Subject, English"
          hint="What English readers see. Readers who never chose a language get this and the German one, joined."
        >
          <Input
            value={subjectEn}
            disabled={!editable}
            onChange={(e) => {
              setSubjectEn(e.target.value);
              setDirty(true);
            }}
          />
        </Field>
        <Field
          label="Subject, German"
          hint="What German readers see. Leave it empty and they get the English one instead."
        >
          <Input
            value={subjectDe}
            disabled={!editable}
            onChange={(e) => {
              setSubjectDe(e.target.value);
              setDirty(true);
            }}
          />
        </Field>
        {/* Shown rather than left to the preview, because the preview is the
            MAIL and a subject line is not in it — the one thing about a
            newsletter that cannot be checked by looking at the rendered body.
            Built from the same two halves the server joins, so what stands here
            is what a `both` reader gets in their inbox. */}
        {subjectEn.trim() && subjectDe.trim() && (
          <p className="text-xs text-gray-400">
            Readers who never chose a language will see:{" "}
            <span className="text-gray-700">
              {subjectEn.trim()} / {subjectDe.trim()}
            </span>
          </p>
        )}

        <BodyEditor
          label="English"
          hint="Shown first in the mail."
          value={bodyEn}
          disabled={!editable}
          onChange={(html) => {
            setBodyEn(html);
            setDirty(true);
          }}
        />
        <BodyEditor
          label="German"
          hint="Shown below the English part, with a divider between them."
          value={bodyDe}
          disabled={!editable}
          onChange={(html) => {
            setBodyDe(html);
            setDirty(true);
          }}
        />

        {/* Warned, not forbidden: on a curated list the placeholder is the right
            thing to use, so a ban would remove a possibility permanently to
            prevent a mistake the preview already shows. The number is counted at
            runtime — it is not a constant anywhere. */}
        {(subjectEn + subjectDe + bodyEn + bodyDe).includes("{{first_name}}") && (
          <p className="text-xs text-amber-700">
            This uses <code>{"{{first_name}}"}</code>. Subscribers without a first
            name will read the greeting with a gap where the name would be — check
            the list before sending.
          </p>
        )}

        <Field label="Send from" hint="The mailbox the newsletter goes out through.">
          <Select
            value={accountKey}
            disabled={!editable}
            onChange={(e) => {
              setAccountKey(e.target.value);
              // MK-3 6.1: the choice is part of the draft now, so it travels
              // with Save like the subject and the bodies do.
              setDirty(true);
            }}
          >
            <option value="">Choose a mailbox…</option>
            {accounts.map((a) => (
              <option key={a.key} value={a.key}>
                {a.display_name} &lt;{a.address}&gt;
              </option>
            ))}
          </Select>
        </Field>
        {/* ⚠️ The measured trap (the operator, 2026-08-18): the picker seeds from the
            first entry, which used to be `someone@example.com` — so a newsletter's
            default sender was the address the invoices go out on, and PATCH
            froze that choice onto the draft without anyone choosing. The order
            is fixed server-side; this line catches the case where somebody picks
            a day-to-day mailbox anyway.

            Only shown when a dedicated one EXISTS. A company without one has no
            better option, and a warning it cannot act on is noise. */}
        {editable
          && accountKey
          && accounts.some((a) => a.hidden_in_mail_module)
          && !accounts.find((a) => a.key === accountKey)?.hidden_in_mail_module && (
          <p className="text-xs text-amber-700">
            This would go out from a mailbox used for everyday mail. Sending a
            newsletter from it puts that address's reputation behind the whole
            list, which matters most for the one the invoices go out on. There
            is a dedicated newsletter mailbox in the list above.
          </p>
        )}
        {accounts.length === 0 && campaign && (
          <p className="text-xs text-amber-700">
            {campaign.tenant_display_name} has no mailbox that can send. Add one
            under Settings, Integrations — a newsletter goes out through its own
            company's mailbox, not the one you are currently working in.
          </p>
        )}

        {campaign && (
          <Card>
            <CardHeader
              title="Preview"
              subtitle="Rendered by the server, exactly as it would go out to somebody who reads both languages."
            />
            <CardBody>
              {/* An iframe with sandbox="" rather than dangerouslySetInnerHTML:
                  the mail brings its own <style> block, and those rules would
                  otherwise apply to the whole application. */}
              <iframe
                title="Newsletter preview"
                sandbox=""
                srcDoc={campaign.preview_html}
                className="h-96 w-full rounded-lg border border-border bg-white"
              />
            </CardBody>
          </Card>
        )}

        {editable && (
          <Field
            label="Send a test to"
            hint="Goes to this one address only. It writes nothing to the list and leaves the campaign a draft."
          >
            <div className="flex flex-wrap gap-2">
              <Input
                className="flex-1 min-w-48"
                type="email"
                placeholder="you@example.com"
                value={testTo}
                onChange={(e) => setTestTo(e.target.value)}
              />
              <Button
                variant="secondary"
                onClick={onTest}
                disabled={busy || !accountKey || !testTo}
              >
                Send test
              </Button>
            </div>
          </Field>
        )}

        {!isDraft && <SendsList campaignId={campaignId} />}

        <div className="flex flex-wrap justify-end gap-2 border-t border-border pt-3">
          <Button variant="ghost" onClick={requestClose} disabled={busy}>
            Close
          </Button>
          {/* Left of the constructive buttons and only while it is a draft.
              Absent rather than disabled afterwards: deleting a sent campaign is
              not a thing you may do, and a greyed-out button invites the
              question of how to enable it. */}
          {isDraft && (
            <Button variant="danger" onClick={onDelete} disabled={busy}>
              Delete draft
            </Button>
          )}
          {/* MK-3 6.2. Available in every state, and a SENT campaign is the main
              case — reusing the last newsletter is what this is for.

              Disabled while there are unsaved changes, because the clone is made
              from what is STORED: copying silently without the text on screen is
              the kind of surprise that is only noticed later. */}
          <Button
            variant="ghost"
            onClick={onClone}
            disabled={busy || unsaved}
            title={
              unsaved
                ? "Save first: a copy is made from what is stored."
                : "Copy this into a new draft."
            }
          >
            Duplicate
          </Button>
          {editable && (
            <Button variant="secondary" onClick={onSave} disabled={busy || !unsaved}>
              Save
            </Button>
          )}
          {isSending && (
            <Button variant="danger" onClick={onCancel} disabled={busy}>
              Stop sending
            </Button>
          )}
          {/* Only once the run is over AND something actually failed. A campaign
              that ended 'failed' with no failed rows — everything stuck on
              'sending' — deliberately gets NO button: it would do nothing, and a
              button that does nothing is worse than none. The recipient list
              above says what happened instead. */}
          {finished && (progress?.failed ?? 0) > 0 && (
            <Button variant="secondary" onClick={onRetry} disabled={busy}>
              Retry {progress?.failed} failed
            </Button>
          )}
          {isDraft && (
            <Button onClick={onSend} disabled={busy || !accountKey || unsaved}>
              Send to {campaign?.recipient_estimate ?? 0}
            </Button>
          )}
        </div>
        {editable && unsaved && (
          <p className="text-right text-xs text-amber-700">
            Save your changes first — the send uses what is stored, not what is on
            screen.
          </p>
        )}
      </div>
    </Modal>
  );
}

/** "Sent 17 Oct · 12 people clicked · 20 clicks" in the list (the operator,
 *  2026-10-19). The figures are the SAME query the open campaign shows
 *  (`/clicks`, shared cache key), with automated fetches (mail scanners,
 *  link previews) left out — the human figures, not the raw ones.
 *
 *  ⚠️ No "opens": the newsletter loads no external resource, by design
 *  (`newsletter_public.py`), so there is no open to count. Campaigns from
 *  before MK-6 have no tracked links and show the date alone. */
function SentLine({ campaign }: { campaign: NewsletterCampaign }) {
  const { data: clicks } = useQuery<NewsletterCampaignClicks>({
    queryKey: ["campaign-clicks", campaign.id],
    queryFn: () => api.get(`/marketing/campaigns/${campaign.id}/clicks`).then((r) => r.data),
  });
  const when = campaign.finished_at ?? campaign.started_at;
  const parts: string[] = [];
  if (when) parts.push(`Sent ${formatDateTime(when, { day: "2-digit", month: "short" })}`);
  if (clicks && clicks.links.length > 0) {
    parts.push(`${clicks.human_people} of ${clicks.recipients} clicked a link`);
    parts.push(`${clicks.human_fetches} ${clicks.human_fetches === 1 ? "click" : "clicks"}`);
  }
  if (parts.length === 0) return null;
  return <span className="block text-xs text-gray-500">{parts.join(" · ")}</span>;
}

export default function CampaignSection() {
  const toast = useToast();
  const queryClient = useQueryClient();
  const [openId, setOpenId] = useState<number | null>(null);

  const { data: campaigns = [], isLoading } = useQuery<NewsletterCampaign[]>({
    queryKey: ["campaigns"],
    queryFn: () => api.get("/marketing/campaigns").then((r) => r.data),
  });

  async function create() {
    try {
      const res = await api.post<NewsletterCampaign>("/marketing/campaigns", {
        subject_en: "Untitled newsletter",
        subject_de: "",
        body_en: "",
        body_de: "",
      });
      await queryClient.invalidateQueries({ queryKey: ["campaigns"] });
      setOpenId(res.data.id);
    } catch (error) {
      toast(errorText(error, "The campaign could not be created."), "error");
    }
  }

  return (
    <Card>
      <CardHeader
        title="Newsletters"
        subtitle="Write, preview, test, send."
        actions={
          <Button variant="secondary" onClick={create}>
            New newsletter
          </Button>
        }
      />
      <CardBody>
        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : campaigns.length === 0 ? (
          <EmptyState
            title="No newsletter yet."
            action={<Button onClick={create}>New newsletter</Button>}
          />
        ) : (
          <ul className="space-y-2">
            {campaigns.map((c) => (
              <li key={c.id}>
                <button
                  type="button"
                  onClick={() => setOpenId(c.id)}
                  className="flex w-full items-center justify-between gap-3 rounded-lg border border-border bg-card-raised px-3 py-2 text-left hover:border-border-strong"
                >
                  <span className="min-w-0">
                    {/* The English half, falling back to the German one rather
                        than rendering an empty row. A campaign written in
                        German only is legal (the mail falls back the same way),
                        and a nameless entry in this list would be unreachable
                        by any means except its position. */}
                    <span className="block truncate text-sm text-gray-900">
                      {c.subject_en || c.subject_de || "Untitled newsletter"}
                    </span>
                    <span className="block text-xs text-gray-400">
                      {c.tenant_display_name}
                      {/* MK-4. Which LIST, named. Without it a magazine draft
                          and a personal one differ only by a recipient count,
                          which is a number nobody can check at a glance. */}
                      {` · ${c.channel_name}`}
                      {c.status === "draft"
                        ? ` · ${c.recipient_estimate} recipients`
                        : c.sent_from_account_key
                          ? ` · ${c.sent_from_account_key}`
                          : ""}
                    </span>
                    {c.status === "sent" && <SentLine campaign={c} />}
                  </span>
                  <Badge tone={STATUS_TONE[c.status]}>{STATUS_LABEL[c.status]}</Badge>
                </button>
              </li>
            ))}
          </ul>
        )}
      </CardBody>
      {openId !== null && (
        // ⚠️ `key` is load-bearing, not decoration. "Duplicate" swaps the id in
        // place, and without a remount the editor would keep the SOURCE
        // campaign's form state — including `dirty`, which blocks the seeding
        // effect, so the clone would open showing the text of the campaign it
        // came from.
        <CampaignEditor
          key={openId}
          campaignId={openId}
          onClose={() => setOpenId(null)}
          onOpen={setOpenId}
        />
      )}
    </Card>
  );
}
