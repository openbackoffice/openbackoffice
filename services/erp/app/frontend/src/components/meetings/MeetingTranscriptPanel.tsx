import { useMemo, useState } from "react";
import { api } from "@/lib/api";
import type { MeetingDetail } from "@/lib/types";
import { useToast } from "@/components/Toast";
import { Badge, Button, Input, ScrollArea, Select, cx } from "@/components/ui";
import { AudioPlayers, type MeetingAudio } from "@/components/meetings/MeetingAudio";
import { formatClock, MAX_SPEAKERS, speakersFromNames } from "@/components/meetings/meetingFormat";
import { appLocale } from "@/lib/regional";
import {
  firstWords,
  lineIsOffRecord,
  parseTranscript,
  rangeFromLines,
  speakerColour,
  speakerLabel,
  type OffRecordSpan,
} from "@/components/meetings/meetingTranscript";

/** The transcript tab (MEET-2): who said what, and a click on a time plays from there. */
export default function MeetingTranscriptPanel({
  meeting,
  audio,
  canManage,
  onChanged,
}: {
  meeting: MeetingDetail;
  audio: MeetingAudio;
  canManage: boolean;
  onChanged: (detail: MeetingDetail) => void;
}) {
  const toast = useToast();
  const labelled = !!meeting.speaker_count;
  const items = useMemo(() => parseTranscript(meeting.transcript ?? "", labelled), [meeting.transcript, labelled]);
  const names = meeting.speaker_names;
  const ranges = meeting.off_record ?? [];
  /** INTERVIEW-1: marking a stretch takes two clicks, first line then last. */
  const [selecting, setSelecting] = useState(false);
  const [anchor, setAnchor] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const canMark = meeting.is_interview && canManage;

  async function saveRanges(next: OffRecordSpan[]) {
    setSaving(true);
    try {
      const { data } = await api.put<MeetingDetail>(`/meetings/${meeting.id}/off-record`, {
        ranges: next.map((r) => ({ start_seconds: r.start_seconds, end_seconds: r.end_seconds })),
      });
      onChanged(data);
      toast(
        meeting.article_item_id
          ? "Saved. The article was written before this change; write it again before it goes out."
          : "Saved.",
      );
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not save the parts off the record.", "error");
    } finally {
      setSaving(false);
    }
  }

  function pick(index: number) {
    if (!selecting) return;
    if (anchor === null) {
      setAnchor(index);
      return;
    }
    const range = rangeFromLines(items, anchor, index, meeting.duration_seconds);
    setAnchor(null);
    setSelecting(false);
    if (range) void saveRanges([...ranges, range]);
  }

  if (!meeting.transcript) return <p className="text-sm text-gray-500">No transcript yet.</p>;

  return (
    <div className="space-y-3">
      {meeting.has_audio && <AudioPlayers meeting={meeting} audio={audio} compact />}
      {meeting.speaker_note && <p className="text-xs text-gray-500">{meeting.speaker_note}</p>}
      {labelled && canManage && (
        <SpeakerNames meeting={meeting} items={items} audio={audio} onChanged={onChanged} />
      )}
      {canManage && meeting.status === "done" && meeting.has_audio && !meeting.article_item_id && (
        <SeparateAgain key={meeting.speaker_count ?? 0} meeting={meeting} onChanged={onChanged} />
      )}
      {meeting.is_interview && (canMark || ranges.length > 0) && (
        <div className="space-y-2 rounded-lg border border-border bg-card p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm font-medium text-gray-900">Off the record</p>
            {canMark && (
              <Button
                size="sm"
                variant={selecting ? "primary" : "secondary"}
                disabled={saving}
                onClick={() => {
                  setSelecting((s) => !s);
                  setAnchor(null);
                }}
              >
                {selecting ? "Cancel marking" : "Mark a part off the record"}
              </Button>
            )}
          </div>
          <p className="text-xs text-gray-500">
            {selecting
              ? anchor === null
                ? "Click the first line of the part, then the last one."
                : "Now click the last line of the part."
              : "These parts never reach the article model and never an export. The internal minutes are not changed."}
          </p>
          {ranges.length > 0 && (
            <ul className="space-y-1 text-sm text-gray-700">
              {ranges.map((r) => (
                <li key={r.id} className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    <span className="font-mono text-xs">
                      {formatClock(r.start_seconds)} to {formatClock(r.end_seconds)}
                    </span>
                    <span className="text-xs text-gray-500">
                      {" "}
                      · marked by {r.by_name}, {new Date(`${r.at}Z`).toLocaleString(appLocale())}
                    </span>
                  </span>
                  {canMark && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={saving}
                      onClick={() => void saveRanges(ranges.filter((x) => x.id !== r.id))}
                    >
                      Remove
                    </Button>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <ScrollArea max="lg" className="rounded-lg border border-border bg-card-raised p-3 text-sm text-gray-700">
        <ol className="space-y-1">
          {items.map((it, i) => {
            if (it.kind === "resumed") {
              return (
                <li key={i} className="py-1 text-xs text-gray-500">
                  Recording resumed
                </li>
              );
            }
            const prev = items[i - 1];
            const newSpeaker = it.speaker !== null && !(prev?.kind === "line" && prev.speaker === it.speaker);
            const off = lineIsOffRecord(items, i, ranges);
            const offStarts = off && !lineIsOffRecord(items, i - 1, ranges);
            return (
              <li
                key={i}
                className={cx(
                  newSpeaker && i > 0 && "pt-2",
                  off && "text-gray-400",
                  selecting && "cursor-pointer rounded hover:bg-card",
                  anchor === i && "bg-card ring-1 ring-accent-500",
                )}
                onClick={selecting ? () => pick(i) : undefined}
              >
                {offStarts && (
                  <Badge tone="neutral" className="mb-1">
                    Off the record
                  </Badge>
                )}
                {newSpeaker && it.speaker !== null && (
                  <div className="flex items-center gap-2 text-xs font-medium text-gray-900">
                    <span
                      aria-hidden
                      className="inline-block h-2 w-2 rounded-full"
                      style={{ backgroundColor: speakerColour(it.speaker) }}
                    />
                    {speakerLabel(it.speaker, names)}
                  </div>
                )}
                <div className="flex items-baseline gap-2">
                  {meeting.has_audio ? (
                    <button
                      type="button"
                      onClick={() => audio.jump(it.start)}
                      title="Play from here"
                      className="shrink-0 font-mono text-xs text-gray-500 underline-offset-2 hover:text-gray-900 hover:underline max-md:min-h-[44px] max-md:min-w-[44px]"
                    >
                      {formatClock(it.start)}
                    </button>
                  ) : (
                    <span className="shrink-0 font-mono text-xs text-gray-500">{formatClock(it.start)}</span>
                  )}
                  <span>{it.text}</span>
                </div>
              </li>
            );
          })}
        </ol>
      </ScrollArea>
    </div>
  );
}

function SpeakerNames({
  meeting,
  items,
  audio,
  onChanged,
}: {
  meeting: MeetingDetail;
  items: ReturnType<typeof parseTranscript>;
  audio: MeetingAudio;
  onChanged: (detail: MeetingDetail) => void;
}) {
  const toast = useToast();
  const count = meeting.speaker_count ?? 0;
  const [draft, setDraft] = useState<Record<string, string>>(() => ({ ...meeting.speaker_names }));
  const [busy, setBusy] = useState(false);
  const first = useMemo(() => firstWords(items), [items]);
  const dirty = Array.from({ length: count }, (_, i) => String(i + 1)).some(
    (k) => (draft[k] ?? "").trim() !== (meeting.speaker_names[k] ?? ""),
  );

  async function save() {
    setBusy(true);
    try {
      const { data } = await api.patch<MeetingDetail>(`/meetings/${meeting.id}`, { speaker_names: draft });
      onChanged(data);
      setDraft({ ...data.speaker_names });
      toast("Names saved.");
    } catch {
      toast("Could not save the names.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function rewrite() {
    setBusy(true);
    try {
      const { data } = await api.post<MeetingDetail>(`/meetings/${meeting.id}/rewrite`);
      onChanged(data);
      toast("The minutes are being written again with these names.");
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(detail ?? "Could not rewrite the minutes.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="rounded-lg border border-border bg-card p-3" open={Object.keys(meeting.speaker_names).length === 0}>
      <summary className="cursor-pointer text-sm font-medium text-gray-900">
        {count === 1 ? "1 voice found" : `${count} voices found`}, told apart automatically. Name them
      </summary>
      <p className="mt-2 text-xs text-gray-500">
        The voices were separated by a model and can be mixed up, especially in short remarks. Names go into the
        minutes when you rewrite them.
      </p>
      <div className="mt-3 grid gap-3 sm:grid-cols-2">
        {Array.from({ length: count }, (_, i) => i + 1).map((n) => {
          const sample = first.get(n);
          return (
            // Not `Field`: its label and hint are plain strings, and these carry
            // the speaker's colour dot and a "play from here" link.
            <div key={n} className="space-y-1.5">
              <label htmlFor={`speaker-${n}`} className="flex items-center gap-2 text-xs font-medium text-gray-500">
                <span aria-hidden className="inline-block h-2 w-2 rounded-full" style={{ backgroundColor: speakerColour(n) }} />
                Speaker {n}
              </label>
              <Input
                id={`speaker-${n}`}
                value={draft[String(n)] ?? ""}
                maxLength={60}
                placeholder="Name"
                onChange={(e) => setDraft({ ...draft, [String(n)]: e.target.value })}
              />
              {sample && (
                <button
                  type="button"
                  className="block text-left text-xs text-gray-500 underline-offset-2 hover:text-gray-900 hover:underline max-md:min-h-[44px]"
                  onClick={() => audio.jump(sample.start)}
                  title="Play from here"
                >
                  {formatClock(sample.start)} “{sample.text.length > 70 ? `${sample.text.slice(0, 70)}…` : sample.text}”
                </button>
              )}
            </div>
          );
        })}
      </div>
      <div className="mt-3 flex flex-wrap justify-end gap-2">
        {meeting.status === "done" && !dirty && Object.keys(meeting.speaker_names).length > 0 && (
          <Button size="sm" disabled={busy || dirty} onClick={rewrite}>
            Rewrite minutes with these names
          </Button>
        )}
        <Button size="sm" variant="primary" disabled={busy || !dirty} onClick={save}>
          Save names
        </Button>
      </div>
    </details>
  );
}

/** MEET-3: the count was wrong (usually: left on Automatic, and a quiet voice
 *  was folded into a louder one). Only the separation runs again, on the
 *  stored audio; the words stay, the names are cleared because the numbers
 *  then belong to other voices. Hidden once an interview article exists: its
 *  quotes are attributed by speaker number, and the server refuses it too. */
function SeparateAgain({
  meeting,
  onChanged,
}: {
  meeting: MeetingDetail;
  onChanged: (detail: MeetingDetail) => void;
}) {
  const toast = useToast();
  const suggested =
    speakersFromNames(meeting.participants) ??
    meeting.expected_speakers ??
    Math.min((meeting.speaker_count ?? 1) + 1, MAX_SPEAKERS);
  const [count, setCount] = useState(suggested);
  const [busy, setBusy] = useState(false);
  const until = meeting.audio_delete_after
    ? new Date(`${meeting.audio_delete_after}Z`).toLocaleDateString(appLocale())
    : null;

  async function run() {
    setBusy(true);
    try {
      const { data } = await api.post<MeetingDetail>(`/meetings/${meeting.id}/separate-voices`, { count });
      onChanged(data);
      toast("The voices are being separated again. Name them when that is done, then rewrite the minutes.");
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(typeof detail === "string" ? detail : "Could not separate the voices again.", "error");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-wrap items-end gap-3 rounded-lg border border-border bg-card p-3">
      <div className="min-w-0 flex-1 basis-60">
        <p className="text-sm font-medium text-gray-900">Wrong number of voices?</p>
        <p className="text-xs text-gray-500">
          Separate them again with the number of people who spoke. Takes a few minutes; the words stay, the names are
          cleared.{until ? ` Possible until ${until}, while the audio is on the server.` : ""}
        </p>
      </div>
      <div className="flex items-center gap-2">
        <Select
          fluid
          aria-label="How many people spoke"
          value={count}
          onChange={(e) => setCount(Number(e.target.value))}
          className="w-20"
        >
          {Array.from({ length: MAX_SPEAKERS }, (_, i) => i + 1).map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </Select>
        <Button size="sm" disabled={busy} onClick={run}>
          Separate voices again
        </Button>
      </div>
    </div>
  );
}
