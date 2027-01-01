import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { activePresetFor } from "@/lib/aiPresets";
import type { AiModelList, AiProvider, AiTaskConfig, AiTaskUpdate } from "@/lib/types";
import { Badge, Button, Field, Input, Select } from "@/components/ui";
import { appLocale } from "@/lib/regional";

/** Where each kind of AI call goes (extra round after Session 22, D140–D143).
 *
 *  This screen used to hold two fixed slots, mail drafting and OCR, and one
 *  question: what is the key. It now renders whatever `ai_provider.TASKS`
 *  holds, and asks the question that actually costs money — which endpoint,
 *  and how much context may it carry.
 *
 *  ⚠️ **The count is deliberately not written down here.** It said "five
 *  tasks" until BLOG-2 added a sixth, `content_draft`, and nothing broke or
 *  turned red — the list renders from the registry, so the only thing that was
 *  ever wrong was this comment. A number in prose beside a list that grows is
 *  the same class of stale reassurance the composer has now paid for four
 *  times (SO-2 Teil C and D).
 *
 *  The preset dropdown exists so that choosing the free option is a click
 *  rather than a URL to type correctly. Picking one fills the endpoint and
 *  offers the models that endpoint really has; typing your own still works,
 *  and an endpoint that is down degrades to a free-text model field instead of
 *  blocking the save (an admin has to be able to configure a provider that
 *  happens to be offline right now).
 *
 *  AI-SET-1 (2026-11-30): this renders the task cards of ONE group. The page
 *  fetches the provider once and hands each section its slice; whether a task
 *  is in use on this installation is the server's answer (`in_use`), and the
 *  page leaves out the ones that are not.
 */
export function AiTaskList({ tasks, presets }: { tasks: AiTaskConfig[]; presets: AiProvider["presets"] }) {
  return (
    <div className="space-y-5">
      {tasks.map((task) => (
        <TaskCard key={task.task} task={task} presets={presets} />
      ))}
    </div>
  );
}

function sourceHint(task: AiTaskConfig, field: string): string {
  const source = task.sources[field];
  if (source === "default") return "Inherited from Default";
  if (source === "env") return "From the server environment";
  if (source === "catalog") return "From the model catalog";
  return "";
}

function TaskCard({ task, presets }: { task: AiTaskConfig; presets: AiProvider["presets"] }) {
  const qc = useQueryClient();
  const [form, setForm] = useState({ base_url: "", model: "", api_key: "", max_input_tokens: "" });
  const [dirty, setDirty] = useState(false);
  const [message, setMessage] = useState<{ type: "success" | "error"; text: string } | null>(null);

  useEffect(() => {
    // Keys are never returned, so their input always starts empty: an empty key
    // field means "leave it alone", the only safe default for a value the form
    // cannot read back.
    setForm({
      base_url: task.stored_base_url,
      model: task.stored_model,
      api_key: "",
      max_input_tokens: task.stored_max_input_tokens ? String(task.stored_max_input_tokens) : "",
    });
    setDirty(false);
  }, [task]);

  // Only asked for once an endpoint is known, and re-asked whenever it changes.
  const { data: models } = useQuery<AiModelList>({
    queryKey: ["ai-models", form.base_url || task.base_url, task.task],
    queryFn: () =>
      api
        .get("/settings/ai-provider/models", {
          params: { base_url: form.base_url || task.base_url, task: task.task },
        })
        .then((r) => r.data),
    enabled: Boolean(form.base_url || task.base_url),
    retry: false,
    staleTime: 60_000,
  });

  const save = useMutation({
    mutationFn: () => {
      const body: AiTaskUpdate = {
        base_url: form.base_url,
        model: form.model,
        max_input_tokens: form.max_input_tokens ? Number(form.max_input_tokens) : 0,
      };
      // Omitted = keep. Sending "" would clear a key nobody meant to touch.
      if (form.api_key.trim()) body.api_key = form.api_key.trim();
      return api.put(`/settings/ai-provider/${task.task}`, body).then((r) => r.data);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ai-provider"] });
      setMessage({ type: "success", text: "Saved." });
    },
    onError: (err) =>
      setMessage({
        type: "error",
        text: axios.isAxiosError(err)
          ? err.response?.data?.detail ?? "Could not save."
          : "Could not save.",
      }),
  });

  const clearKey = useMutation({
    mutationFn: () =>
      api.put(`/settings/ai-provider/${task.task}`, { api_key: "" }).then((r) => r.data),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["ai-provider"] });
      setMessage({ type: "success", text: "Key removed. The inherited value applies again." });
    },
  });

  function update(field: keyof typeof form, value: string) {
    setForm((f) => ({ ...f, [field]: value }));
    setDirty(true);
    setMessage(null);
  }

  function applyPreset(key: string) {
    const preset = presets.find((p) => p.key === key);
    if (!preset) return;
    setForm((f) => ({ ...f, base_url: preset.base_url, model: "" }));
    setDirty(true);
    setMessage(null);
  }

  const activePreset = activePresetFor(presets, form.base_url, task);
  const listedModels = models?.available ? models.models : [];

  return (
    <div className="space-y-3 border-t border-border pt-4 first:border-t-0 first:pt-0">
      <div className="flex items-center justify-between gap-3 flex-wrap">
        <h4 className="text-sm font-medium text-gray-900">{task.label}</h4>
        <div className="flex flex-wrap items-center gap-1.5">
          {task.local && <Badge tone="info">Self-hosted</Badge>}
          {task.stored_key_unreadable && <Badge tone="warning">Saved key unreadable</Badge>}
          {task.configured ? (
            <Badge tone="success">{task.key_from_settings ? "Key stored" : "Ready"}</Badge>
          ) : (
            <Badge tone="warning">Not configured</Badge>
          )}
        </div>
      </div>

      <p className="text-xs text-gray-400">{task.description}</p>
      {!task.configured && task.status_detail && (
        <p className="text-xs text-amber-700 bg-amber-50 rounded-lg px-3 py-2">
          {task.status_detail}
        </p>
      )}
      {task.stored_key_unreadable && (
        <p className="text-xs text-amber-700 bg-amber-50 rounded-lg px-3 py-2">
          A key is saved here that this server cannot open, so calls run on the next key in the
          chain instead. That happens when the key was saved under an earlier application secret,
          or restored from another machine. Enter the key again to repair it, or remove it.
        </p>
      )}
      {!task.inherits_default && task.task !== "default" && (
        <p className="text-xs text-gray-400">
          Does not inherit from Default: this is a different endpoint and a different kind of
          model, so an inherited chat model would fail at the provider.
        </p>
      )}

      {message && (
        <p
          className={`text-xs rounded-lg px-3 py-2 ${
            message.type === "success" ? "text-emerald-700 bg-emerald-50" : "text-red-600 bg-red-50"
          }`}
        >
          {message.text}
        </p>
      )}

      <Field label="Provider" hint={activePreset?.hint ?? "Or type any OpenAI-compatible endpoint below."}>
        <Select
          value={activePreset?.key ?? ""}
          onChange={(e) => applyPreset(e.target.value)}
        >
          <option value="">Custom…</option>
          {presets.map((p) => (
            <option key={p.key} value={p.key}>
              {p.label}
            </option>
          ))}
        </Select>
      </Field>

      <Field label="Base URL" hint={sourceHint(task, "base_url") || `In effect: ${task.base_url || "—"}`}>
        <Input
          value={form.base_url}
          onChange={(e) => update("base_url", e.target.value)}
          placeholder={task.base_url}
        />
      </Field>

      <Field
        label="Model"
        hint={
          models && !models.available
            ? `Could not read the model list (${models.detail}). Type the name.`
            : sourceHint(task, "model") || `In effect: ${task.model || "—"}`
        }
      >
        {listedModels.length > 0 ? (
          <Select value={form.model} onChange={(e) => update("model", e.target.value)}>
            <option value="">Inherit…</option>
            {/* A stored model the endpoint no longer lists must stay selectable,
                or opening this screen would silently reset it on the next save. */}
            {!listedModels.includes(form.model) && form.model && (
              <option value={form.model}>{form.model} (not listed)</option>
            )}
            {listedModels.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </Select>
        ) : (
          <Input
            value={form.model}
            onChange={(e) => update("model", e.target.value)}
            placeholder={task.model}
          />
        )}
      </Field>

      {task.kind !== "embedding" && (
        <Field
          label="Context limit (tokens)"
          hint={`In effect: ${task.max_input_tokens.toLocaleString(appLocale())}. Empty uses the built-in default. Context is dropped to fit; the question never is.`}
        >
          <Input
            type="number"
            min={0}
            value={form.max_input_tokens}
            onChange={(e) => update("max_input_tokens", e.target.value)}
            placeholder={String(task.max_input_tokens)}
          />
        </Field>
      )}

      <Field
        label="API key"
        hint={
          activePreset && !activePreset.needs_api_key
            ? "Not needed for a self-hosted endpoint."
            : task.key_set
              ? "A key is in effect. Type a new one to replace it."
              : "Not set."
        }
      >
        <div className="flex items-center gap-2">
          <Input
            fluid
            className="flex-1 min-w-0"
            type="password"
            autoComplete="new-password"
            value={form.api_key}
            onChange={(e) => update("api_key", e.target.value)}
            placeholder={task.key_set ? "••••••••" : "sk-…"}
          />
          {(task.key_from_settings || task.stored_key_unreadable) && (
            <Button size="sm" variant="danger-ghost" onClick={() => clearKey.mutate()}>
              Remove
            </Button>
          )}
        </div>
      </Field>

      <div className="flex justify-end">
        <Button variant="primary" onClick={() => save.mutate()} disabled={save.isPending || !dirty}>
          {save.isPending ? "Saving…" : "Save"}
        </Button>
      </div>
    </div>
  );
}
