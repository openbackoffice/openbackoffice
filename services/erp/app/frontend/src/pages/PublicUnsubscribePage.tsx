import Icon from "@/components/Icon";
import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import axios from "axios";
import type { UnsubscribeInfo } from "@/lib/types";

// The newsletter unsubscribe page (MK-2 Teil B) — PUBLIC and UNAUTHENTICATED.
// Reached from the footer of a newsletter, or from the mail client's own
// unsubscribe affordance via the `List-Unsubscribe` header.
//
// Blueprint is PublicReceiptPage, and three things are taken from it on purpose:
// its own axios instance with no interceptor, a state machine instead of
// scattered booleans, and its own shell rather than the app Layout.
//
// ⚠️ What is deliberately NOT taken from it is the ref guard. That page's GET
// STAMPS A RETRIEVAL, so it must fire exactly once per token — here the GET
// changes nothing at all, which is the whole point of splitting show from act.
// React may re-run this effect as often as it likes. Copying the guard along
// would have imported a workaround for a problem this page does not have.

// No interceptor: `api` hard-navigates to /login on a 401, and this page has no
// session by design.
const pub = axios.create({ baseURL: "/api/v1" });

/** Seven states, where PublicReceiptPage has four.
 *
 *  `already` and `done` are two states and not one: the wording differs ("you
 *  are unsubscribed" against "you were already unsubscribed") and the button is
 *  absent from both. `missing` and `error` are the distinction the blueprint
 *  draws — an unknown link is not a failure, it is an answer. */
type State =
  | "loading"
  | "ready"
  | "already"
  | "done"
  | "test"
  | "missing"
  | "error";

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-bg flex items-start sm:items-center justify-center p-4 sm:p-6">
      <div className="bg-card rounded-2xl border border-border w-full max-w-md p-6 space-y-4 text-center">
        {children}
      </div>
    </div>
  );
}

function Title({ children }: { children: React.ReactNode }) {
  return <h1 className="text-lg font-semibold text-gray-900">{children}</h1>;
}

function Body({ children }: { children: React.ReactNode }) {
  return <p className="text-sm text-gray-500">{children}</p>;
}

export default function PublicUnsubscribePage() {
  const { token = "" } = useParams();
  const [state, setState] = useState<State>("loading");
  const [masked, setMasked] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    pub
      .get<UnsubscribeInfo>(`/marketing/unsubscribe/${encodeURIComponent(token)}`)
      .then((res) => {
        if (cancelled) return;
        setMasked(res.data.email_masked);
        if (res.data.kind === "test") setState("test");
        else setState(res.data.unsubscribed ? "already" : "ready");
      })
      .catch((err) => {
        if (cancelled) return;
        // 404 is an ANSWER, not a fault: the link is unknown, and the server
        // says nothing more because there is nothing here to enumerate.
        setState(err?.response?.status === 404 ? "missing" : "error");
      });
    return () => {
      cancelled = true;
    };
  }, [token]);

  async function confirm() {
    setBusy(true);
    try {
      const res = await pub.post<UnsubscribeInfo>(
        `/marketing/unsubscribe/${encodeURIComponent(token)}`,
      );
      setMasked(res.data.email_masked);
      setState("done");
    } catch {
      setState("error");
    } finally {
      setBusy(false);
    }
  }

  if (state === "loading") {
    return (
      <Shell>
        <p className="text-sm text-gray-400 py-8">Loading…</p>
      </Shell>
    );
  }

  if (state === "missing") {
    return (
      <Shell>
        <Icon name="mail" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>This link is not valid</Title>
        <Body>
          It may have been mistyped or shortened on the way. You can reply to any
          of our newsletters and we will take you off the list by hand.
        </Body>
      </Shell>
    );
  }

  if (state === "error") {
    return (
      <Shell>
        <Icon name="mail" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>Something went wrong</Title>
        <Body>Please try again in a moment.</Body>
      </Shell>
    );
  }

  if (state === "test") {
    return (
      <Shell>
        <Icon name="info" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>This is a test link</Title>
        <Body>
          The mail you opened was a test send, so there is no subscriber behind
          this link and nothing to unsubscribe. In a real newsletter this page
          asks you to confirm.
        </Body>
      </Shell>
    );
  }

  if (state === "done" || state === "already") {
    return (
      <Shell>
        <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>
          {state === "done" ? "You are unsubscribed" : "You were already unsubscribed"}
        </Title>
        <Body>
          {masked ? `We will not send any more newsletters to ${masked}.` : ""}
        </Body>
        <Body>
          Changed your mind? Reply to any earlier newsletter and we will put you
          back on the list.
        </Body>
      </Shell>
    );
  }

  // state === "ready"
  return (
    <Shell>
      <Icon name="mail" className="mx-auto h-10 w-10 text-accent-700" />
      <Title>Unsubscribe from our newsletter</Title>
      <Body>
        {masked
          ? `${masked} will stop receiving the newsletter.`
          : "This address will stop receiving the newsletter."}
      </Body>
      {/* The button is what unsubscribes — the page you arrived on changed
          nothing. That split exists because link scanners in corporate mail
          systems open URLs without a human clicking, and a GET that wrote would
          unsubscribe people who never opened the mail. */}
      <button
        type="button"
        onClick={confirm}
        disabled={busy}
        className="w-full h-10 rounded-lg bg-accent-fill text-accent-fg text-sm font-medium disabled:opacity-60"
      >
        {busy ? "One moment…" : "Confirm unsubscribe"}
      </button>
      <p className="text-xs text-gray-400">
        Nothing has changed yet. You can simply close this page.
      </p>
    </Shell>
  );
}
