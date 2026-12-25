import { holdSessionActive } from "@/lib/sessionActivity";
import {
  putChunkWithMeta,
  putMeta,
  requestPersistentStorage,
  type RecordingGap,
  type RecordingMeta,
} from "@/lib/meetingStore";
import { sha256Hex } from "@/lib/meetingUpload";

/**
 * One meeting being recorded (MEET-1). Owns the microphone, the MediaRecorder,
 * the wake lock and the session hold; writes every slice to IndexedDB.
 *
 * DECISIONS THAT LIVE HERE
 *
 * • Slices of 15 s. The prompt suggested ~30 s; 15 halves what a crash can cost
 *   and three hours are still only 720 chunks (server cap 2,000).
 * • 48 kbit/s mono: speech for whisper, ~65 MB for the 3-hour maximum.
 * • A SEGMENT is one MediaRecorder. Each one writes its own container header,
 *   so when the browser kills the microphone (WebKit does that when the screen
 *   locks) a new recorder starts a new segment, and the server assembles every
 *   segment into its own file. Concatenating two headers would not be audio.
 * • Hidden page = possible gap. We cannot see from here whether the OS paused
 *   the microphone, so every hidden stretch longer than a few seconds is
 *   recorded as `hidden`, and a forced restart as `restart`. The minutes show
 *   both, so a missing passage reads as "the phone was locked".
 * • Hard stop at 3:00 with a warning at 2:45 (scope sync).
 */

export const SLICE_MS = 15_000;
export const AUDIO_BITS_PER_SECOND = 48_000;
export const WARN_AT_SECONDS = 2 * 3600 + 45 * 60;
export const MAX_SECONDS = 3 * 3600;
/** A hidden stretch shorter than this is a notification shade, not a gap. */
const GAP_MIN_SECONDS = 3;

/** In order of preference. WebKit (Safari, and Chrome on the iPhone) has only mp4. */
export const MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4;codecs=mp4a.40.2",
  "audio/mp4",
  "audio/ogg;codecs=opus",
];

const SERVER_MIME_BASES = ["audio/webm", "audio/ogg", "audio/mp4", "audio/aac"];

export function pickMimeType(isSupported: (m: string) => boolean): string | null {
  for (const candidate of MIME_CANDIDATES) {
    try {
      if (isSupported(candidate)) return candidate;
    } catch {
      // Some engines throw on a codec string they do not parse.
    }
  }
  return null;
}

export function mimeBase(mime: string): string {
  return mime.split(";")[0].trim().toLowerCase();
}

export function recorderSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof MediaRecorder !== "undefined" &&
    !!navigator.mediaDevices?.getUserMedia &&
    typeof indexedDB !== "undefined" &&
    !!crypto?.subtle
  );
}

export interface RecorderSnapshot {
  elapsedSeconds: number;
  chunks: number;
  bytes: number;
  gaps: RecordingGap[];
  wakeLock: "on" | "unsupported" | "lost";
  warned: boolean;
  /** Set when the recorder had to restart or the mic disappeared. */
  notice: string | null;
  sessionLost: boolean;
}

type Listener = (s: RecorderSnapshot) => void;

interface WakeLockSentinelLike {
  release: () => Promise<void>;
  addEventListener: (type: "release", cb: () => void) => void;
}

export class MeetingRecorderSession {
  meta: RecordingMeta;
  private stream: MediaStream | null = null;
  private recorder: MediaRecorder | null = null;
  private segment = -1;
  private seq = 0;
  private queue: Promise<void> = Promise.resolve();
  private releaseHold: (() => void) | null = null;
  private wakeLock: WakeLockSentinelLike | null = null;
  private wakeState: RecorderSnapshot["wakeLock"] = "lost";
  private startedAt = 0;
  private hiddenAt: number | null = null;
  private needsRestart = false;
  private stopping = false;
  private warned = false;
  private notice: string | null = null;
  private sessionLost = false;
  private tick: number | null = null;
  private listeners = new Set<Listener>();
  private writeError: string | null = null;
  onWarn: () => void = () => {};
  onAutoStop: () => void = () => {};

  constructor(meta: RecordingMeta) {
    this.meta = meta;
  }

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    listener(this.snapshot());
    return () => this.listeners.delete(listener);
  }

  snapshot(): RecorderSnapshot {
    return {
      elapsedSeconds: this.elapsed(),
      chunks: this.meta.chunk_count,
      bytes: this.meta.total_bytes,
      gaps: this.meta.gaps,
      wakeLock: this.wakeState,
      warned: this.warned,
      notice: this.writeError ?? this.notice,
      sessionLost: this.sessionLost,
    };
  }

  private emit() {
    const snap = this.snapshot();
    this.listeners.forEach((l) => l(snap));
  }

  private elapsed(): number {
    return this.startedAt ? (Date.now() - this.startedAt) / 1000 : 0;
  }

  async start(): Promise<void> {
    void requestPersistentStorage();
    await putMeta(this.meta);
    this.startedAt = Date.now();
    await this.startSegment();
    this.releaseHold = holdSessionActive("meeting-recording");
    await this.acquireWakeLock();
    document.addEventListener("visibilitychange", this.onVisibility);
    window.addEventListener("bf2:session-ended-while-held", this.onSessionLost);
    this.tick = window.setInterval(this.onTick, 1000);
    this.emit();
  }

  private async startSegment(): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: false, noiseSuppression: true, autoGainControl: true },
    });
    const mimeType = pickMimeType((m) => MediaRecorder.isTypeSupported(m));
    this.recorder = new MediaRecorder(
      this.stream,
      mimeType ? { mimeType, audioBitsPerSecond: AUDIO_BITS_PER_SECOND } : { audioBitsPerSecond: AUDIO_BITS_PER_SECOND },
    );
    this.segment += 1;
    const segment = this.segment;
    const actual = this.recorder.mimeType || mimeType || "";
    if (segment === 0 && actual) this.meta.mime_type = actual;
    if (!SERVER_MIME_BASES.includes(mimeBase(this.meta.mime_type))) {
      this.stream.getTracks().forEach((t) => t.stop());
      throw new Error(`This browser records ${this.meta.mime_type || "an unknown format"}, which the server cannot read.`);
    }
    this.recorder.ondataavailable = (event: BlobEvent) => {
      if (!event.data || event.data.size === 0) return;
      this.enqueue(event.data, segment);
    };
    this.stream.getAudioTracks().forEach((track) => {
      track.addEventListener("ended", () => {
        if (!this.stopping) {
          this.needsRestart = true;
          this.notice = "The microphone was taken away. Recording continues as soon as the page is visible.";
          this.emit();
        }
      });
    });
    this.recorder.onerror = () => {
      this.needsRestart = true;
      this.emit();
    };
    this.recorder.start(SLICE_MS);
  }

  /** Slices are written strictly in order, even though hashing is async. */
  private enqueue(blob: Blob, segment: number) {
    this.queue = this.queue.then(async () => {
      try {
        const data = await blob.arrayBuffer();
        const sha256 = await sha256Hex(data);
        const seq = this.seq;
        this.meta = {
          ...this.meta,
          chunk_count: seq + 1,
          total_bytes: this.meta.total_bytes + data.byteLength,
          duration_seconds: this.elapsed(),
          last_saved_at: new Date().toISOString(),
        };
        await putChunkWithMeta(
          { public_id: this.meta.public_id, seq, segment, data, sha256, size: data.byteLength },
          this.meta,
        );
        this.seq += 1;
        this.writeError = null;
      } catch (e) {
        // Storage full or blocked. Said loudly: a recording that silently
        // stopped saving is the exact failure this design exists to prevent.
        this.writeError = "This device could not save the last part of the recording (storage full?).";
        console.error("meeting chunk write failed", e);
      }
      this.emit();
    });
  }

  private onTick = () => {
    const seconds = this.elapsed();
    if (!this.warned && seconds >= WARN_AT_SECONDS) {
      this.warned = true;
      this.onWarn();
    }
    if (seconds >= MAX_SECONDS && !this.stopping) {
      this.onAutoStop();
      return;
    }
    // A recorder that died while visible (no visibility event to notice it).
    if (document.visibilityState === "visible" && (this.needsRestart || this.recorder?.state === "inactive")) {
      void this.restartSegment();
    }
    this.emit();
  };

  private onVisibility = () => {
    if (document.visibilityState === "hidden") {
      this.hiddenAt = this.elapsed();
      // Ask the recorder for what it has, so a page the OS kills while hidden
      // loses as little as possible.
      try {
        this.recorder?.requestData();
      } catch {
        /* inactive */
      }
      return;
    }
    if (this.hiddenAt !== null) {
      const away = this.elapsed() - this.hiddenAt;
      if (away >= GAP_MIN_SECONDS) {
        this.meta = {
          ...this.meta,
          gaps: [...this.meta.gaps, { at_seconds: Math.round(this.hiddenAt), duration_seconds: Math.round(away), kind: "hidden" }],
        };
        void putMeta(this.meta);
      }
      this.hiddenAt = null;
    }
    // The wake lock is released whenever the page is hidden; take it again.
    void this.acquireWakeLock();
    if (this.needsRestart || this.recorder?.state === "inactive") void this.restartSegment();
    this.emit();
  };

  private onSessionLost = () => {
    this.sessionLost = true;
    this.emit();
  };

  private restarting = false;
  private async restartSegment() {
    if (this.restarting || this.stopping) return;
    this.restarting = true;
    try {
      try {
        if (this.recorder && this.recorder.state !== "inactive") this.recorder.stop();
      } catch {
        /* already gone */
      }
      this.stream?.getTracks().forEach((t) => t.stop());
      await this.startSegment();
      this.needsRestart = false;
      this.meta = {
        ...this.meta,
        gaps: [...this.meta.gaps, { at_seconds: Math.round(this.elapsed()), duration_seconds: 0, kind: "restart" }],
      };
      await putMeta(this.meta);
      this.notice = "The recorder had to restart. A short piece may be missing.";
    } catch {
      this.notice = "The microphone is not available. Unlock the phone and keep this page open.";
    } finally {
      this.restarting = false;
      this.emit();
    }
  }

  private async acquireWakeLock() {
    const wl = (navigator as Navigator & { wakeLock?: { request: (t: "screen") => Promise<WakeLockSentinelLike> } }).wakeLock;
    if (!wl) {
      this.wakeState = "unsupported";
      return;
    }
    if (document.visibilityState !== "visible") return;
    try {
      this.wakeLock = await wl.request("screen");
      this.wakeState = "on";
      this.wakeLock.addEventListener("release", () => {
        this.wakeState = "lost";
        this.emit();
      });
    } catch {
      this.wakeState = "lost";
    }
    this.emit();
  }

  /** Stop, wait for the last slice to be written, mark the meta finished. */
  async stop(): Promise<RecordingMeta> {
    this.stopping = true;
    if (this.tick !== null) window.clearInterval(this.tick);
    document.removeEventListener("visibilitychange", this.onVisibility);
    window.removeEventListener("bf2:session-ended-while-held", this.onSessionLost);
    const recorder = this.recorder;
    if (recorder && recorder.state !== "inactive") {
      await new Promise<void>((resolve) => {
        recorder.addEventListener("stop", () => resolve(), { once: true });
        recorder.stop();
      });
    }
    await this.queue;
    this.stream?.getTracks().forEach((t) => t.stop());
    try {
      await this.wakeLock?.release();
    } catch {
      /* already released */
    }
    this.meta = {
      ...this.meta,
      state: "finished",
      ended_at: new Date().toISOString(),
      duration_seconds: this.elapsed(),
    };
    await putMeta(this.meta);
    this.releaseHold?.();
    this.releaseHold = null;
    return this.meta;
  }

  /** Throw the recording away: stop everything, no upload. The caller deletes. */
  async abort(): Promise<void> {
    this.stopping = true;
    if (this.tick !== null) window.clearInterval(this.tick);
    document.removeEventListener("visibilitychange", this.onVisibility);
    window.removeEventListener("bf2:session-ended-while-held", this.onSessionLost);
    try {
      if (this.recorder && this.recorder.state !== "inactive") this.recorder.stop();
    } catch {
      /* gone */
    }
    this.stream?.getTracks().forEach((t) => t.stop());
    await this.queue;
    try {
      await this.wakeLock?.release();
    } catch {
      /* released */
    }
    this.releaseHold?.();
    this.releaseHold = null;
  }
}
