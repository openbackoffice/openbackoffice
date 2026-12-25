import { isAxiosError } from "axios";
import { api } from "@/lib/api";
import {
  deleteRecording,
  getChunks,
  getMeta,
  putMeta,
  type RecordingMeta,
} from "@/lib/meetingStore";
import type { MeetingFinalizeOut, MeetingUploadStatus } from "@/lib/types";

/**
 * Upload a finished recording from IndexedDB, resumably (MEET-1).
 *
 * Every step can be repeated without harm, and that is the whole design:
 *
 *   create      idempotent on the browser-made public_id
 *   chunk PUT   the server stores a (recording, seq) once; a resend is a no-op
 *   status GET  says which seqs it already holds — only the rest are sent
 *   finalize    a repeat returns the same confirmation
 *
 * So "the token ran out", "the train went into a tunnel" and "the tab was
 * closed" all have the same recovery: call `uploadRecording` again.
 *
 * ⚠️ The local copy is deleted in exactly one place, at the very end, and only
 * when the server's confirmation names the same byte count AND the same
 * manifest hash this browser computed from its own chunks. The server builds
 * that hash by reading the ASSEMBLED files back, not from its receipts — so a
 * match means the audio on the box is the audio on the phone.
 */

export type UploadPhase = "creating" | "sending" | "verifying" | "done";

export interface UploadProgress {
  phase: UploadPhase;
  sent: number;
  total: number;
}

/** Why an upload stopped without failing: it can simply be tried again. */
export class UploadPaused extends Error {
  constructor(public reason: "offline" | "signed-out" | "server", message: string) {
    super(message);
  }
}

export async function sha256Hex(data: ArrayBuffer | Uint8Array<ArrayBuffer>): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** The recording's fingerprint, identical to `meeting_storage.manifest_hash`:
 *  sha256 over the chunk digests joined by newlines. A hash of hashes because
 *  `crypto.subtle` cannot hash incrementally, and three hours in one buffer is
 *  ~65 MB on a phone. */
export async function manifestHash(chunkHashes: string[]): Promise<string> {
  return sha256Hex(new TextEncoder().encode(chunkHashes.join("\n")));
}

/** May the local copy go? Only on a confirmed, byte-for-byte match. */
export function confirmationMatches(
  local: { total_bytes: number; manifest_sha256: string },
  server: Pick<MeetingFinalizeOut, "confirmed" | "total_bytes" | "manifest_sha256">,
): boolean {
  return (
    server.confirmed === true &&
    server.total_bytes === local.total_bytes &&
    server.manifest_sha256 === local.manifest_sha256
  );
}

function classify(e: unknown): UploadPaused {
  if (isAxiosError(e)) {
    if (!e.response) {
      return new UploadPaused("offline", "No connection to the server. The recording is safe on this device.");
    }
    if (e.response.status === 401) {
      return new UploadPaused("signed-out", "Signed out. Sign in again and the upload continues.");
    }
    const detail = e.response.data?.detail;
    const message = typeof detail === "string" ? detail : detail?.message;
    return new UploadPaused("server", message || `The server answered ${e.response.status}.`);
  }
  return new UploadPaused("server", e instanceof Error ? e.message : "Upload failed.");
}

async function withRetry<T>(fn: () => Promise<T>, attempts = 3): Promise<T> {
  let last: unknown;
  for (let i = 0; i < attempts; i++) {
    try {
      return await fn();
    } catch (e) {
      last = e;
      // Only a network hiccup is worth an immediate retry. A 4xx says
      // something definite, and a 401 is the session — retrying is noise.
      if (!isAxiosError(e) || e.response) throw e;
      await new Promise((r) => setTimeout(r, 1000 * 2 ** i));
    }
  }
  throw last;
}

/** One upload per recording at a time. The Finish dialog and the background
 *  drain (every minute, and on `online`) can both reach for the same recording;
 *  the second caller joins the first instead of racing it to the finalize. */
const inFlight = new Map<string, Promise<{ serverId: number }>>();

export function uploadRecording(
  publicId: string,
  onProgress: (p: UploadProgress) => void = () => {},
): Promise<{ serverId: number }> {
  const running = inFlight.get(publicId);
  if (running) return running;
  const attempt = uploadOnce(publicId, onProgress).finally(() => inFlight.delete(publicId));
  inFlight.set(publicId, attempt);
  return attempt;
}

async function uploadOnce(
  publicId: string,
  onProgress: (p: UploadProgress) => void,
): Promise<{ serverId: number }> {
  let meta = await getMeta(publicId);
  if (!meta) throw new UploadPaused("server", "This recording is no longer on this device.");
  if (meta.state !== "finished") {
    throw new UploadPaused("server", "This recording is still running.");
  }
  try {
    const chunks = await getChunks(publicId);
    const total = chunks.length;
    const totalBytes = chunks.reduce((sum, c) => sum + c.size, 0);
    const manifest = await manifestHash(chunks.map((c) => c.sha256));
    const contiguous = chunks.every((c, i) => c.seq === i);
    if (!total || !contiguous) {
      throw new UploadPaused("server", "The local recording is incomplete and cannot be uploaded.");
    }

    // 1. The row. Idempotent: a lost answer is simply asked for again.
    if (meta.server_id === undefined) {
      onProgress({ phase: "creating", sent: 0, total });
      const { data } = await withRetry(() =>
        api.post<{ id: number }>("/meetings", {
          public_id: meta!.public_id,
          target_type: meta!.target_type,
          target_id: meta!.target_id,
          title: meta!.title,
          participants: meta!.participants,
          consent_confirmed: true,
          consent_confirmed_at: meta!.consent_confirmed_at,
          started_at: meta!.started_at,
          mime_type: meta!.mime_type,
          language: meta!.language ?? "en",
          private: meta!.private_minutes ?? false,
          expected_speakers: meta!.expected_speakers ?? null,
          // INTERVIEW-1. A meta written before it has neither: an ordinary
          // recording, and the server accepts it without a sentence.
          interview: meta!.interview ?? false,
          consent_text: meta!.consent_text ?? null,
        }),
      );
      meta = { ...meta, server_id: data.id };
      await putMeta(meta);
    }
    const serverId = meta.server_id as number;

    // 2. What does the server already hold?
    const { data: status } = await withRetry(() =>
      api.get<MeetingUploadStatus>(`/meetings/${serverId}/upload`),
    );
    const local = { total_bytes: totalBytes, manifest_sha256: manifest };
    if (status.confirmed) {
      if (
        confirmationMatches(local, {
          confirmed: true,
          total_bytes: status.total_bytes ?? -1,
          manifest_sha256: status.manifest_sha256 ?? "",
        })
      ) {
        await deleteRecording(publicId);
        onProgress({ phase: "done", sent: total, total });
        return { serverId };
      }
      throw new UploadPaused("server", "The server holds different audio for this recording. Nothing was deleted.");
    }

    // 3. Send what is missing. Twice at most: the finalize answer names gaps.
    let held = new Set(status.received);
    for (let round = 0; round < 2; round++) {
      let sent = held.size;
      onProgress({ phase: "sending", sent, total });
      for (const chunk of chunks) {
        if (held.has(chunk.seq)) continue;
        await withRetry(() =>
          api.put(`/meetings/${serverId}/chunks/${chunk.seq}`, chunk.data, {
            params: { segment: chunk.segment },
            headers: {
              "Content-Type": "application/octet-stream",
              "X-Chunk-Sha256": chunk.sha256,
            },
          }),
        );
        sent += 1;
        onProgress({ phase: "sending", sent, total });
      }

      // 4. Assemble, verify, confirm.
      onProgress({ phase: "verifying", sent: total, total });
      try {
        const { data: confirmation } = await withRetry(() =>
          api.post<MeetingFinalizeOut>(`/meetings/${serverId}/finalize`, {
            chunk_count: total,
            total_bytes: totalBytes,
            manifest_sha256: manifest,
            ended_at: meta!.ended_at,
            client_duration_seconds: Math.round(meta!.duration_seconds),
            gaps: meta!.gaps,
          }),
        );
        if (!confirmationMatches(local, confirmation)) {
          throw new UploadPaused("server", "The server's copy does not match this device's. Nothing was deleted.");
        }
        // 5. The one place the local copy goes.
        await deleteRecording(publicId);
        onProgress({ phase: "done", sent: total, total });
        return { serverId };
      } catch (e) {
        const missing: number[] | undefined =
          isAxiosError(e) && e.response?.status === 409 ? e.response.data?.detail?.missing : undefined;
        if (round === 0 && missing && missing.length) {
          held = new Set(chunks.map((c) => c.seq).filter((s) => !missing.includes(s)));
          continue;
        }
        throw e;
      }
    }
    throw new UploadPaused("server", "The upload did not complete.");
  } catch (e) {
    if (e instanceof UploadPaused) throw e;
    throw classify(e);
  }
}

/** Local recordings of this user that wait for an upload, oldest first. */
export function pendingUploads(metas: RecordingMeta[], userId: number): RecordingMeta[] {
  return metas
    .filter((m) => m.user_id === userId && m.state === "finished")
    .sort((a, b) => a.started_at.localeCompare(b.started_at));
}

/** Recordings that were running when the page died. "Running" in another tab
 *  is told apart by the heartbeat: the recorder saves a slice every 15 s. */
export function abandonedRecordings(
  metas: RecordingMeta[],
  userId: number,
  activePublicId: string | null,
  now: number = Date.now(),
): RecordingMeta[] {
  return metas.filter(
    (m) =>
      m.user_id === userId &&
      m.state === "recording" &&
      // Nothing saved means nothing to offer; such a meta is a start that failed.
      m.chunk_count > 0 &&
      m.public_id !== activePublicId &&
      now - Date.parse(m.last_saved_at) > STALE_AFTER_MS,
  );
}

/** Three missed slices: the recorder of that meta is not running anywhere. */
export const STALE_AFTER_MS = 60_000;
