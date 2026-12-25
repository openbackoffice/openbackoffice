/**
 * The recorder's local buffer: IndexedDB, nothing else (MEET-1).
 *
 * Harte Regel from the session prompt: "Die Aufnahme hängt an nichts ausser dem
 * Mikrofon." Every 30-second slice lands HERE the moment MediaRecorder hands it
 * over — before any upload, before any network exists. A crash, a reload or an
 * empty battery loses at most the slice that was still being recorded.
 *
 * Two object stores:
 *   recordings  key public_id   → RecordingMeta
 *   chunks      key [public_id, seq] → StoredChunk (the Blob and its sha256)
 *
 * The local copy is deleted ONLY by `deleteRecording`, and the only caller that
 * does so after an upload is `meetingUpload.ts`, after the server confirmed the
 * assembled audio with the same manifest hash and byte count.
 */

export type LocalState = "recording" | "finished";

export interface RecordingGap {
  at_seconds: number;
  duration_seconds: number;
  kind: "hidden" | "restart";
}

export interface RecordingMeta {
  public_id: string;
  /** The server's id once the row exists. Absent until the first upload. */
  server_id?: number;
  user_id: number;
  target_type: "person" | "company";
  target_id: number;
  target_label: string;
  title: string;
  participants: string;
  consent_confirmed_at: string;
  started_at: string;
  ended_at?: string;
  mime_type: string;
  /** Feedback B. Absent on a meta written before it existed: English. */
  language?: "en" | "de" | "mixed";
  /** Sensitive: minutes from the private (TEE) model. Absent = no. */
  private_minutes?: boolean;
  /** MEET-2: how many people will speak. Absent or null = counted automatically. */
  expected_speakers?: number | null;
  /** INTERVIEW-1: ticked at the start. Absent = an ordinary recording. */
  interview?: boolean;
  /** INTERVIEW-1: the exact consent sentence shown when the box was ticked. */
  consent_text?: string;
  state: LocalState;
  /** Highest seq written + 1. */
  chunk_count: number;
  total_bytes: number;
  /** Seconds of recording time measured by the page (wall clock minus pauses). */
  duration_seconds: number;
  gaps: RecordingGap[];
  /** Last time a chunk was saved: tells a crashed recording from a live one. */
  last_saved_at: string;
}

export interface StoredChunk {
  public_id: string;
  seq: number;
  segment: number;
  /** Bytes, not a Blob: WebKit has a history of losing Blobs stored in
   *  IndexedDB, and an ArrayBuffer is what the hash needs anyway. */
  data: ArrayBuffer;
  sha256: string;
  size: number;
}

const DB_NAME = "bf2-meetings";
const DB_VERSION = 1;

let dbPromise: Promise<IDBDatabase> | null = null;

function openDb(): Promise<IDBDatabase> {
  if (dbPromise) return dbPromise;
  dbPromise = new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, DB_VERSION);
    request.onupgradeneeded = () => {
      const db = request.result;
      if (!db.objectStoreNames.contains("recordings")) {
        db.createObjectStore("recordings", { keyPath: "public_id" });
      }
      if (!db.objectStoreNames.contains("chunks")) {
        db.createObjectStore("chunks", { keyPath: ["public_id", "seq"] });
      }
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => {
      dbPromise = null;
      reject(request.error);
    };
  });
  return dbPromise;
}

function done(tx: IDBTransaction): Promise<void> {
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
    tx.onabort = () => reject(tx.error);
  });
}

function result<T>(request: IDBRequest<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

export async function putMeta(meta: RecordingMeta): Promise<void> {
  const db = await openDb();
  const tx = db.transaction("recordings", "readwrite");
  tx.objectStore("recordings").put(meta);
  await done(tx);
}

export async function getMeta(publicId: string): Promise<RecordingMeta | undefined> {
  const db = await openDb();
  return result(db.transaction("recordings").objectStore("recordings").get(publicId));
}

export async function listMetas(): Promise<RecordingMeta[]> {
  const db = await openDb();
  return result(db.transaction("recordings").objectStore("recordings").getAll());
}

/** One slice and the meta that counts it, in ONE transaction: a crash between
 *  the two cannot leave a chunk the meta does not know about, or the reverse. */
export async function putChunkWithMeta(chunk: StoredChunk, meta: RecordingMeta): Promise<void> {
  const db = await openDb();
  const tx = db.transaction(["chunks", "recordings"], "readwrite");
  tx.objectStore("chunks").put(chunk);
  tx.objectStore("recordings").put(meta);
  await done(tx);
}

export async function getChunks(publicId: string): Promise<StoredChunk[]> {
  const db = await openDb();
  const range = IDBKeyRange.bound([publicId, 0], [publicId, Number.MAX_SAFE_INTEGER]);
  const rows = await result(db.transaction("chunks").objectStore("chunks").getAll(range));
  return (rows as StoredChunk[]).sort((a, b) => a.seq - b.seq);
}

export async function deleteRecording(publicId: string): Promise<void> {
  const db = await openDb();
  const tx = db.transaction(["chunks", "recordings"], "readwrite");
  tx.objectStore("chunks").delete(
    IDBKeyRange.bound([publicId, 0], [publicId, Number.MAX_SAFE_INTEGER]),
  );
  tx.objectStore("recordings").delete(publicId);
  await done(tx);
}

/** Ask the browser not to evict our data under storage pressure. Best effort:
 *  Safari answers false and keeps it anyway as long as the site is used. */
export async function requestPersistentStorage(): Promise<boolean> {
  try {
    return (await navigator.storage?.persist?.()) ?? false;
  } catch {
    return false;
  }
}
