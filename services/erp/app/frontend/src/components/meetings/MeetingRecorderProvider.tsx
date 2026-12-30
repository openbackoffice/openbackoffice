import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { formatDateTime } from "@/lib/datetime";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { Button, Field, Input, Modal, Segmented, Select, Textarea } from "@/components/ui";
import type { MeetingLanguage } from "@/lib/types";
import {
  MAX_SECONDS,
  MeetingRecorderSession,
  WARN_AT_SECONDS,
  recorderSupported,
  type RecorderSnapshot,
} from "@/lib/meetingRecorder";
import { deleteRecording, listMetas, putMeta, type RecordingMeta } from "@/lib/meetingStore";
import {
  UploadPaused,
  abandonedRecordings,
  pendingUploads,
  uploadRecording,
  type UploadProgress,
} from "@/lib/meetingUpload";
import { formatClock, formatBytes, formatMinutes, MAX_SPEAKERS, speakersFromNames } from "@/components/meetings/meetingFormat";
import { consentTextFor } from "@/lib/meetingConsent";

/**
 * The meeting recorder, mounted ONCE above the routes (MEET-1).
 *
 * It lives here and not on the contact page because a recording must survive
 * everything the app does around it: a route change, a query that 401s, the
 * user glancing at another screen. The contact page only asks it to open.
 *
 * Three surfaces:
 *   1. the setup dialog — participants and the mandatory consent checkbox
 *   2. the black recording screen (OLED: black pixels are off), with a wake lock
 *   3. the "unfinished recording found" dialog after a crash or a closed tab,
 *      plus a quiet background upload of anything finished but not confirmed
 */

export interface RecordTarget {
  type: "person" | "company";
  id: number;
  label: string;
}

interface RecorderContextValue {
  openRecorder: (target: RecordTarget) => void;
  recording: boolean;
}

const RecorderContext = createContext<RecorderContextValue | null>(null);

export function useMeetingRecorder(): RecorderContextValue {
  const ctx = useContext(RecorderContext);
  if (!ctx) throw new Error("useMeetingRecorder must be used within MeetingRecorderProvider");
  return ctx;
}

function newPublicId(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}

type AfterPhase =
  | { kind: "uploading"; progress: UploadProgress | null }
  | { kind: "paused"; message: string; reason: UploadPaused["reason"] }
  | { kind: "done" };

export function MeetingRecorderProvider({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();

  const [setup, setSetup] = useState<RecordTarget | null>(null);
  const sessionRef = useRef<MeetingRecorderSession | null>(null);
  const [snapshot, setSnapshot] = useState<RecorderSnapshot | null>(null);
  const [activeMeta, setActiveMeta] = useState<RecordingMeta | null>(null);
  const [after, setAfter] = useState<AfterPhase | null>(null);
  const [abandoned, setAbandoned] = useState<RecordingMeta[]>([]);
  const [background, setBackground] = useState<string | null>(null);
  const draining = useRef(false);

  const refreshMeetings = useCallback(
    (meta: Pick<RecordingMeta, "target_type" | "target_id">) => {
      void qc.invalidateQueries({ queryKey: ["meetings", meta.target_type, meta.target_id] });
    },
    [qc],
  );

  /** Upload whatever is finished but unconfirmed, one at a time, quietly. */
  const drainPending = useCallback(async () => {
    if (!user || draining.current) return;
    draining.current = true;
    try {
      const metas = await listMetas();
      const activeId = sessionRef.current?.meta.public_id ?? null;
      setAbandoned(abandonedRecordings(metas, user.id, activeId));
      for (const meta of pendingUploads(metas, user.id)) {
        if (meta.public_id === activeId) continue;
        try {
          await uploadRecording(meta.public_id, (p) =>
            setBackground(`Uploading meeting with ${meta.target_label}: ${p.sent} of ${p.total}`),
          );
          toast(`Meeting with ${meta.target_label} uploaded. The minutes follow.`);
          refreshMeetings(meta);
        } catch (e) {
          const message = e instanceof UploadPaused ? e.message : "Upload failed.";
          setBackground(`Meeting with ${meta.target_label} is saved on this device. ${message}`);
          return;
        }
      }
      setBackground(null);
    } catch {
      // IndexedDB unavailable (private mode): nothing to resume.
    } finally {
      draining.current = false;
    }
  }, [user, toast, refreshMeetings]);

  useEffect(() => {
    if (!user) return;
    void drainPending();
    const onOnline = () => void drainPending();
    window.addEventListener("online", onOnline);
    const timer = window.setInterval(() => void drainPending(), 60_000);
    return () => {
      window.removeEventListener("online", onOnline);
      window.clearInterval(timer);
    };
  }, [user, drainPending]);

  // Leaving the page by accident is the commonest way to end a recording early.
  useEffect(() => {
    if (!activeMeta || after) return;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [activeMeta, after]);

  const openRecorder = useCallback(
    (target: RecordTarget) => {
      if (sessionRef.current) {
        toast("A meeting is already being recorded.", "error");
        return;
      }
      setSetup(target);
    },
    [toast],
  );

  async function start(target: RecordTarget, choice: SetupChoice) {
    const { title, participants, consentAt } = choice;
    if (!user) return;
    const meta: RecordingMeta = {
      public_id: newPublicId(),
      user_id: user.id,
      target_type: target.type,
      target_id: target.id,
      target_label: target.label,
      title,
      participants,
      consent_confirmed_at: consentAt,
      started_at: new Date().toISOString(),
      mime_type: "",
      language: choice.language,
      private_minutes: choice.privateMinutes,
      expected_speakers: choice.expectedSpeakers,
      interview: choice.interview,
      consent_text: consentTextFor(choice.interview),
      state: "recording",
      chunk_count: 0,
      total_bytes: 0,
      duration_seconds: 0,
      gaps: [],
      last_saved_at: new Date().toISOString(),
    };
    const session = new MeetingRecorderSession(meta);
    session.onWarn = () => {
      try {
        navigator.vibrate?.(300);
      } catch {
        /* no vibration */
      }
    };
    session.onAutoStop = () => void finish();
    try {
      await session.start();
    } catch (e) {
      // Microphone refused or unusable: nothing was recorded, so nothing may
      // later surface as an "unfinished recording".
      await session.abort().catch(() => {});
      await deleteRecording(meta.public_id).catch(() => {});
      throw e;
    }
    sessionRef.current = session;
    setActiveMeta(session.meta);
    session.subscribe(setSnapshot);
    setSetup(null);
  }

  async function runUpload(publicId: string, meta: RecordingMeta) {
    setAfter({ kind: "uploading", progress: null });
    try {
      await uploadRecording(publicId, (p) => setAfter({ kind: "uploading", progress: p }));
      setAfter({ kind: "done" });
      refreshMeetings(meta);
    } catch (e) {
      const paused = e instanceof UploadPaused ? e : new UploadPaused("server", "Upload failed.");
      setAfter({ kind: "paused", message: paused.message, reason: paused.reason });
    }
  }

  async function finish() {
    const session = sessionRef.current;
    if (!session) return;
    const meta = await session.stop();
    sessionRef.current = null;
    setActiveMeta(meta);
    await runUpload(meta.public_id, meta);
  }

  async function discardActive() {
    const session = sessionRef.current;
    if (!session) return;
    await session.abort();
    await deleteRecording(session.meta.public_id);
    sessionRef.current = null;
    setActiveMeta(null);
    setSnapshot(null);
    toast("Recording discarded. Nothing was uploaded.");
  }

  function closeAfter() {
    setAfter(null);
    setActiveMeta(null);
    setSnapshot(null);
    void drainPending();
  }

  async function resumeAbandoned(meta: RecordingMeta) {
    await putMeta({ ...meta, state: "finished", ended_at: meta.ended_at ?? meta.last_saved_at });
    setAbandoned((list) => list.filter((m) => m.public_id !== meta.public_id));
    void drainPending();
  }

  async function discardAbandoned(meta: RecordingMeta) {
    await deleteRecording(meta.public_id);
    if (meta.server_id !== undefined) {
      // A row the server created for it, holding no confirmed audio. Best effort.
      await api.delete(`/meetings/${meta.server_id}`).catch(() => {});
    }
    setAbandoned((list) => list.filter((m) => m.public_id !== meta.public_id));
  }

  const recording = activeMeta !== null && after === null;

  return (
    <RecorderContext.Provider value={{ openRecorder, recording }}>
      {children}
      {setup && (
        <SetupDialog
          target={setup}
          onCancel={() => setSetup(null)}
          onStart={async (choice) => {
            try {
              await start(setup, choice);
            } catch (e) {
              const name = e instanceof DOMException ? e.name : "";
              toast(
                name === "NotAllowedError"
                  ? "The microphone was not allowed. Allow it in the browser settings and try again."
                  : e instanceof Error
                    ? e.message
                    : "The recording could not start.",
                "error",
              );
            }
          }}
        />
      )}
      {recording && snapshot && activeMeta && (
        <RecordingScreen
          meta={activeMeta}
          snapshot={snapshot}
          onFinish={() => void finish()}
          onDiscard={() => void discardActive()}
        />
      )}
      {after && activeMeta && (
        <AfterDialog
          meta={activeMeta}
          phase={after}
          onRetry={() => void runUpload(activeMeta.public_id, activeMeta)}
          onClose={closeAfter}
        />
      )}
      {!recording && !after && abandoned.length > 0 && (
        <AbandonedDialog
          items={abandoned}
          onUpload={(m) => void resumeAbandoned(m)}
          onDiscard={(m) => void discardAbandoned(m)}
          onLater={() => setAbandoned([])}
        />
      )}
      {!recording && !after && background && (
        <div
          role="status"
          className="fixed left-4 bottom-[calc(var(--bar-h,0px)+1rem)] md:left-auto md:right-4 z-40 max-w-sm rounded-lg border border-border bg-card-raised px-3 py-2 text-xs text-gray-700"
        >
          {background}
        </div>
      )}
    </RecorderContext.Provider>
  );
}

// ── Setup ────────────────────────────────────────────────────────────────────

interface SetupChoice {
  title: string;
  participants: string;
  consentAt: string;
  /** Feedback B (2026-10-16): fixed language unless "mixed". English default. */
  language: MeetingLanguage;
  /** Sensitive meeting: minutes from the private (TEE) model. */
  privateMinutes: boolean;
  /** MEET-2: fixes the speaker count; null = counted automatically. */
  expectedSpeakers: number | null;
  /** INTERVIEW-1: "This is an interview". Changes the consent sentence. */
  interview: boolean;
}

/** The API accepts 1 to 10; more voices than that are left to the automatic count. */
const SPEAKER_CHOICES = Array.from({ length: MAX_SPEAKERS }, (_, i) => i + 1);

const LANGUAGE_OPTIONS: { value: MeetingLanguage; label: string }[] = [
  { value: "en", label: "English" },
  { value: "de", label: "German" },
  { value: "mixed", label: "Mixed" },
];

function SetupDialog({
  target,
  onCancel,
  onStart,
}: {
  target: RecordTarget;
  onCancel: () => void;
  onStart: (choice: SetupChoice) => Promise<void>;
}) {
  const [title, setTitle] = useState("");
  const [participants, setParticipants] = useState("");
  const [consentAt, setConsentAt] = useState<string | null>(null);
  const [language, setLanguage] = useState<MeetingLanguage>("en");
  const [privateMinutes, setPrivateMinutes] = useState(false);
  const [chosenSpeakers, setChosenSpeakers] = useState<number | null>(null);
  /** MEET-3: until the recorder picks a count, it follows the names typed.
   *  Before, the two fields were independent and the count stayed on
   *  Automatic, which folded a quiet third voice into a louder one. */
  const [speakersTouched, setSpeakersTouched] = useState(false);
  const expectedSpeakers = speakersTouched ? chosenSpeakers : speakersFromNames(participants);
  const [interview, setInterview] = useState(false);
  const [starting, setStarting] = useState(false);
  const supported = recorderSupported();

  /** INTERVIEW-1: switching the kind of recording withdraws a tick already
   *  given. The consent stored is the sentence shown at the moment of the
   *  tick, and a tick given to the other sentence is not consent to this one. */
  function chooseInterview(value: boolean) {
    setInterview(value);
    setConsentAt(null);
    // Interviews are in English or German (the operator, 2026-10-17); "Mixed" can
    // land on a third language and then no quote can be checked.
    if (value && language === "mixed") setLanguage("en");
  }
  const languageOptions = interview
    ? LANGUAGE_OPTIONS.filter((o) => o.value !== "mixed")
    : LANGUAGE_OPTIONS;

  return (
    <Modal
      title={`Record meeting with ${target.label}`}
      onClose={onCancel}
      dismissOnBackdrop={false}
      footer={
        <>
          <Button variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={!consentAt || starting || !supported}
            onClick={async () => {
              if (!consentAt) return;
              setStarting(true);
              await onStart({
                title: title.trim(),
                participants: participants.trim(),
                consentAt,
                language,
                privateMinutes,
                expectedSpeakers,
                interview,
              });
              setStarting(false);
            }}
          >
            {starting ? "Starting…" : "Start recording"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {!supported && (
          <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
            This browser cannot record audio here. Use a current Chrome, Safari or Firefox over https.
          </p>
        )}
        <label className="flex items-start gap-3 rounded-lg border border-border bg-card-raised p-3 text-sm text-gray-800">
          <input
            type="checkbox"
            className="mt-1 h-4 w-4"
            checked={interview}
            onChange={(e) => chooseInterview(e.target.checked)}
          />
          <span>
            <span className="font-medium">This is an interview</span>
            <span className="block text-xs text-gray-500">
              For an article on the blog or in the magazine. The consent then covers publication, after the
              interviewee has read and approved the draft. It cannot be switched on later.
            </span>
          </span>
        </label>
        <Field label="Title (optional)">
          <Input
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder={interview ? `Interview with ${target.label}` : `Meeting with ${target.label}`}
          />
        </Field>
        <Field
          label="Who is speaking?"
          hint="Everyone who speaks, you included. The names help the transcription spell them right, and their number tells the voices apart."
        >
          <Textarea
            rows={2}
            value={participants}
            onChange={(e) => setParticipants(e.target.value)}
            placeholder="Names, separated by commas"
            className="resize-none"
          />
        </Field>
        <Field
          label="Spoken language"
          hint={
            language === "mixed"
              ? "Detected passage by passage. Best for German and English in one meeting; can misread single words."
              : "Whisper listens for this language only. The minutes are in English either way."
          }
        >
          <Segmented<MeetingLanguage> value={language} onChange={setLanguage} options={languageOptions} ariaLabel="Spoken language" />
        </Field>
        <Field
          label="How many people will speak?"
          htmlFor="meeting-speakers"
          hint={
            !speakersTouched && expectedSpeakers !== null
              ? "Counted from the names above. Change it if someone else speaks too."
              : "Used to tell the voices apart in the transcript. The number makes it much more reliable; leave Automatic if you are not sure."
          }
        >
          <Select
            id="meeting-speakers"
            value={expectedSpeakers ?? ""}
            onChange={(e) => {
              setSpeakersTouched(true);
              setChosenSpeakers(e.target.value ? Number(e.target.value) : null);
            }}
          >
            <option value="">Automatic</option>
            {SPEAKER_CHOICES.map((n) => (
              <option key={n} value={n}>
                {n === 1 ? "1 (only one voice)" : n}
              </option>
            ))}
          </Select>
        </Field>
        <label className="flex items-start gap-3 rounded-lg border border-border bg-card-raised p-3 text-sm text-gray-800">
          <input
            type="checkbox"
            className="mt-1 h-4 w-4"
            checked={privateMinutes}
            onChange={(e) => setPrivateMinutes(e.target.checked)}
          />
          <span>
            <span className="font-medium">Sensitive meeting: use the private model</span>
            <span className="block text-xs text-gray-500">
              The minutes are written by a model in a hardware enclave that the provider cannot read. If it is
              not available, the minutes fail with a note; the normal model is never used instead.
            </span>
          </span>
        </label>
        <label className="flex items-start gap-3 rounded-lg border border-border bg-card-raised p-3 text-sm text-gray-800">
          <input
            type="checkbox"
            className="mt-1 h-4 w-4"
            checked={consentAt !== null}
            onChange={(e) => setConsentAt(e.target.checked ? new Date().toISOString() : null)}
          />
          <span>
            <span className="font-medium">{consentTextFor(interview)}</span>
            <span className="block text-xs text-gray-500">
              {interview
                ? "Required. Read it out before you start, so the recording begins with it. Saved word for word with the recording, with the time you ticked it."
                : "Required. Saved with the recording, with the time you ticked it."}
            </span>
          </span>
        </label>
        <ul className="list-disc space-y-1 pl-5 text-xs text-gray-500">
          <li>The audio stays on this device until you press Finish. No connection is needed while recording.</li>
          <li>
            Then it is uploaded to the company server and transcribed there, which takes about half an hour per hour of
            meeting.
          </li>
          <li>
            {privateMinutes
              ? "Only the transcript text goes to the private model, encrypted, to write the minutes in English."
              : "Only the transcript text goes to Claude to write the minutes, always in English."}
          </li>
          <li>
            {interview
              ? "For an interview the audio stays until the article is published (at most 180 days), then 30 days more, so every quote can be checked by listening. It is not backed up."
              : "The audio is deleted 30 days after the minutes are ready, and it is not backed up."}
          </li>
          <li>The screen stays on and turns black. Keep this page open; do not lock the phone.</li>
          <li>Recording stops by itself after 3 hours.</li>
        </ul>
      </div>
    </Modal>
  );
}

// ── The black screen ─────────────────────────────────────────────────────────

function RecordingScreen({
  meta,
  snapshot,
  onFinish,
  onDiscard,
}: {
  meta: RecordingMeta;
  snapshot: RecorderSnapshot;
  onFinish: () => void;
  onDiscard: () => void;
}) {
  const [controls, setControls] = useState(true);
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const hideTimer = useRef<number | null>(null);

  const show = useCallback(() => {
    setControls(true);
    if (hideTimer.current) window.clearTimeout(hideTimer.current);
    hideTimer.current = window.setTimeout(() => {
      setControls(false);
      setConfirmDiscard(false);
    }, 10_000);
  }, []);

  useEffect(() => {
    show();
    return () => {
      if (hideTimer.current) window.clearTimeout(hideTimer.current);
    };
  }, [show]);

  const left = MAX_SECONDS - snapshot.elapsedSeconds;
  const hiddenGaps = snapshot.gaps.filter((g) => g.kind === "hidden");

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Recording meeting"
      className="fixed inset-0 z-[70] flex flex-col items-center justify-center bg-black px-6 text-center select-none"
      onPointerDown={show}
    >
      <div className="flex items-center gap-2 text-sm text-gray-500">
        <span className="inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-red-600" aria-hidden="true" />
        Recording
      </div>
      <div className="mt-3 font-mono text-4xl tabular-nums text-gray-500">{formatClock(snapshot.elapsedSeconds)}</div>
      <div className="mt-2 text-sm text-gray-500">{meta.target_label}</div>

      {snapshot.elapsedSeconds >= WARN_AT_SECONDS && (
        <p className="mt-6 max-w-sm rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-700">
          {formatMinutes(left)} left. The recording stops by itself at 3:00 and is uploaded.
        </p>
      )}
      {snapshot.sessionLost && (
        <p className="mt-4 max-w-sm rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-700">
          You were signed out. The recording continues on this device; after Finish, sign in again and the
          upload continues.
        </p>
      )}
      {snapshot.notice && (
        <p className="mt-4 max-w-sm rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-700">
          {snapshot.notice}
        </p>
      )}

      {controls && (
        <div className="mt-8 w-full max-w-sm space-y-4">
          <div className="space-y-1 text-xs text-gray-500">
            <p>
              Saved on this device: {snapshot.chunks} parts, {formatBytes(snapshot.bytes)}.
            </p>
            <p>
              {snapshot.wakeLock === "on"
                ? "The screen stays on."
                : snapshot.wakeLock === "unsupported"
                  ? "This browser cannot keep the screen on. Keep tapping the screen now and then."
                  : "The screen may turn off. Tap the screen to keep it on."}
            </p>
            {hiddenGaps.length > 0 && (
              <p>
                The page was in the background {hiddenGaps.length} time{hiddenGaps.length === 1 ? "" : "s"}. Those
                stretches are marked in the minutes.
              </p>
            )}
          </div>
          <div className="flex flex-col gap-2">
            <Button variant="primary" onClick={onFinish}>
              Finish and upload
            </Button>
            {confirmDiscard ? (
              <Button variant="danger" onClick={onDiscard}>
                Discard this recording for good
              </Button>
            ) : (
              <Button variant="danger-ghost" onClick={() => setConfirmDiscard(true)}>
                Discard…
              </Button>
            )}
          </div>
        </div>
      )}
      {!controls && <p className="mt-8 text-xs text-gray-500">Tap to show the controls.</p>}
    </div>
  );
}

// ── After Finish ─────────────────────────────────────────────────────────────

function AfterDialog({
  meta,
  phase,
  onRetry,
  onClose,
}: {
  meta: RecordingMeta;
  phase: AfterPhase;
  onRetry: () => void;
  onClose: () => void;
}) {
  return (
    <Modal
      title={`Meeting with ${meta.target_label}`}
      onClose={phase.kind === "uploading" ? () => {} : onClose}
      dismissOnBackdrop={false}
      footer={
        phase.kind === "uploading" ? null : phase.kind === "paused" ? (
          <>
            <Button variant="ghost" onClick={onClose}>
              Close, upload later
            </Button>
            {phase.reason === "signed-out" ? (
              <Button variant="primary" onClick={() => (window.location.href = "/login")}>
                Sign in
              </Button>
            ) : (
              <Button variant="primary" onClick={onRetry}>
                Try again
              </Button>
            )}
          </>
        ) : (
          <Button variant="primary" onClick={onClose}>
            Done
          </Button>
        )
      }
    >
      <div className="space-y-3 text-sm text-gray-800">
        <p>
          {formatClock(meta.duration_seconds)} recorded, {meta.chunk_count} parts, {formatBytes(meta.total_bytes)}.
        </p>
        {phase.kind === "uploading" && (
          <p>
            {phase.progress === null || phase.progress.phase === "creating"
              ? "Connecting to the server…"
              : phase.progress.phase === "verifying"
                ? "Checking the copy on the server…"
                : `Uploading part ${phase.progress.sent} of ${phase.progress.total}…`}
          </p>
        )}
        {phase.kind === "paused" && (
          <>
            <p className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-amber-700">{phase.message}</p>
            <p className="text-xs text-gray-500">
              Nothing is lost: the recording stays on this device until the server has confirmed a complete,
              matching copy. The upload also continues by itself whenever this app is open and online.
            </p>
          </>
        )}
        {phase.kind === "done" && (
          <p>
            Uploaded and verified on the server. The local copy was removed. Transcription and minutes follow; a
            two-hour meeting takes about half an hour.
          </p>
        )}
      </div>
    </Modal>
  );
}

// ── After a crash ────────────────────────────────────────────────────────────

function AbandonedDialog({
  items,
  onUpload,
  onDiscard,
  onLater,
}: {
  items: RecordingMeta[];
  onUpload: (m: RecordingMeta) => void;
  onDiscard: (m: RecordingMeta) => void;
  onLater: () => void;
}) {
  const [confirming, setConfirming] = useState<string | null>(null);
  return (
    <Modal title="Unfinished recording found" onClose={onLater} dismissOnBackdrop={false}>
      <div className="space-y-4">
        <p className="text-sm text-gray-700">
          A recording was still running when this page closed. What was saved can be uploaded now.
        </p>
        {items.map((m) => (
          <div key={m.public_id} className="space-y-2 rounded-lg border border-border bg-card-raised p-3">
            <div className="text-sm font-medium text-gray-900">Meeting with {m.target_label}</div>
            <div className="text-xs text-gray-500">
              Started {formatDateTime(m.started_at)} · {formatClock(m.duration_seconds)} saved ·{" "}
              {formatBytes(m.total_bytes)}
            </div>
            <div className="flex flex-wrap justify-end gap-2">
              {confirming === m.public_id ? (
                <Button size="sm" variant="danger" onClick={() => onDiscard(m)}>
                  Discard for good
                </Button>
              ) : (
                <Button size="sm" variant="danger-ghost" onClick={() => setConfirming(m.public_id)}>
                  Discard…
                </Button>
              )}
              <Button size="sm" variant="primary" onClick={() => onUpload(m)}>
                Upload
              </Button>
            </div>
          </div>
        ))}
      </div>
    </Modal>
  );
}
