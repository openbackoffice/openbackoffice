import { useEffect, useRef, useState } from "react";
import { Button, Card, CardBody, CardHeader, PageHeader } from "@/components/ui";
import { MIME_CANDIDATES, pickMimeType, recorderSupported } from "@/lib/meetingRecorder";

/**
 * The phone test for the meeting recorder (MEET-1, Abnahme).
 *
 * Step 0 could not measure the browser half: what MediaRecorder does on THIS
 * phone when the screen locks, the app goes to the background, or the wake
 * lock is lost. the operator records on Chrome on the iPhone, which is WebKit under
 * the hood and behaves like Safari. This page answers it by measuring:
 *
 *   - which formats the browser offers (`isTypeSupported`)
 *   - whether a slice arrives every 5 s while the screen is locked
 *   - which lifecycle events fire (visibility, pagehide, freeze, track ended)
 *
 * Nothing is uploaded. The log is kept in this browser (localStorage) so that a
 * page the phone killed still shows what happened before it died, and "Copy log"
 * puts it on the clipboard for the chat.
 */

const PROBE_SLICE_MS = 5_000;
const LOG_KEY = "bf2.meetingProbe.log";

interface LogLine {
  t: string;
  at: number;
  event: string;
  detail?: string;
}

function loadLog(): LogLine[] {
  try {
    return JSON.parse(localStorage.getItem(LOG_KEY) || "[]");
  } catch {
    return [];
  }
}

export default function MeetingProbePage() {
  const [log, setLog] = useState<LogLine[]>(() => loadLog());
  const [running, setRunning] = useState(false);
  const [useWakeLock, setUseWakeLock] = useState(true);
  const [playback, setPlayback] = useState<string | null>(null);
  const startedAt = useRef(0);
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const chunks = useRef<Blob[]>([]);
  const wakeLock = useRef<{ release: () => Promise<void> } | null>(null);

  function add(event: string, detail?: string) {
    const line: LogLine = {
      t: new Date().toISOString().slice(11, 19),
      at: startedAt.current ? Math.round((Date.now() - startedAt.current) / 100) / 10 : 0,
      event,
      detail,
    };
    setLog((prev) => {
      const next = [...prev, line].slice(-500);
      try {
        localStorage.setItem(LOG_KEY, JSON.stringify(next));
      } catch {
        /* storage full: the on-screen log still works */
      }
      return next;
    });
  }

  useEffect(() => {
    const onVis = () => add("visibility", document.visibilityState);
    const onHide = (e: PageTransitionEvent) => add("pagehide", e.persisted ? "persisted (bfcache)" : "");
    const onShow = (e: PageTransitionEvent) => add("pageshow", e.persisted ? "from bfcache" : "");
    const onFreeze = () => add("freeze");
    const onResume = () => add("resume");
    const onOnline = () => add("online");
    const onOffline = () => add("offline");
    document.addEventListener("visibilitychange", onVis);
    window.addEventListener("pagehide", onHide);
    window.addEventListener("pageshow", onShow);
    document.addEventListener("freeze", onFreeze);
    document.addEventListener("resume", onResume);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      document.removeEventListener("visibilitychange", onVis);
      window.removeEventListener("pagehide", onHide);
      window.removeEventListener("pageshow", onShow);
      document.removeEventListener("freeze", onFreeze);
      document.removeEventListener("resume", onResume);
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  const supported = typeof MediaRecorder !== "undefined";
  const formats = MIME_CANDIDATES.map((m) => {
    let ok = false;
    try {
      ok = supported && MediaRecorder.isTypeSupported(m);
    } catch {
      ok = false;
    }
    return { mime: m, ok };
  });
  const standalone =
    window.matchMedia?.("(display-mode: standalone)").matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true;

  async function start() {
    setPlayback(null);
    setLog([]);
    localStorage.removeItem(LOG_KEY);
    chunks.current = [];
    startedAt.current = Date.now();
    add("environment", `${navigator.userAgent} | standalone=${standalone} | secure=${window.isSecureContext}`);
    add("formats", formats.map((f) => `${f.mime}=${f.ok ? "yes" : "no"}`).join(", "));
    try {
      const persisted = await navigator.storage?.persist?.();
      const estimate = await navigator.storage?.estimate?.();
      add("storage", `persist=${persisted} quota=${Math.round((estimate?.quota ?? 0) / 1e6)} MB`);
    } catch {
      add("storage", "no storage API");
    }
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1 } });
    } catch (e) {
      add("getUserMedia FAILED", e instanceof Error ? `${e.name}: ${e.message}` : String(e));
      return;
    }
    stream.current.getAudioTracks().forEach((track) => {
      add("track", `${track.label || "microphone"} readyState=${track.readyState}`);
      track.addEventListener("ended", () => add("track ENDED"));
      track.addEventListener("mute", () => add("track muted"));
      track.addEventListener("unmute", () => add("track unmuted"));
    });
    const mimeType = pickMimeType((m) => MediaRecorder.isTypeSupported(m));
    const rec = new MediaRecorder(stream.current, mimeType ? { mimeType, audioBitsPerSecond: 48_000 } : undefined);
    recorder.current = rec;
    rec.ondataavailable = (e) => {
      chunks.current.push(e.data);
      add("slice", `${e.data.size} bytes, type=${e.data.type || "?"}, recorder=${rec.state}`);
    };
    rec.onstart = () => add("recorder start", rec.mimeType);
    rec.onpause = () => add("recorder PAUSED");
    rec.onresume = () => add("recorder resumed");
    rec.onstop = () => add("recorder stop");
    rec.onerror = (e) => add("recorder ERROR", String((e as unknown as { error?: Error }).error ?? e));
    rec.start(PROBE_SLICE_MS);
    setRunning(true);

    if (useWakeLock) {
      const wl = (navigator as Navigator & { wakeLock?: { request: (t: "screen") => Promise<{ release: () => Promise<void>; addEventListener: (t: string, cb: () => void) => void }> } }).wakeLock;
      if (!wl) {
        add("wake lock", "not supported by this browser");
      } else {
        try {
          const sentinel = await wl.request("screen");
          wakeLock.current = sentinel;
          add("wake lock", "acquired");
          sentinel.addEventListener("release", () => add("wake lock", "released"));
        } catch (e) {
          add("wake lock FAILED", e instanceof Error ? e.message : String(e));
        }
      }
    } else {
      add("wake lock", "off for this run (screen may lock)");
    }
  }

  async function stop() {
    const rec = recorder.current;
    if (rec && rec.state !== "inactive") {
      await new Promise<void>((resolve) => {
        rec.addEventListener("stop", () => resolve(), { once: true });
        rec.stop();
      });
    }
    stream.current?.getTracks().forEach((t) => t.stop());
    await wakeLock.current?.release().catch(() => {});
    const seconds = (Date.now() - startedAt.current) / 1000;
    const bytes = chunks.current.reduce((s, c) => s + c.size, 0);
    const expected = Math.floor(seconds / (PROBE_SLICE_MS / 1000));
    add(
      "SUMMARY",
      `${Math.round(seconds)} s wall clock, ${chunks.current.length} slices (about ${expected} expected), ${bytes} bytes`,
    );
    if (chunks.current.length) {
      const blob = new Blob(chunks.current, { type: chunks.current[0].type || rec?.mimeType || "" });
      setPlayback(URL.createObjectURL(blob));
    }
    setRunning(false);
  }

  async function copy() {
    const text = log.map((l) => `${l.t} +${l.at}s ${l.event}${l.detail ? ` ${l.detail}` : ""}`).join("\n");
    try {
      await navigator.clipboard.writeText(text);
      add("log copied");
    } catch {
      add("copy failed", "select the log and copy it by hand");
    }
  }

  return (
    <div className="space-y-4">
      <PageHeader title="Recorder probe" subtitle="Measures what this phone does to a recording. Nothing is uploaded." />
      <Card>
        <CardHeader title="This browser" />
        <CardBody className="space-y-1 text-sm text-gray-700">
          <p>Recorder available: {recorderSupported() ? "yes" : "no"}</p>
          <p>Installed as an app: {standalone ? "yes" : "no (browser tab)"}</p>
          <p>Screen wake lock: {"wakeLock" in navigator ? "supported" : "not supported"}</p>
          <ul className="text-xs text-gray-500">
            {formats.map((f) => (
              <li key={f.mime}>
                {f.mime}: {f.ok ? "yes" : "no"}
              </li>
            ))}
          </ul>
        </CardBody>
      </Card>
      <Card>
        <CardHeader
          title="Run a probe"
          subtitle="Start, then lock the screen or switch apps for a minute, come back and stop."
        />
        <CardBody className="space-y-3">
          <label className="flex items-center gap-2 text-sm text-gray-700">
            <input
              type="checkbox"
              className="h-4 w-4"
              checked={useWakeLock}
              disabled={running}
              onChange={(e) => setUseWakeLock(e.target.checked)}
            />
            Keep the screen on (wake lock)
          </label>
          <div className="flex flex-wrap gap-2">
            {running ? (
              <Button variant="primary" onClick={() => void stop()}>
                Stop and summarise
              </Button>
            ) : (
              <Button variant="primary" onClick={() => void start()}>
                Start probe
              </Button>
            )}
            <Button onClick={() => void copy()} disabled={log.length === 0}>
              Copy log
            </Button>
          </div>
          {playback && <audio controls src={playback} className="w-full" />}
          <pre className="max-h-96 overflow-y-auto whitespace-pre-wrap rounded-lg border border-border bg-card-raised p-3 font-mono text-xs text-gray-700">
            {log.length === 0
              ? "No probe yet."
              : log.map((l) => `${l.t} +${l.at}s ${l.event}${l.detail ? ` ${l.detail}` : ""}`).join("\n")}
          </pre>
        </CardBody>
      </Card>
    </div>
  );
}
