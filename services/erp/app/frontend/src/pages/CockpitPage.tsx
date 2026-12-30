import { useEffect, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { WIDGET_REGISTRY } from "@/components/dashboard/registry";
import EditableTile from "@/components/dashboard/EditableTile";
import MenuOrderEditor from "@/components/dashboard/MenuOrderEditor";
import { Button, Card, EmptyState, Eyebrow, PageHeader, SkeletonList } from "@/components/ui";
import type { DashboardConfig, WidgetPref } from "@/lib/types";

// The Dashboard (route "/", internal name Cockpit — rename was user-facing
// only) is a per-user configurable widget board since Session 10: the config
// endpoint returns an ordered on/off list per user.
// Cross-tenant surface — widgets split by company where money is involved,
// they never filter by the active company.
//
// D62 (the operator 2026-07-26) replaced the separate customize PANEL with an edit
// mode on the board itself: press Edit layout, drag the tiles into the order you
// want, set each one's width on the tile, hide it from the tile. A list of
// arrows and checkboxes made you rearrange a picture of the board instead of
// the board.
export default function CockpitPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const { data: config } = useQuery<DashboardConfig>({
    queryKey: ["dashboard-config"],
    queryFn: () => api.get("/dashboard/config").then((r) => r.data),
    staleTime: 60_000,
  });

  const [draft, setDraft] = useState<WidgetPref[] | null>(null);
  const editing = draft !== null;
  const [dragKey, setDragKey] = useState<string | null>(null);
  const [overKey, setOverKey] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: (widgets: WidgetPref[]) =>
      api.put("/dashboard/config", { widgets }).then((r) => r.data),
    onSuccess: (data: DashboardConfig) => {
      qc.setQueryData(["dashboard-config"], data);
      setDraft(null);
      toast("Dashboard layout saved");
    },
    onError: () => toast("Could not save the layout", "error"),
  });

  function startEditing() {
    if (config) setDraft(config.widgets.map((w) => ({ ...w })));
  }

  /** `/?edit=1` opens edit mode (FB6).
   *
   *  The account menu offers "Edit layout" from every screen, and edit mode is
   *  local state on THIS page — so the link carries the intent in the URL and
   *  this effect acts on it once the config has arrived. The parameter is
   *  removed again immediately: it is an instruction, not a state, and leaving
   *  it in the address bar would re-open the editor on every reload and put it
   *  into any link somebody copies.
   */
  useEffect(() => {
    if (params.get("edit") === null || !config || draft !== null) return;
    startEditing();
    const next = new URLSearchParams(params);
    next.delete("edit");
    setParams(next, { replace: true });
  }, [params, config, draft]);

  function patch(key: string, changes: Partial<WidgetPref>) {
    setDraft((d) => d && d.map((w) => (w.key === key ? { ...w, ...changes } : w)));
  }

  /** Move the dragged widget to the position of the one it was dropped on. */
  function reorder(fromKey: string, toKey: string) {
    setDraft((d) => {
      if (!d || fromKey === toKey) return d;
      const from = d.findIndex((w) => w.key === fromKey);
      const to = d.findIndex((w) => w.key === toKey);
      if (from < 0 || to < 0) return d;
      const next = d.slice();
      const [moved] = next.splice(from, 1);
      next.splice(to, 0, moved);
      return next;
    });
  }

  const source = editing ? draft : (config?.widgets ?? []);
  const visible = source.filter((w) => w.enabled && WIDGET_REGISTRY[w.key]);
  const hidden = (draft ?? []).filter((w) => !w.enabled && WIDGET_REGISTRY[w.key]);

  return (
    <div className="space-y-6">
      <PageHeader
        title="Dashboard"
        subtitle={editing ? "Drag a tile to move it. Width and visibility sit on the tile." : undefined}
        // Only the two buttons that BELONG to an edit in progress. The way IN
        // is the account menu since FB6 (the operator: "wir haben edit layout
        // umparkiert, nimm es aus dem header") — keeping a second trigger here
        // would be the same door twice, which is exactly what the account menu
        // was cleaned up for one commit earlier.
        actions={
          editing && draft ? (
            <>
              <Button variant="ghost" onClick={() => setDraft(null)}>Cancel</Button>
              <Button variant="primary" onClick={() => save.mutate(draft)} disabled={save.isPending}>
                {save.isPending ? "Saving…" : "Save layout"}
              </Button>
            </>
          ) : undefined
        }
      />

      {!config ? (
        // Said nothing until the layout had arrived; on a slow connection that
        // is an empty page (MOB-MAIL).
        <SkeletonList variant="card" rows={4} columns="grid-cols-1 lg:grid-cols-2" cardClassName="h-40" />
      ) : visible.length === 0 ? (
        // This one STAYS, and it is not the header button under another name:
        // with every tile switched off the page is empty, so the only thing on
        // screen has to be the way out of that. The header trigger was a second
        // door on a page that already worked.
        <EmptyState
          title="All widgets are hidden."
          hint="Switch some back on to rebuild your board."
          action={
            !editing ? <Button variant="primary" onClick={startEditing}>Edit layout</Button> : undefined
          }
        />
      ) : (
        // items-stretch + h-full wrappers: two cards sharing a row get the
        // same height (feedback round 2026-07-25 — uneven tiles looked bad).
        <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 items-stretch">
          {visible.map((w) => {
            const def = WIDGET_REGISTRY[w.key];
            const Widget = def.Component;
            const span = w.span ?? def.defaultSpan;
            const tile = <Widget span={span} settings={w.settings ?? {}} />;
            return (
              <div key={w.key} className={`min-w-0 h-full ${span === 2 ? "lg:col-span-2" : ""}`}>
                {editing ? (
                  <EditableTile
                    def={def}
                    pref={w}
                    span={span}
                    isDragging={dragKey === w.key}
                    isDropTarget={overKey === w.key && dragKey !== w.key}
                    onDragStart={() => setDragKey(w.key)}
                    onDragEnter={() => setOverKey(w.key)}
                    onDragEnd={() => { setDragKey(null); setOverKey(null); }}
                    onDrop={() => {
                      if (dragKey) reorder(dragKey, w.key);
                      setDragKey(null);
                      setOverKey(null);
                    }}
                    onSetSpan={(s) => patch(w.key, { span: s })}
                    onHide={() => patch(w.key, { enabled: false })}
                    onSettings={(settings) => patch(w.key, { settings })}
                  >
                    {tile}
                  </EditableTile>
                ) : (
                  tile
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* Session 23-A: the sidebar order is edited here too (the operator
          2026-08-01). Edit layout is now the one place that arranges YOUR view
          of the app — tiles and menu — and the sidebar is navigation only. */}
      {editing && <MenuOrderEditor />}

      {editing && (
        <Card className="p-4 space-y-3">
          <Eyebrow>Hidden widgets</Eyebrow>
          {hidden.length === 0 ? (
            <p className="text-sm text-gray-400">Nothing hidden. Every widget is on the board.</p>
          ) : (
            <div className="flex flex-wrap gap-2">
              {hidden.map((w) => {
                const def = WIDGET_REGISTRY[w.key];
                return (
                  <button
                    key={w.key}
                    type="button"
                    onClick={() => patch(w.key, { enabled: true })}
                    title={def.description}
                    className="flex items-center gap-2 rounded-full border border-border-strong bg-card-raised px-3 h-8 text-sm text-gray-700 hover:border-accent-500 hover:text-gray-900 transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                  >
                    <span aria-hidden className="text-gray-400"><Icon name="plus" inline /></span>
                    {def.title}
                  </button>
                );
              })}
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
