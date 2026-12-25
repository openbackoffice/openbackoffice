import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { MeetingDetail } from "@/lib/types";
import { Button } from "@/components/ui";
import { appLocale } from "@/lib/regional";
import { partFor } from "@/components/meetings/meetingTranscript";

/** The recording's audio for the meeting dialog, shared by its tabs (MEET-1, MEET-2).
 *
 *  The audio comes through the authenticated endpoint as a Blob: an <audio
 *  src> cannot carry the bearer token, and the file is never served openly.
 *  Since MEET-2 the server hands out the seekable copy when it exists, so the
 *  player knows its length and can jump; `jump(t)` is what a click on a time
 *  in the transcript calls. It loads the audio first if needed, then waits
 *  until every part knows its length before choosing the part.
 */
export interface MeetingAudio {
  urls: string[];
  loading: boolean;
  error: string | null;
  load: () => void;
  jump: (seconds: number) => void;
  /** Ref callback for the <audio> of part `i`. */
  register: (i: number) => (el: HTMLAudioElement | null) => void;
  /** Called by each <audio> when its length is known. */
  onMetadata: () => void;
}

export function useMeetingAudio(meeting: MeetingDetail | undefined): MeetingAudio {
  const [urls, setUrls] = useState<string[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState<number | null>(null);
  const [metaTick, setMetaTick] = useState(0);
  const players = useRef<(HTMLAudioElement | null)[]>([]);

  useEffect(() => () => urls.forEach((u) => URL.revokeObjectURL(u)), [urls]);

  const id = meeting?.id;
  const parts = meeting?.segment_count ?? 1;
  const load = useCallback(async () => {
    if (id === undefined || loading || urls.length) return;
    setLoading(true);
    setError(null);
    try {
      const loaded: string[] = [];
      for (let part = 0; part < parts; part++) {
        const r = await api.get(`/meetings/${id}/audio`, { params: { part }, responseType: "blob", timeout: 300_000 });
        loaded.push(URL.createObjectURL(r.data as Blob));
      }
      setUrls(loaded);
    } catch {
      setError("The audio could not be loaded.");
      setPending(null);
    } finally {
      setLoading(false);
    }
  }, [id, parts, loading, urls.length]);

  const jump = useCallback(
    (seconds: number) => {
      setPending(seconds);
      void load();
    },
    [load],
  );

  useEffect(() => {
    if (pending === null || urls.length === 0) return;
    const els = players.current.slice(0, urls.length);
    // Not mounted yet, or a part does not know whether it has a length yet:
    // the next `loadedmetadata` runs this again.
    if (els.length < urls.length || els.some((el) => !el || el.readyState < 1)) return;
    const { part, offset } = partFor(
      pending,
      els.map((el) => (el as HTMLAudioElement).duration),
    );
    els.forEach((el, i) => {
      if (i !== part) el?.pause();
    });
    const target = els[part] as HTMLAudioElement;
    target.currentTime = offset;
    target.scrollIntoView({ block: "nearest" });
    // The click that asked for this may be too long ago for autoplay rules;
    // the position is set either way, and the play button is right there.
    void target.play().catch(() => undefined);
    setPending(null);
  }, [pending, urls, metaTick]);

  const register = useCallback(
    (i: number) => (el: HTMLAudioElement | null) => {
      players.current[i] = el;
    },
    [],
  );
  const onMetadata = useCallback(() => setMetaTick((n) => n + 1), []);

  return { urls, loading, error, load: () => void load(), jump, register, onMetadata };
}

export function AudioPlayers({ meeting, audio, compact = false }: { meeting: MeetingDetail; audio: MeetingAudio; compact?: boolean }) {
  if (!meeting.has_audio) {
    return (
      <p className="text-sm text-gray-500">
        {meeting.audio_deleted_at
          ? `The audio was deleted on ${new Date(meeting.audio_deleted_at).toLocaleDateString(appLocale())} (kept 30 days).`
          : "The audio is not on the server yet."}
      </p>
    );
  }
  return (
    <div className="space-y-2">
      {audio.urls.length === 0 ? (
        <Button size="sm" disabled={audio.loading} onClick={audio.load}>
          {audio.loading ? "Loading audio…" : "Load audio"}
        </Button>
      ) : (
        audio.urls.map((u, i) => (
          <div key={u} className="space-y-1">
            {audio.urls.length > 1 && <div className="text-xs text-gray-500">Part {i + 1}</div>}
            <audio
              ref={audio.register(i)}
              controls
              preload="metadata"
              src={u}
              onLoadedMetadata={audio.onMetadata}
              className="w-full"
            />
          </div>
        ))
      )}
      {audio.error && <p className="text-xs text-red-700">{audio.error}</p>}
      {!compact && !meeting.playable && (
        <p className="text-xs text-gray-500">
          The seekable copy is still being made, so the player may not show the length yet.
        </p>
      )}
      {!compact && meeting.audio_delete_after && (
        <p className="text-xs text-gray-500">
          Deleted automatically after {new Date(meeting.audio_delete_after).toLocaleDateString(appLocale())}. Not in
          the backup.
        </p>
      )}
    </div>
  );
}
