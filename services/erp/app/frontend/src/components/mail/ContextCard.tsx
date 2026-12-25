import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { InboxResponse, KbSearchHit } from "@/lib/types";
import { senderLabel } from "@/lib/mailFormat";
import { contextCount, type DraftContext } from "@/components/mail/useMailDraft";
import { Button, Card, Input, Textarea, cx } from "@/components/ui";

// Context loader (D28): three manual sources — KB search + checkbox, pasted
// free text, other mails as reference. Every chip can be flagged as a STYLE
// sample ("write like this"), which flips the AI prompt from brand voice to
// imitation (D27). No auto-retrieval — deliberate phase-2 candidate.

interface Props {
  context: DraftContext;
  onChange: (context: DraftContext) => void;
  currentMailId: number | null;
}

type SourceTab = "kb" | "paste" | "mails";

function StyleToggle({ active, onToggle }: { active: boolean; onToggle: () => void }) {
  return (
    <button
      onClick={onToggle}
      title={active ? "Used as style reference (tone, not facts)" : "Mark as style reference; the AI imitates its tone"}
      className={`text-xs px-1.5 py-0.5 rounded border ${
        active ? "bg-violet-50 border-violet-300 text-violet-700" : "border-gray-200 text-gray-400 hover:text-gray-600"
      }`}
    >
      🖋 style
    </button>
  );
}

export default function ContextCard({ context, onChange, currentMailId }: Props) {
  // SEC-B-18 (FB6), pattern D137: without the Knowledge module the KB tab is
  // not offered instead of failing on search — /kb/search answers 403 anyway,
  // and since FB6 the draft endpoint refuses kb_paths for such an account too.
  const { can } = useAuth();
  const showKb = can("knowledge");
  const [tab, setTab] = useState<SourceTab>(showKb ? "kb" : "paste");
  const [kbQuery, setKbQuery] = useState("");
  const [pasteLabel, setPasteLabel] = useState("");
  const [pasteText, setPasteText] = useState("");
  const [mailQuery, setMailQuery] = useState("");

  const { data: kbHits, isFetching: kbSearching } = useQuery<KbSearchHit[]>({
    queryKey: ["kb-search", kbQuery],
    queryFn: () => api.get("/kb/search", { params: { q: kbQuery } }).then((r) => r.data),
    enabled: tab === "kb" && kbQuery.length >= 2,
  });

  const { data: mailHits } = useQuery<InboxResponse>({
    queryKey: ["mail-context-search", mailQuery],
    queryFn: () => api.get("/mail/inbox", { params: { search: mailQuery, limit: 10 } }).then((r) => r.data),
    enabled: tab === "mails" && mailQuery.length >= 2,
  });

  const count = contextCount(context);

  function toggleKb(hit: KbSearchHit) {
    const exists = context.kb.some((k) => k.path === hit.path);
    onChange({
      ...context,
      kb: exists ? context.kb.filter((k) => k.path !== hit.path) : [...context.kb, { path: hit.path, title: hit.title }],
    });
  }

  function addSnippet() {
    if (!pasteText.trim()) return;
    onChange({
      ...context,
      snippets: [...context.snippets, {
        label: pasteLabel.trim() || `Pasted text ${context.snippets.length + 1}`,
        text: pasteText,
        is_style_sample: false,
      }],
    });
    setPasteLabel("");
    setPasteText("");
  }

  function toggleMail(id: number, label: string) {
    const exists = context.mails.some((m) => m.mail_id === id);
    onChange({
      ...context,
      mails: exists
        ? context.mails.filter((m) => m.mail_id !== id)
        : [...context.mails, { mail_id: id, label, is_style_sample: false }],
    });
  }

  return (
    <Card className="p-4 space-y-2.5 flex flex-col min-h-0">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-semibold text-gray-900">Context</h3>
        {count > 0 && (
          <button
            onClick={() => onChange({ kb: [], snippets: [], mails: [] })}
            className="text-xs text-gray-400 hover:text-red-600 ml-auto"
          >
            Clear all
          </button>
        )}
      </div>

      {/* Selected chips */}
      {count > 0 && (
        <div className="space-y-1">
          {context.kb.map((k) => (
            <div key={k.path} className="flex items-center gap-1.5 text-xs bg-gray-50 border border-gray-200 rounded px-2 py-1">
              <span className="text-gray-400">KB</span>
              <span className="truncate flex-1" title={k.path}>{k.title}</span>
              <button onClick={() => onChange({ ...context, kb: context.kb.filter((x) => x.path !== k.path) })} className="text-gray-400 hover:text-red-600">✕</button>
            </div>
          ))}
          {context.snippets.map((s, i) => (
            <div key={i} className="flex items-center gap-1.5 text-xs bg-gray-50 border border-gray-200 rounded px-2 py-1">
              <span className="text-gray-400">TXT</span>
              <span className="truncate flex-1" title={s.text.slice(0, 200)}>{s.label}</span>
              <StyleToggle
                active={s.is_style_sample}
                onToggle={() => onChange({
                  ...context,
                  snippets: context.snippets.map((x, j) => j === i ? { ...x, is_style_sample: !x.is_style_sample } : x),
                })}
              />
              <button onClick={() => onChange({ ...context, snippets: context.snippets.filter((_, j) => j !== i) })} className="text-gray-400 hover:text-red-600">✕</button>
            </div>
          ))}
          {context.mails.map((m) => (
            <div key={m.mail_id} className="flex items-center gap-1.5 text-xs bg-gray-50 border border-gray-200 rounded px-2 py-1">
              <span className="text-gray-400">✉</span>
              <span className="truncate flex-1">{m.label}</span>
              <StyleToggle
                active={m.is_style_sample}
                onToggle={() => onChange({
                  ...context,
                  mails: context.mails.map((x) => x.mail_id === m.mail_id ? { ...x, is_style_sample: !x.is_style_sample } : x),
                })}
              />
              <button onClick={() => onChange({ ...context, mails: context.mails.filter((x) => x.mail_id !== m.mail_id) })} className="text-gray-400 hover:text-red-600">✕</button>
            </div>
          ))}
        </div>
      )}

      {/* Source tabs */}
      <div className="flex gap-1">
        {(
          [
            ...(showKb ? ([["kb", "Knowledge"]] as [SourceTab, string][]) : []),
            ["paste", "Paste text"],
            ["mails", "Other mails"],
          ] as [SourceTab, string][]
        ).map(([key, label]) => (
          <button
            key={key}
            onClick={() => setTab(key)}
            className={cx(
              "inline-flex items-center h-7 px-2.5 rounded-full border text-xs font-medium",
              "transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
              tab === key
                ? "bg-accent-fill text-accent-fg border-accent-500"
                : "bg-card-raised text-gray-500 border-border hover:text-gray-900",
            )}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex-1 min-h-0 overflow-y-auto space-y-1.5">
        {tab === "kb" && (
          <>
            <Input
              type="text"
              dense
              fluid
              value={kbQuery}
              onChange={(e) => setKbQuery(e.target.value)}
              placeholder="Search the knowledge base…"
              className="w-full"
            />
            {kbSearching && <p className="text-xs text-gray-400">Searching…</p>}
            {kbHits?.length === 0 && kbQuery.length >= 2 && <p className="text-xs text-gray-400">No KB files found.</p>}
            {kbHits?.map((hit) => {
              const checked = context.kb.some((k) => k.path === hit.path);
              return (
                <label key={hit.path} className="flex items-start gap-2 text-xs px-1 py-1 rounded hover:bg-gray-50 cursor-pointer">
                  <input type="checkbox" checked={checked} onChange={() => toggleKb(hit)} className="mt-0.5" />
                  <span>
                    <span className="font-medium text-gray-800">{hit.title}</span>
                    {hit.relation_hint && <span className="ml-1 text-xs text-gray-400 uppercase">{hit.relation_hint}</span>}
                    <span className="block text-gray-400 line-clamp-2">{hit.snippet}</span>
                  </span>
                </label>
              );
            })}
          </>
        )}

        {tab === "paste" && (
          <div className="space-y-1.5">
            <Input
              type="text"
              dense
              fluid
              value={pasteLabel}
              onChange={(e) => setPasteLabel(e.target.value)}
              placeholder="Label (optional)"
              className="w-full"
            />
            <Textarea
              value={pasteText}
              onChange={(e) => setPasteText(e.target.value)}
              placeholder="Paste any text the AI should know: offers, notes, an example reply to imitate…"
              rows={5}
              className="resize-y"
            />
            <Button size="sm" onClick={addSnippet} disabled={!pasteText.trim()}>
              Add to context
            </Button>
          </div>
        )}

        {tab === "mails" && (
          <>
            <Input
              type="text"
              dense
              fluid
              value={mailQuery}
              onChange={(e) => setMailQuery(e.target.value)}
              placeholder="Search your mails…"
              className="w-full"
            />
            {mailHits?.items
              .filter((m) => m.id !== currentMailId)
              .map((m) => {
                const checked = context.mails.some((x) => x.mail_id === m.id);
                return (
                  <label key={m.id} className="flex items-start gap-2 text-xs px-1 py-1 rounded hover:bg-gray-50 cursor-pointer">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleMail(m.id, m.subject || senderLabel(m))}
                      className="mt-0.5"
                    />
                    <span>
                      <span className="font-medium text-gray-800">{m.subject || "(no subject)"}</span>
                      <span className="block text-gray-400">{senderLabel(m)}</span>
                    </span>
                  </label>
                );
              })}
            {mailHits && mailHits.items.length === 0 && <p className="text-xs text-gray-400">No mails found.</p>}
          </>
        )}
      </div>
    </Card>
  );
}
