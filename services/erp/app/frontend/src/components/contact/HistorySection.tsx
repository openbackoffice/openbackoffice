import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { HistoryOut, Meeting, NoteEntry } from "@/lib/types";
import Markdown from "@/components/Markdown";
import OneDriveLinkField from "@/components/OneDriveLinkField";
import SuggestionInbox from "@/components/contact/SuggestionInbox";
import { Badge, Button, Card, CardBody, CardHeader, EmptyState, Field, Input, ScrollArea, Textarea } from "@/components/ui";
import { appLocale } from "@/lib/regional";
import { useAuth } from "@/contexts/AuthContext";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import MeetingDialog, { STATUS_LABEL, meetingTitle, statusTone } from "@/components/meetings/MeetingDialog";
import { useMeetingRecorder } from "@/components/meetings/MeetingRecorderProvider";
import { formatDuration } from "@/components/meetings/meetingFormat";
import { useToast } from "@/components/Toast";

// Shared History & Notes section for person + company detail pages.
// apiBase: "persons" | "companies"

export default function HistorySection({
  apiBase,
  targetId,
  targetLabel,
}: {
  apiBase: "persons" | "companies";
  targetId: number;
  /** The contact's name, for the recorder (MEET-1). */
  targetLabel: string;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const { can } = useAuth();
  const { assistantName } = useInstanceBranding();
  const { openRecorder, recording } = useMeetingRecorder();
  const targetType = apiBase === "persons" ? "person" : "company";
  const [searchParams, setSearchParams] = useSearchParams();
  // `?meeting=<id>` opens a meeting directly: the Telegram "Minutes ready"
  // link lands here.
  const openMeetingId = Number(searchParams.get("meeting")) || null;
  function openMeeting(id: number | null) {
    const next = new URLSearchParams(searchParams);
    if (id === null) next.delete("meeting");
    else next.set("meeting", String(id));
    setSearchParams(next, { replace: true });
  }
  const { data: meetings = [] } = useQuery<Meeting[]>({
    queryKey: ["meetings", targetType, targetId],
    queryFn: () =>
      api.get("/meetings", { params: { target_type: targetType, target_id: targetId } }).then((r) => r.data),
    // Poll only while something is on its way; a finished list is static.
    refetchInterval: (q) =>
      (q.state.data ?? []).some((m) => m.status !== "done" && m.status !== "failed") ? 30_000 : false,
  });
  const [noteText, setNoteText] = useState("");
  const [followUp, setFollowUp] = useState("");
  const [documentUrl, setDocumentUrl] = useState("");
  const [addingNote, setAddingNote] = useState(false);
  // The id of the note being edited, or null. One editor at a time: the form
  // below is the same one "Add note" opens, so two open at once would need two
  // copies of its state for no gain.
  const [editingId, setEditingId] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const historyKey = [`${apiBase}-history`, targetId];
  const { data, isLoading } = useQuery<HistoryOut>({
    queryKey: historyKey,
    queryFn: () => api.get(`/${apiBase}/${targetId}/history`).then((r) => r.data),
  });

  function resetForm() {
    setNoteText("");
    setFollowUp("");
    setDocumentUrl("");
    setAddingNote(false);
    setEditingId(null);
    setError(null);
  }

  function startEdit(entry: NoteEntry) {
    setEditingId(entry.id);
    setAddingNote(false);
    setNoteText(entry.content);
    setFollowUp(entry.follow_up_date ?? "");
    setDocumentUrl(entry.document_url ?? "");
    setError(null);
  }

  async function saveNote() {
    if (!noteText.trim()) return;
    setSaving(true);
    setError(null);
    const payload = {
      content: noteText.trim(),
      follow_up_date: followUp || null,
      document_url: documentUrl.trim() || null,
    };
    try {
      if (editingId !== null) {
        await api.put(`/${apiBase}/${targetId}/notes/${editingId}`, payload);
      } else {
        await api.post(`/${apiBase}/${targetId}/notes`, payload);
      }
      qc.invalidateQueries({ queryKey: historyKey });
      // A follow-up date is a real task (Session 10), and editing one moves,
      // creates or deletes it — refresh the feeds either way.
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["cockpit"] });
      resetForm();
    } catch {
      setError(editingId !== null ? "Could not update note." : "Could not save note.");
    } finally {
      setSaving(false);
    }
  }

  async function deleteNote(noteId: number) {
    await api.delete(`/${apiBase}/${targetId}/notes/${noteId}`);
    qc.invalidateQueries({ queryKey: historyKey });
    // Deleting a note also removes its open follow-up task.
    qc.invalidateQueries({ queryKey: ["tasks"] });
    qc.invalidateQueries({ queryKey: ["cockpit"] });
  }

  // CRM-FU-1: the tick completes the note's follow-up TASK (or reopens it);
  // the note itself stays. Same feeds to refresh as an edit, since the task
  // leaves or rejoins the dashboard and the task list.
  const [tickingId, setTickingId] = useState<number | null>(null);
  async function setFollowUpDone(noteId: number, done: boolean) {
    setTickingId(noteId);
    try {
      await api.put(`/${apiBase}/${targetId}/notes/${noteId}/follow-up`, { done });
      qc.invalidateQueries({ queryKey: historyKey });
      qc.invalidateQueries({ queryKey: ["tasks"] });
      qc.invalidateQueries({ queryKey: ["cockpit"] });
    } catch {
      toast(done ? "Could not mark the follow-up done." : "Could not reopen the follow-up.", "error");
    } finally {
      setTickingId(null);
    }
  }

  const entries = data?.entries ?? [];
  // MEET-1: meetings sit in the same timeline as the notes (the operator: "Eintrag
  // in der Historie"), newest first, without becoming notes themselves: a
  // note would be exported to the knowledge base, and MEET-1 has no KB export.
  type Row = { kind: "note"; at: string; note: NoteEntry } | { kind: "meeting"; at: string; meeting: Meeting };
  const rows: Row[] = [
    ...entries.map((note): Row => ({ kind: "note", at: note.created_at, note })),
    ...meetings.map((meeting): Row => ({ kind: "meeting", at: meeting.started_at ?? meeting.created_at, meeting })),
  ].sort((a, b) => b.at.localeCompare(a.at));

  return (
    <Card>
      <CardHeader
        title="History and notes"
        subtitle={historySubtitle(entries.length, meetings.length)}
        actions={
          !addingNote && editingId === null && (
            <div className="flex flex-wrap justify-end gap-2">
              {can("contacts", "manage") && (
                <Button
                  size="sm"
                  disabled={recording}
                  title={recording ? "A meeting is already being recorded." : undefined}
                  onClick={() => openRecorder({ type: targetType, id: targetId, label: targetLabel })}
                >
                  Record meeting
                </Button>
              )}
              <Button size="sm" onClick={() => setAddingNote(true)}>
                Add note
              </Button>
            </div>
          )
        }
      />
      <CardBody className="space-y-3">
        {/* Session 27 — anything the bot proposed for this contact sits above
            the notes, because accepting one turns it INTO a note directly
            below. Renders nothing when there is none. */}
        <SuggestionInbox
          targetType={apiBase === "persons" ? "person" : "company"}
          targetId={targetId}
          onAccepted={() => qc.invalidateQueries({ queryKey: historyKey })}
        />

        {(addingNote || editingId !== null) && (
          <div className="rounded-lg border border-border bg-card-raised p-3 space-y-3">
            <Textarea
              autoFocus
              value={noteText}
              onChange={(e) => setNoteText(e.target.value)}
              placeholder="Note (Markdown supported)…"
              rows={3}
              className="resize-none"
            />
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <Field
                label="Follow-up"
                hint={
                  editingId !== null
                    ? "Moves the task in the dashboard feed; clearing the date removes it."
                    : "Creates a task in the dashboard feed; completing it clears the date here."
                }
              >
                <Input type="date" value={followUp} onChange={(e) => setFollowUp(e.target.value)} />
              </Field>
              {/* One of the last two raw URL boxes in the app (23-C). Typing a
                  OneDrive link by hand does not work reliably — the web UI's
                  address is not the sharing URL — so the picker is the field
                  and pasting stays possible underneath. */}
              <Field label="Document link" hint="Pick from OneDrive, or paste any link; optional.">
                <OneDriveLinkField
                  value={documentUrl}
                  onChange={setDocumentUrl}
                  placeholder="https://…"
                />
              </Field>
            </div>
            {error && (
              <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded-lg px-3 py-2">{error}</p>
            )}
            <div className="flex items-center justify-end gap-2">
              <Button variant="ghost" onClick={resetForm}>
                Cancel
              </Button>
              <Button variant="primary" onClick={saveNote} disabled={saving || !noteText.trim()}>
                {saving ? "Saving…" : editingId !== null ? "Save changes" : "Save note"}
              </Button>
            </div>
          </div>
        )}

        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : rows.length === 0 ? (
          // No action here: "Add note" already sits in this card's header, and
          // a second identical button four lines below it is noise, not help.
          !addingNote && (
            <EmptyState
              compact
              title="No notes yet."
              hint="Calls, visits, meetings and decisions worth remembering go here."
            />
          )
        ) : (
          // D60: a long history scrolls inside its card rather than pushing the
          // financial and task cards below it out of reach.
          <ScrollArea max="lg" className="space-y-2 -mr-1 pr-1">
            {rows.map((row) => row.kind === "meeting" ? (
              <button
                key={`meeting-${row.meeting.id}`}
                type="button"
                onClick={() => openMeeting(row.meeting.id)}
                className="block w-full rounded-lg bg-card-raised px-3 py-2 text-left text-sm hover:bg-gray-100"
              >
                <div className="flex flex-wrap items-center gap-2 text-xs text-gray-400">
                  <span>{row.meeting.recorded_by_name}</span>
                  <span aria-hidden>·</span>
                  <span>{new Date(row.at).toLocaleDateString(appLocale())}</span>
                  <span aria-hidden>·</span>
                  <span>{formatDuration(row.meeting.duration_seconds)}</span>
                  <Badge tone={statusTone(row.meeting.status)}>{STATUS_LABEL[row.meeting.status]}</Badge>
                  {row.meeting.private && <Badge tone="accent">Private</Badge>}
                </div>
                <div className="mt-1 font-medium text-gray-800">🎙 {meetingTitle(row.meeting)}</div>
                {row.meeting.participants && (
                  <div className="text-xs text-gray-500">With {row.meeting.participants}</div>
                )}
              </button>
            ) : (
              renderNote(row.note)
            ))}
          </ScrollArea>
        )}
      </CardBody>
      {openMeetingId !== null && <MeetingDialog meetingId={openMeetingId} onClose={() => openMeeting(null)} />}
    </Card>
  );

  // A render function, not an inner component: an inner component would be a
  // new type on every render and remount each note.
  function renderNote(e: NoteEntry) {
    return (
              <div
                key={e.id}
                className={`bg-card-raised rounded-lg px-3 py-2 text-sm group ${
                  editingId === e.id ? "ring-1 ring-accent-500" : ""
                }`}
              >
                <div className="flex justify-between items-start gap-2">
                  <div className="flex gap-2 text-xs text-gray-400 flex-wrap">
                    <span>{e.author_name}</span>
                    <span aria-hidden>·</span>
                    <span>{new Date(e.created_at).toLocaleDateString(appLocale())}</span>
                    {e.follow_up_date && (
                      <>
                        <span aria-hidden>·</span>
                        <span className="text-amber-700">Follow-up: {formatDay(e.follow_up_date)}</span>
                      </>
                    )}
                    {/* CRM-FU-1: a done follow-up stays on its note (the operator:
                        "erledigte follow ups sollen ersichtlich bleiben"). */}
                    {e.follow_up_done_at && (
                      <>
                        <span aria-hidden>·</span>
                        <span className="text-emerald-700">
                          ✓ Follow-up{e.follow_up_done_due ? ` ${formatDay(e.follow_up_done_due)}` : ""} done{" "}
                          {new Date(e.follow_up_done_at).toLocaleDateString(appLocale())}
                        </span>
                      </>
                    )}
                    {/* Session 27 — two facts, never one summary: where the
                        TEXT came from and where the DECISION was made. Both
                        absent on a note somebody typed. */}
                    {e.proposed_via && (
                      <>
                        <span aria-hidden>·</span>
                        <span title={`Proposed by ${assistantName}, accepted by a person in the ERP`}>
                          Suggested by {assistantName}
                          {e.proposed_via === "bridge" ? " via Telegram" : ""}
                          {e.accepted_via === "web" ? ", accepted here" : ""}
                        </span>
                      </>
                    )}
                  </div>
                  {/* Opacity rather than conditional rendering, so the audit's
                      transient-control trap reads these as present but hidden
                      (22-B, trap 6) instead of as a control that vanishes. */}
                  <div className="flex items-center gap-2 flex-shrink-0 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
                    {/* CRM-FU-1: only where there is a follow-up to tick, and
                        only for someone who may write contacts (the server
                        says 403 otherwise). A second click reopens. */}
                    {(e.follow_up_date || e.follow_up_done_at) && can("contacts", "manage") && (
                      <button
                        // An OPEN follow-up (date set) is ticked done; a done
                        // one (no open date) is reopened.
                        onClick={() => setFollowUpDone(e.id, Boolean(e.follow_up_date))}
                        disabled={tickingId === e.id}
                        aria-label={e.follow_up_date ? "Mark follow-up done" : "Reopen follow-up"}
                        title={e.follow_up_date ? "Mark follow-up done" : "Reopen follow-up"}
                        aria-pressed={!e.follow_up_date}
                        className={`text-xs disabled:opacity-50 ${
                          e.follow_up_date
                            ? "text-gray-400 hover:text-emerald-700"
                            : "text-emerald-700 hover:text-gray-500"
                        }`}
                      >
                        ✓
                      </button>
                    )}
                    <button
                      onClick={() => startEdit(e)}
                      aria-label="Edit note"
                      title="Edit note"
                      className="text-xs text-gray-400 hover:text-accent-500"
                    >
                      ✎
                    </button>
                    <button
                      onClick={() => deleteNote(e.id)}
                      aria-label="Delete note"
                      title="Delete note"
                      className="text-xs text-gray-400 hover:text-red-600"
                    >
                      ✕
                    </button>
                  </div>
                </div>
                <div className="mt-1 text-gray-700">
                  <Markdown>{e.content}</Markdown>
                </div>
                {e.document_url && (
                  <a
                    href={e.document_url}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex items-center gap-1 mt-1 text-xs text-accent-500 hover:underline"
                  >
                    📎 Linked document
                  </a>
                )}
              </div>
    );
  }
}

/** A follow-up's due day ("YYYY-MM-DD") in the app's date format. Parsed as
 *  local midnight: `new Date("2026-12-10")` would be UTC midnight and show the
 *  day before anywhere west of Greenwich. */
function formatDay(day: string): string {
  return new Date(`${day}T00:00:00`).toLocaleDateString(appLocale());
}

function historySubtitle(notes: number, meetings: number): string | undefined {
  const parts = [];
  if (notes > 0) parts.push(`${notes} note${notes === 1 ? "" : "s"}`);
  if (meetings > 0) parts.push(`${meetings} meeting${meetings === 1 ? "" : "s"}`);
  return parts.length ? parts.join(", ") : undefined;
}
