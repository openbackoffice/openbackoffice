import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { isAxiosError } from "axios";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { NAV_ITEMS } from "@/lib/nav";
import type { AssistantGap, AssistantLearning, KbSearchHit, ModuleKey } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Field,
  Input,
  Modal,
  Segmented,
  Textarea,
  cx,
} from "@/components/ui";

// What the messenger assistant was taught, and what it could not answer
// (LEARN-1). There is no approval step: a taught sentence counts at once. So
// this is the place to look at it, correct it and take it back, and every row
// says who gets it.

const MODULE_LABELS = new Map<string, string>(
  NAV_ITEMS.flatMap((item) => (item.module ? [[item.module, item.label] as const] : [])),
);
const label = (module: string) => MODULE_LABELS.get(module) ?? module;

const KIND_LABELS: Record<AssistantLearning["kind"], string> = {
  fact: "Fact",
  source: "Where it stands",
  alias: "Other name",
};

function errorDetail(err: unknown, fallback: string): string {
  const detail = isAxiosError(err) ? err.response?.data?.detail : undefined;
  return typeof detail === "string" ? detail : fallback;
}

/** Who a row reaches, in one phrase. The same rule as the backend's
 *  `learning.readable`: company, every module named, and the personal mark. */
function audience(row: AssistantLearning): string {
  if (row.personal) return "Only you";
  const company = `Everyone at ${row.tenant_name}`;
  return row.modules.length ? `${company} with ${row.modules.map(label).join(" and ")}` : company;
}

export function LearnedList({ search, onOpenFile }: { search: string; onOpenFile: (path: string) => void }) {
  const { can } = useAuth();
  const [editing, setEditing] = useState<AssistantLearning | "new" | null>(null);
  const { data: rows = [], isLoading, isError, refetch } = useQuery<AssistantLearning[]>({
    queryKey: ["kb-learned", search],
    queryFn: () => api.get("/kb/learned", { params: { search: search || undefined } }).then((r) => r.data),
  });
  const mayEdit = can("knowledge", "manage");

  return (
    <Card as="section">
      <CardHeader
        title="Learned"
        subtitle={'Taught in the messenger ("remember: ...", "the right answer is: ...", "it\'s in the lease") or here. It counts at once.'}
        actions={
          mayEdit ? (
            <Button size="sm" variant="primary" onClick={() => setEditing("new")}>
              Teach something
            </Button>
          ) : undefined
        }
      />
      <CardBody className="space-y-2">
        {isLoading && <p className="text-sm text-gray-400" role="status">Loading…</p>}
        {isError && (
          <EmptyState compact title="This could not be loaded." action={<Button size="sm" onClick={() => void refetch()}>Try again</Button>} />
        )}
        {!isLoading && !isError && rows.length === 0 && (
          <EmptyState
            title={search ? "Nothing learned matches that" : "Nothing learned yet"}
            hint={search ? undefined : 'Write "remember: the bins go out on Tuesday" to the assistant, or teach it here.'}
          />
        )}
        <ul className="divide-y divide-border">
          {rows.map((row) => (
            <li key={row.id} className="py-3 first:pt-0 last:pb-0 flex flex-wrap items-start gap-3">
              <div className="min-w-0 flex-1 basis-64 space-y-1">
                <p className="text-sm text-gray-900 break-words">
                  {row.target_ref?.startsWith("kb:") ? (
                    <button
                      type="button"
                      className="text-left max-md:min-h-[44px] text-accent-700 hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                      onClick={() => onOpenFile(row.target_ref!.slice(3))}
                    >
                      {row.text}
                    </button>
                  ) : (
                    row.text
                  )}
                </p>
                {row.questions.length > 0 && (
                  <p className="text-xs text-gray-500 break-words">Answers: {row.questions.join(" · ")}</p>
                )}
                <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-500">
                  <Badge>{KIND_LABELS[row.kind]}</Badge>
                  <Badge tone={row.personal || row.modules.length ? "info" : "neutral"}>{audience(row)}</Badge>
                  <span>
                    {row.taught_by ?? "A former user"}, {formatDateTime(row.updated_at)}
                  </span>
                  <span>{row.used_count === 0 ? "Not used yet" : `Used ${row.used_count} time${row.used_count === 1 ? "" : "s"}`}</span>
                </p>
              </div>
              {mayEdit && (
                <Button size="sm" onClick={() => setEditing(row)}>
                  Edit
                </Button>
              )}
            </li>
          ))}
        </ul>
      </CardBody>
      {editing && <LearnedDialog row={editing === "new" ? null : editing} onClose={() => setEditing(null)} />}
    </Card>
  );
}

function LearnedDialog({ row, onClose }: { row: AssistantLearning | null; onClose: () => void }) {
  const { user, can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [text, setText] = useState(row?.text ?? "");
  const [modules, setModules] = useState<string[]>(row?.modules ?? []);
  // A new sentence is filed by its words, as in the messenger, until somebody decides.
  const [decided, setDecided] = useState(row !== null);
  const [personal, setPersonal] = useState(row?.personal ?? false);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const isSource = row?.kind === "source";
  const choices = NAV_ITEMS.flatMap((i) => (i.module && can(i.module) ? [i.module] : []));

  async function run(action: () => Promise<unknown>, done: string, failed: string) {
    setSaving(true);
    try {
      await action();
      toast(done);
      void qc.invalidateQueries({ queryKey: ["kb-learned"] });
      onClose();
    } catch (err) {
      toast(errorDetail(err, failed), "error");
      setSaving(false);
    }
  }

  function save() {
    void run(
      () =>
        row
          ? api.patch(`/kb/learned/${row.id}`, {
              ...(isSource || text === row.text ? {} : { text }),
              modules,
              ...(personal === row.personal ? {} : { personal }),
            })
          : api.post("/kb/learned", { text, personal, ...(decided ? { modules } : {}) }),
      "Saved. The assistant uses it from now on.",
      "Could not save this.",
    );
  }

  function toggle(module: ModuleKey) {
    setDecided(true);
    setModules((prev) => (prev.includes(module) ? prev.filter((m) => m !== module) : [...prev, module]));
  }

  return (
    <Modal
      title={row ? "What the assistant learned" : "Teach the assistant"}
      onClose={onClose}
      dismissOnBackdrop={false}
      footer={
        <>
          {row && (
            <Button
              variant="danger"
              className="mr-auto"
              disabled={saving}
              onClick={() =>
                confirming
                  ? void run(() => api.delete(`/kb/learned/${row.id}`), "Deleted. The assistant no longer uses it.", "Could not delete this.")
                  : setConfirming(true)
              }
            >
              {confirming ? "Delete for everyone" : "Delete"}
            </Button>
          )}
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={save} disabled={saving || (!isSource && !text.trim())}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        {isSource ? (
          <div className="space-y-1 text-sm text-gray-700">
            <p>{row.text}</p>
            <p className="text-xs text-gray-500">
              The assistant reads this place again for every question, with the rights of whoever asks. To point
              somewhere else, delete this and teach the right place.
            </p>
          </div>
        ) : (
          <Field label="In your own words" hint='One thing per entry. "The shed is also called the barn" teaches another name.'>
            <Textarea rows={3} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
          </Field>
        )}
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium text-gray-700">Only for people with access to</legend>
          <p className="text-xs text-gray-500">
            {decided
              ? modules.length
                ? "They need every module ticked here."
                : `Nothing ticked: everyone at ${row?.tenant_name ?? "your current company"}.`
              : "Left alone, it is filed by its words: a sentence about pay goes to Staff only."}
          </p>
          <div className="grid grid-cols-2 gap-x-4">
            {choices.map((m) => (
              <label key={m} className="flex items-center gap-2 text-sm text-gray-700 min-h-[44px] md:min-h-0 md:py-1">
                <input type="checkbox" checked={modules.includes(m)} onChange={() => toggle(m)} />
                {label(m)}
              </label>
            ))}
          </div>
        </fieldset>
        {user && (row === null || row.mine) && !row?.target_ref?.startsWith("mail:") && (
          <label className="flex items-center gap-2 text-sm text-gray-700 min-h-[44px] md:min-h-0">
            <input type="checkbox" checked={personal} onChange={(e) => setPersonal(e.target.checked)} />
            Only for me
          </label>
        )}
      </div>
    </Modal>
  );
}

export function GapList({ gaps, loading }: { gaps: AssistantGap[]; loading: boolean }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [answering, setAnswering] = useState<AssistantGap | null>(null);
  const mayEdit = can("knowledge", "manage");

  async function dismiss(gap: AssistantGap) {
    try {
      await api.post(`/kb/gaps/${gap.ask_id}/dismiss`);
      toast("Taken off the list.");
      void qc.invalidateQueries({ queryKey: ["kb-gaps"] });
    } catch (err) {
      toast(errorDetail(err, "Could not take it off the list."), "error");
    }
  }

  return (
    <Card as="section">
      <CardHeader
        title="Gaps"
        subtitle="Questions the assistant found nothing for, or answered wrongly. Answer one and it knows next time."
      />
      <CardBody>
        {loading && <p className="text-sm text-gray-400" role="status">Loading…</p>}
        {!loading && gaps.length === 0 && (
          <EmptyState title="No open questions" hint="Whatever the assistant cannot answer appears here for 90 days." />
        )}
        <ul className="divide-y divide-border">
          {gaps.map((gap) => (
            <li key={gap.ask_id} className="py-3 first:pt-0 last:pb-0 flex flex-wrap items-start gap-3">
              <div className="min-w-0 flex-1 basis-64 space-y-1">
                <p className="text-sm text-gray-900 break-words">{gap.question}</p>
                <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-gray-500">
                  <Badge tone={gap.reason === "wrong" ? "warning" : "neutral"}>
                    {gap.reason === "wrong" ? "Answer was wrong" : "Nothing found"}
                  </Badge>
                  <span>
                    {gap.asked_by}, {formatDateTime(gap.last_asked_at)}
                  </span>
                  {gap.times > 1 && <span>Asked {gap.times} times</span>}
                </p>
              </div>
              {mayEdit && (
                <div className="flex gap-2">
                  <Button size="sm" variant="ghost" onClick={() => void dismiss(gap)}>
                    Dismiss
                  </Button>
                  <Button size="sm" onClick={() => setAnswering(gap)}>
                    Answer
                  </Button>
                </div>
              )}
            </li>
          ))}
        </ul>
      </CardBody>
      {answering && <GapDialog gap={answering} onClose={() => setAnswering(null)} />}
    </Card>
  );
}

function GapDialog({ gap, onClose }: { gap: AssistantGap; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [mode, setMode] = useState<"text" | "document">("text");
  const [text, setText] = useState("");
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState<KbSearchHit | null>(null);
  const [saving, setSaving] = useState(false);
  const { data: hits = [], isFetching } = useQuery<KbSearchHit[]>({
    queryKey: ["kb-search", search.trim()],
    queryFn: () => api.get("/kb/search", { params: { q: search.trim() } }).then((r) => r.data),
    enabled: mode === "document" && search.trim().length >= 2,
  });

  async function save() {
    setSaving(true);
    try {
      await api.post("/kb/learned", {
        ask_id: gap.ask_id,
        ...(mode === "text" ? { text } : { document: picked!.path }),
      });
      toast("Saved. The assistant uses it from now on.");
      void qc.invalidateQueries({ queryKey: ["kb-gaps"] });
      void qc.invalidateQueries({ queryKey: ["kb-learned"] });
      onClose();
    } catch (err) {
      toast(errorDetail(err, "Could not save this."), "error");
      setSaving(false);
    }
  }

  return (
    <Modal
      title={gap.question}
      onClose={onClose}
      dismissOnBackdrop={false}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={() => void save()} disabled={saving || (mode === "text" ? !text.trim() : !picked)}>
            {saving ? "Saving…" : "Save"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Segmented
          ariaLabel="How to answer"
          value={mode}
          onChange={setMode}
          options={[
            { value: "text", label: "The answer" },
            { value: "document", label: "The document" },
          ]}
        />
        {mode === "text" ? (
          <Field label="The right answer">
            <Textarea rows={3} maxLength={1000} value={text} onChange={(e) => setText(e.target.value)} autoFocus />
          </Field>
        ) : (
          <div className="space-y-2">
            <Field label="Which document answers it?">
              <Input
                type="search"
                placeholder="Search the knowledge base"
                value={search}
                onChange={(e) => {
                  setSearch(e.target.value);
                  setPicked(null);
                }}
              />
            </Field>
            {isFetching && hits.length === 0 && (
              <p className="text-xs text-gray-500" role="status">Searching…</p>
            )}
            {search.trim().length >= 2 && !isFetching && hits.length === 0 && (
              <p className="text-xs text-gray-500">No document matches that.</p>
            )}
            <ul className="max-h-60 overflow-y-auto divide-y divide-border">
              {hits.slice(0, 20).map((hit) => (
                <li key={hit.path}>
                  <button
                    type="button"
                    aria-pressed={picked?.path === hit.path}
                    onClick={() => setPicked(hit)}
                    className={cx(
                      "w-full min-h-[44px] rounded px-2 py-1.5 text-left text-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                      picked?.path === hit.path ? "bg-accent-50 text-accent-700" : "text-gray-700 hover:bg-card-raised",
                    )}
                  >
                    <span className="block break-words">{hit.title}</span>
                    <span className="block text-xs text-gray-500 break-all">{hit.path}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </Modal>
  );
}
