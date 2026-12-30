import Icon from "@/components/Icon";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import axios from "axios";
import { COPY, LANGUAGE_CHOICES, type Bilingual as BilingualText } from "@/lib/preferenceCopy";
import type {
  NewsletterPreferences,
  PreferenceChannel,
  SubscriberLanguage,
} from "@/lib/types";

// The newsletter preference page (MK-4) — PUBLIC and UNAUTHENTICATED.
// Reached from the footer of a newsletter, one line above the unsubscribe link.
//
// Blueprint is PublicUnsubscribePage, which is itself PublicReceiptPage's: its
// own axios instance with no interceptor, a state machine instead of scattered
// booleans, and its own shell rather than the app Layout.
//
// ⚠️ EVERY WORD COMES FROM `lib/preferenceCopy`, and that is the point rather
// than tidiness: this page is bilingual, and a pair of fields in a module can be
// tested while JSX cannot (no jsdom in this project). See the reasoning there
// and the gate in `preferenceCopy.test.ts`.
//
// ⚠️ What is NOT taken from the blueprint is the ref guard. That page's GET
// stamps a retrieval; this one changes nothing, which is the entire reason GET
// and POST are split — link scanners in corporate mail systems fetch every URL
// in a mail without a human clicking, and a GET that wrote would set the
// preferences of people who never opened it. React may re-run this effect as
// often as it likes.

// No interceptor: `api` hard-navigates to /login on a 401, and this page has no
// session by design. `/preferences/` is also listed in publicRoutes.ts, without
// which a browser holding a DEAD ERP session gets bounced to the login page on
// the way here — which is precisely the browser doing the visual check.
const pub = axios.create({ baseURL: "/api/v1" });

type State = "loading" | "ready" | "unsubscribed" | "test" | "missing" | "error";

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-bg flex items-start sm:items-center justify-center p-4 sm:p-6">
      <div className="bg-card rounded-2xl border border-border w-full max-w-md p-6 space-y-4">
        {children}
      </div>
    </div>
  );
}

function Title({ children }: { children: React.ReactNode }) {
  return <h1 className="text-lg font-semibold text-gray-900">{children}</h1>;
}

/** Both languages, stacked. One component so the pairing cannot come apart on
 *  the page even though the strings arrive already paired. */
function Bilingual({ text }: { text: BilingualText }) {
  return (
    <div className="space-y-1">
      <p className="text-sm text-gray-500">{text.en}</p>
      <p className="text-sm text-gray-400">{text.de}</p>
    </div>
  );
}

function Legend({ text }: { text: BilingualText }) {
  return (
    <legend className="text-sm font-medium text-gray-900">
      {text.en} <span className="text-gray-400">/ {text.de}</span>
    </legend>
  );
}

export default function PublicPreferencesPage() {
  const { token = "" } = useParams();
  const [state, setState] = useState<State>("loading");
  const [masked, setMasked] = useState<string | null>(null);
  // ⚠️ `null` means "has not chosen", and it is the state 91 of 98 subscribers
  // arrive in — they carry 'both', which is no longer on offer, so NO radio is
  // pre-selected and Save stays disabled. That is the point of the change
  // (the operator, 2026-08-19): being asked has to end in a decision. Seeding this
  // with 'en' or with the stored 'both' would answer the question for them.
  const [language, setLanguage] = useState<SubscriberLanguage | null>(null);
  const [channels, setChannels] = useState<PreferenceChannel[]>([]);
  const [chosen, setChosen] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);

  function absorb(data: NewsletterPreferences) {
    setMasked(data.email_masked);
    // Only a real answer pre-selects. 'both' is what "never asked" looks like
    // in the column, and it is no longer an option — so it leaves the group
    // empty rather than selecting something nobody said.
    setLanguage(
      data.language === "de" || data.language === "en" ? data.language : null,
    );
    setChannels(data.channels);
    setChosen(data.channels.filter((c) => c.subscribed).map((c) => c.id));
    if (data.kind === "test") setState("test");
    else setState(data.unsubscribed ? "unsubscribed" : "ready");
  }

  useEffect(() => {
    let cancelled = false;
    pub
      .get<NewsletterPreferences>(
        `/marketing/preferences/${encodeURIComponent(token)}`,
      )
      .then((res) => {
        if (cancelled) return;
        absorb(res.data);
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

  function toggle(id: number) {
    setSaved(false);
    setChosen((prev) =>
      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id],
    );
  }

  async function save() {
    if (language === null) return; // the button is disabled; belt and braces
    setBusy(true);
    try {
      const res = await pub.post<NewsletterPreferences>(
        `/marketing/preferences/${encodeURIComponent(token)}`,
        { language, channel_ids: chosen },
      );
      absorb(res.data);
      setSaved(true);
    } catch {
      setState("error");
    } finally {
      setBusy(false);
    }
  }

  if (state === "loading") {
    return (
      <Shell>
        <p className="text-sm text-gray-400 py-8 text-center">Loading…</p>
      </Shell>
    );
  }

  if (state === "missing" || state === "error") {
    const isMissing = state === "missing";
    return (
      <Shell>
        <Icon name="mail" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>{(isMissing ? COPY.invalidTitle : COPY.errorTitle).en}</Title>
        <Bilingual text={isMissing ? COPY.invalidBody : COPY.errorBody} />
      </Shell>
    );
  }

  if (state === "test") {
    return (
      <Shell>
        <Icon name="info" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>{COPY.testTitle.en}</Title>
        <Bilingual text={COPY.testBody} />
      </Shell>
    );
  }

  if (state === "unsubscribed") {
    return (
      <Shell>
        <Icon name="check" className="mx-auto h-10 w-10 text-accent-700" />
        <Title>{COPY.goneTitle.en}</Title>
        <Bilingual text={COPY.goneBody} />
        <Bilingual text={COPY.goneBack} />
      </Shell>
    );
  }

  // state === "ready"
  return (
    <Shell>
      <Icon name="mail" className="mx-auto h-10 w-10 text-accent-700" />
      <Title>{COPY.title.en}</Title>
      <p className="text-sm text-gray-400">{COPY.title.de}</p>
      {masked && (
        <Bilingual
          text={{
            en: `${COPY.forAddress.en} ${masked}.`,
            de: `${COPY.forAddress.de} ${masked}.`,
          }}
        />
      )}

      <fieldset className="space-y-2 pt-2">
        <Legend text={COPY.languageLegend} />
        {/* Shown only while nothing is chosen — which is the state everybody
            who has never answered arrives in. It explains why Save is inert
            instead of leaving somebody clicking a dead button. */}
        {language === null && <Bilingual text={COPY.choosePrompt} />}
        {LANGUAGE_CHOICES.map((choice) => (
          <label
            key={choice.value}
            className="flex items-start gap-3 rounded-lg border border-border p-3 cursor-pointer"
          >
            <input
              type="radio"
              name="language"
              className="mt-1"
              checked={language === choice.value}
              onChange={() => {
                setSaved(false);
                setLanguage(choice.value);
              }}
            />
            <span className="text-sm">
              <span className="text-gray-900">{choice.en}</span>
              <span className="text-gray-400"> / {choice.de}</span>
            </span>
          </label>
        ))}
      </fieldset>

      <fieldset className="space-y-2 pt-2">
        <Legend text={COPY.channelLegend} />
        {/* The channel NAMES and descriptions come from the database, in one
            language, and are deliberately not translated here: they are content
            somebody wrote, not interface. */}
        {channels.map((channel) => (
          <label
            key={channel.id}
            className="flex items-start gap-3 rounded-lg border border-border p-3 cursor-pointer"
          >
            <input
              type="checkbox"
              className="mt-1"
              checked={chosen.includes(channel.id)}
              onChange={() => toggle(channel.id)}
            />
            <span className="text-sm">
              <span className="text-gray-900">{channel.name}</span>
              {channel.description && (
                <span className="block text-gray-400">{channel.description}</span>
              )}
            </span>
          </label>
        ))}
        {chosen.length === 0 && <Bilingual text={COPY.nothingTicked} />}
      </fieldset>

      <button
        type="button"
        onClick={save}
        disabled={busy || language === null}
        className="w-full h-10 rounded-lg bg-accent-fill text-accent-fg text-sm font-medium disabled:opacity-60"
      >
        {busy ? "One moment…" : `${COPY.save.en} / ${COPY.save.de}`}
      </button>

      {saved && <Bilingual text={COPY.saved} />}

      {/* A visible way out. Somebody who came here to get away should not have
          to hunt for it — and it is the SAME token, so it costs one link. */}
      <p className="text-xs text-gray-400 pt-2 border-t border-border">
        <Link
          to={`/unsubscribe/${encodeURIComponent(token)}`}
          className="underline"
        >
          {COPY.unsubscribeLink.en}
        </Link>{" "}
        / {COPY.unsubscribeLink.de.toLowerCase()}
      </p>
    </Shell>
  );
}
