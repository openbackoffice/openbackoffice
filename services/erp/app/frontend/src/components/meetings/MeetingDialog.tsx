import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Interview, InterviewForm, InterviewTarget, Meeting, MeetingDetail, MeetingStatus } from "@/lib/types";
import { useNavigate } from "react-router-dom";
import Markdown from "@/components/Markdown";
import { useToast } from "@/components/Toast";
import { useAuth } from "@/contexts/AuthContext";
import { Badge, Button, Field, Modal, ScrollArea, Segmented, Select, Textarea } from "@/components/ui";
import { AudioPlayers, useMeetingAudio } from "@/components/meetings/MeetingAudio";
import MeetingTranscriptPanel from "@/components/meetings/MeetingTranscriptPanel";
import { appLocale } from "@/lib/regional";
import { formatClock, formatDuration } from "@/components/meetings/meetingFormat";

/** What a status means to the person looking at it (MEET-1). */
export const STATUS_LABEL: Record<MeetingStatus, string> = {
  recorded: "Waiting for upload",
  uploading: "Uploading",
  transcribing: "Transcribing",
  analysing: "Writing minutes",
  separating: "Separating voices",
  done: "Minutes ready",
  failed: "Failed",
};

export function statusTone(status: MeetingStatus): "neutral" | "info" | "success" | "danger" {
  if (status === "done") return "success";
  if (status === "failed") return "danger";
  if (status === "transcribing" || status === "analysing" || status === "separating") return "info";
  return "neutral";
}

export function meetingTitle(m: Pick<Meeting, "title" | "started_at" | "created_at">): string {
  if (m.title) return m.title;
  const when = new Date(m.started_at ?? m.created_at).toLocaleDateString(appLocale());
  return `Meeting, ${when}`;
}

type Tab = "minutes" | "transcript" | "audio";

const LANGUAGE_LABEL: Record<Meeting["language"], string> = {
  en: "English",
  de: "German",
  mixed: "Mixed languages",
};

export default function MeetingDialog({ meetingId, onClose }: { meetingId: number; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const { can } = useAuth();
  const canManage = can("contacts", "manage");
  const [tab, setTab] = useState<Tab>("minutes");
  const [editing, setEditing] = useState(false);
  const [participants, setParticipants] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [busy, setBusy] = useState(false);
  const [creating, setCreating] = useState(false);
  const navigate = useNavigate();

  const key = ["meeting", meetingId];
  const { data: m, isLoading, isError } = useQuery<MeetingDetail>({
    queryKey: key,
    queryFn: () => api.get(`/meetings/${meetingId}`).then((r) => r.data),
    refetchInterval: (q) => {
      const s = q.state.data?.status;
      return s && s !== "done" && s !== "failed" ? 20_000 : false;
    },
  });

  const audio = useMeetingAudio(m);

  function refresh(detail?: MeetingDetail) {
    if (detail) qc.setQueryData(key, detail);
    if (m) void qc.invalidateQueries({ queryKey: ["meetings", m.target_type, m.target_id] });
  }

  async function saveParticipants() {
    setBusy(true);
    try {
      const { data } = await api.patch<MeetingDetail>(`/meetings/${meetingId}`, { participants });
      refresh(data);
      setEditing(false);
    } catch {
      toast("Could not save the participants.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function retry() {
    setBusy(true);
    try {
      const { data } = await api.post<MeetingDetail>(`/meetings/${meetingId}/retry`);
      refresh(data);
      toast("Queued again.");
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(detail ?? "Could not retry.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    try {
      await api.delete(`/meetings/${meetingId}`);
      if (m) void qc.invalidateQueries({ queryKey: ["meetings", m.target_type, m.target_id] });
      toast("Meeting deleted, with its audio, transcript and minutes.");
      onClose();
    } catch {
      toast("Could not delete the meeting.", "error");
      setBusy(false);
    }
  }

  async function downloadMinutes() {
    const r = await api.get(`/meetings/${meetingId}/minutes.md`, { responseType: "blob" });
    const url = URL.createObjectURL(r.data as Blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `minutes-${meetingId}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <Modal title={m ? meetingTitle(m) : "Meeting"} onClose={onClose} wide>
      {isLoading ? (
        <p className="text-sm text-gray-400">Loading…</p>
      ) : isError || !m ? (
        <p className="text-sm text-red-700">This meeting could not be loaded.</p>
      ) : (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2 text-xs text-gray-500">
            <Badge tone={statusTone(m.status)}>{STATUS_LABEL[m.status]}</Badge>
            {m.private && (
              <Badge tone="accent" title="Minutes from the private model in a hardware enclave">
                Private model
              </Badge>
            )}
            {m.is_interview && <Badge tone="info">Interview</Badge>}
            <span>{LANGUAGE_LABEL[m.language]}</span>
            <span aria-hidden>·</span>
            {m.in_progress && <span>working on it now</span>}
            <span>{formatDuration(m.duration_seconds)}</span>
            <span aria-hidden>·</span>
            <span>Recorded by {m.recorded_by_name}</span>
            <span aria-hidden>·</span>
            <span title={new Date(m.consent_confirmed_at).toLocaleString(appLocale())}>
              Consent confirmed by {m.consent_by_name}
            </span>
          </div>

          {m.is_interview && m.consent_text && (
            <p className="rounded-lg border border-border bg-card-raised p-3 text-xs text-gray-600">
              <span className="font-medium text-gray-900">Consent as shown: </span>“{m.consent_text}”
            </p>
          )}
          {m.audio_held_for_article && m.audio_delete_after && (
            <p className="text-xs text-gray-500">
              The audio is kept for the interview article until it is published, at the latest until{" "}
              {new Date(`${m.audio_delete_after}Z`).toLocaleDateString(appLocale())}. It is not in the backup.
            </p>
          )}

          {m.status === "failed" && m.failure_reason && (
            <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">{m.failure_reason}</p>
          )}
          {(m.status === "transcribing" || m.status === "analysing" || m.status === "separating") && (
            <p className="text-sm text-gray-600">{progressText(m)}</p>
          )}

          <div>
            {editing ? (
              <div className="space-y-2">
                <Field label="Participants">
                  <Textarea rows={2} value={participants} onChange={(e) => setParticipants(e.target.value)} className="resize-none" />
                </Field>
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="ghost" onClick={() => setEditing(false)}>
                    Cancel
                  </Button>
                  <Button size="sm" variant="primary" disabled={busy} onClick={saveParticipants}>
                    Save
                  </Button>
                </div>
              </div>
            ) : (
              <div className="flex items-start justify-between gap-2 text-sm text-gray-700">
                <span>
                  <span className="text-gray-500">Participants: </span>
                  {m.participants || "not entered"}
                </span>
                {canManage && (
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      setParticipants(m.participants);
                      setEditing(true);
                    }}
                  >
                    Edit
                  </Button>
                )}
              </div>
            )}
          </div>

          <Segmented<Tab>
            value={tab}
            onChange={setTab}
            options={[
              { value: "minutes", label: "Minutes" },
              { value: "transcript", label: "Transcript" },
              { value: "audio", label: "Audio" },
            ]}
          />

          {tab === "minutes" &&
            (m.minutes_md ? (
              <ScrollArea max="lg" className="rounded-lg border border-border bg-card-raised p-3 text-sm">
                <Markdown>{stripFrontMatter(m.minutes_md)}</Markdown>
              </ScrollArea>
            ) : (
              <p className="text-sm text-gray-500">No minutes yet.</p>
            ))}
          {tab === "transcript" && (
            <MeetingTranscriptPanel meeting={m} audio={audio} canManage={canManage} onChanged={refresh} />
          )}
          {tab === "audio" && <AudioPlayers meeting={m} audio={audio} />}

          {m.gaps.length > 0 && (
            <p className="text-xs text-gray-500">
              Possible gaps:{" "}
              {m.gaps
                .map((g) => `${formatClock(g.at_seconds)} (${g.kind === "hidden" ? `screen off ${Math.round(g.duration_seconds)} s` : "recorder restarted"})`)
                .join(", ")}
            </p>
          )}
          <p className="text-xs text-gray-500">
            {[
              m.stt_model && `Transcribed with ${m.stt_model}${m.stt_seconds ? ` in ${formatDuration(m.stt_seconds)}` : ""}`,
              m.speaker_count && `voices told apart${m.diarization_seconds ? ` in ${shortSeconds(m.diarization_seconds)}` : ""}`,
              m.minutes_model && `minutes by ${m.minutes_model}${m.analysis_seconds ? ` in ${m.analysis_seconds} s` : ""}`,
            ]
              .filter(Boolean)
              .join(", ")}
          </p>

          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-3">
            {canManage &&
              (confirmDelete ? (
                <Button size="sm" variant="danger" disabled={busy} onClick={remove}>
                  Delete audio, transcript and minutes
                </Button>
              ) : (
                <Button size="sm" variant="danger-ghost" onClick={() => setConfirmDelete(true)}>
                  Delete…
                </Button>
              ))}
            {canManage && m.status === "failed" && (
              <Button size="sm" disabled={busy} onClick={retry}>
                Retry
              </Button>
            )}
            {m.minutes_md && (
              <Button size="sm" onClick={downloadMinutes}>
                Download .md
              </Button>
            )}
            {/* INTERVIEW-1, Baustein J: both rights, and the server checks
                them again — a hidden button is not a permission. */}
            {m.is_interview && m.transcript && can("contacts", "view") && can("marketing", "manage") &&
              (m.article_item_id ? (
                <Button size="sm" variant="primary" onClick={() => navigate(`/marketing/content/compose?id=${m.article_item_id}`)}>
                  Open the article
                </Button>
              ) : (
                <Button size="sm" variant="primary" onClick={() => setCreating(true)}>
                  Create article from interview
                </Button>
              ))}
          </div>
          {creating && (
            <CreateArticleDialog
              meeting={m}
              onClose={() => setCreating(false)}
              onCreated={(itemId) => {
                void qc.invalidateQueries({ queryKey: key });
                navigate(`/marketing/content/compose?id=${itemId}`);
              }}
            />
          )}
        </div>
      )}
    </Modal>
  );
}

/** "Create article from interview": who is the interviewee, which form, where to. */
function CreateArticleDialog({
  meeting,
  onClose,
  onCreated,
}: {
  meeting: MeetingDetail;
  onClose: () => void;
  onCreated: (itemId: number) => void;
}) {
  const toast = useToast();
  const named = Array.from({ length: meeting.speaker_count ?? 0 }, (_, i) => i + 1).filter(
    (n) => (meeting.speaker_names[String(n)] ?? "").trim(),
  );
  const [speaker, setSpeaker] = useState<number | null>(named.length === 2 ? named[1] : named[0] ?? null);
  const [form, setForm] = useState<InterviewForm>("portrait");
  const [target, setTarget] = useState<InterviewTarget>("blog");
  const [busy, setBusy] = useState(false);

  async function create() {
    if (speaker === null) return;
    setBusy(true);
    try {
      const { data } = await api.post<Interview>("/content/interviews", {
        recording_id: meeting.id,
        interviewee_speaker: speaker,
        form,
        target,
      });
      onCreated(data.item_id);
    } catch (e: unknown) {
      const detail = (e as { response?: { data?: { detail?: string } } }).response?.data?.detail;
      toast(typeof detail === "string" ? detail : "The article could not be created.", "error");
      setBusy(false);
    }
  }

  return (
    <Modal
      title="Create article from interview"
      onClose={onClose}
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" disabled={busy || speaker === null} onClick={create}>
            {busy ? "Creating…" : "Create the article"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {named.length === 0 ? (
          <p className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">
            Name the voices in the Transcript tab first. Quotes appear under a real name, and “Speaker 2” is not one.
          </p>
        ) : (
          <Field label="Who was interviewed?" htmlFor="interviewee" hint="Their words are the quotes; the code checks each one against the transcript.">
            <Select id="interviewee" value={speaker ?? ""} onChange={(e) => setSpeaker(Number(e.target.value))}>
              {named.map((n) => (
                <option key={n} value={n}>
                  {meeting.speaker_names[String(n)]}
                </option>
              ))}
            </Select>
          </Field>
        )}
        <Field label="Form">
          <Segmented<InterviewForm>
            value={form}
            onChange={setForm}
            ariaLabel="Form"
            options={[
              { value: "portrait", label: "Portrait" },
              { value: "qa", label: "Q&A" },
            ]}
          />
        </Field>
        <Field label="Where it goes" hint="You can change this on the article later.">
          <Segmented<InterviewTarget>
            value={target}
            onChange={setTarget}
            ariaLabel="Where it goes"
            options={[
              { value: "blog", label: "Blog" },
              { value: "magazine", label: "Magazine" },
            ]}
          />
        </Field>
        <p className="text-xs text-gray-500">
          The article is written from the transcript, without the parts marked off the record. Nothing is written yet:
          you start it in the composer.
        </p>
      </div>
    </Modal>
  );
}

function stripFrontMatter(md: string): string {
  return md.replace(/^---\n[\s\S]*?\n---\n/, "");
}

/** What the server is doing with it, with an honest time (MEET-2).
 *
 *  The step-0 promise of "about 20 minutes for two hours" did not hold on a
 *  real meeting (52 minutes of dense speech took 20). The server now says
 *  when the one it is working on should be ready; a queued one says so. */
function progressText(m: MeetingDetail): string {
  if (m.status === "analysing") return "The transcript is done; the minutes are being written.";
  if (m.status === "separating") {
    if (!m.in_progress) return "Queued: the voices are separated again as soon as the server is free.";
    const time = (iso: string) => new Date(iso).toLocaleTimeString(appLocale(), { hour: "2-digit", minute: "2-digit" });
    return m.estimated_ready_at
      ? `Separating the voices again, expected around ${time(m.estimated_ready_at)}. The words and the minutes stay as they are.`
      : "Separating the voices again. The words and the minutes stay as they are.";
  }
  if (!m.in_progress) return "Queued: the server transcribes one meeting at a time. This one starts within a minute, or after the one in progress.";
  if (m.estimated_ready_at && m.stage_started_at) {
    const time = (iso: string) => new Date(iso).toLocaleTimeString(appLocale(), { hour: "2-digit", minute: "2-digit" });
    return `Transcribing and telling the voices apart on the company server, since ${time(m.stage_started_at)}. Expected around ${time(m.estimated_ready_at)}.`;
  }
  return "Transcribing on the company server. This takes about half an hour per hour of meeting.";
}

function shortSeconds(seconds: number): string {
  return seconds < 60 ? `${seconds} s` : formatDuration(seconds);
}
