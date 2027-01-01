import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { formatDateTime } from "@/lib/datetime";
import { api } from "@/lib/api";
import type { AiModelRate, AiRateCandidates, AiUsage, AiUsageBucket } from "@/lib/types";
import { Badge, Button, EmptyState, Input, Segmented, Select, TableWrap, Td, Th } from "@/components/ui";
import { appLocale } from "@/lib/regional";

/** What the AI has cost (extra round after Session 22, D144).
 *
 *  Read-only, because the numbers are facts: every row was written when a call
 *  happened, with the provider's own token counts and the rate that was on file
 *  at that moment. Changing a price today does not rewrite last month, the same
 *  snapshot rule the POS receipt follows.
 *
 *  Two things this deliberately does NOT do. It does not convert currencies —
 *  AI is billed in USD and the business runs in ZAR, and inventing an exchange
 *  rate would make a made-up number look like an accounting one. And it does not
 *  show 0.00 for a model with no rate on file: an unpriced call is unknown, not
 *  free, and the panel says which model needs a price instead.
 */
const MONTH_OPTIONS = [
  { value: "3", label: "3 months" },
  { value: "6", label: "6 months" },
  { value: "12", label: "12 months" },
] as const;

export default function AiUsageSection() {
  const [months, setMonths] = useState<"3" | "6" | "12">("6");
  const [showCalls, setShowCalls] = useState(false);

  const { data, isLoading } = useQuery<AiUsage>({
    queryKey: ["ai-usage", months],
    queryFn: () => api.get("/settings/ai-usage", { params: { months } }).then((r) => r.data),
  });

  return (
    <div className="space-y-4">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div>
          <h3 className="text-base font-medium text-gray-900">AI usage and cost</h3>
          <p className="text-xs text-gray-500 mt-1">
            Token counts come from the provider's own response, so they are exact. Self-hosted
            calls count as zero because nobody bills for them.
          </p>
        </div>
        <Segmented
          value={months}
          onChange={setMonths}
          options={MONTH_OPTIONS.map((o) => ({ value: o.value, label: o.label }))}
        />
      </div>

      {isLoading || !data ? (
        <p className="text-xs text-gray-400">Loading…</p>
      ) : data.recent.length === 0 && data.by_month.length === 0 ? (
        <EmptyState
          title="No AI calls recorded yet"
          hint="Every draft, scan and channel question logs one row here from now on."
        />
      ) : (
        <div className="space-y-5">
          {data.unrated_models.length > 0 && <UnratedNotice models={data.unrated_models} />}

          <BucketTable title="By month" firstColumn="Month" buckets={data.by_month} />
          <BucketTable title="By task" firstColumn="Task" buckets={data.by_task} />
          <BucketTable title="By model" firstColumn="Model" buckets={data.by_model} />

          <div>
            <Button size="sm" variant="ghost" onClick={() => setShowCalls((v) => !v)}>
              {showCalls ? "Hide individual calls" : `Show the last ${data.recent.length} calls`}
            </Button>
            {showCalls && <RecentCalls rows={data.recent} />}
          </div>

          <RatesEditor />
        </div>
      )}
    </div>
  );
}

function money(bucket: AiUsageBucket): string {
  const entries = Object.entries(bucket.cost);
  if (entries.length === 0) return bucket.unrated_calls > 0 ? "—" : "0";
  return entries.map(([code, amount]) => `${code} ${Number(amount).toFixed(4)}`).join(" · ");
}

function BucketTable({
  title,
  firstColumn,
  buckets,
}: {
  title: string;
  firstColumn: string;
  buckets: AiUsageBucket[];
}) {
  if (buckets.length === 0) return null;
  return (
    <div>
      <h4 className="text-sm font-medium text-gray-900 mb-2">{title}</h4>
      <TableWrap>
        <thead>
          <tr>
            <Th>{firstColumn}</Th>
            <Th className="text-right">Calls</Th>
            <Th className="text-right max-md:hidden">Tokens in</Th>
            <Th className="text-right max-md:hidden">Tokens out</Th>
            <Th className="text-right">Cost</Th>
          </tr>
        </thead>
        <tbody>
          {buckets.map((b) => (
            <tr key={b.key}>
              <Td className="text-gray-900">
                {b.label}
                {b.failed_calls > 0 && (
                  <Badge tone="danger" className="ml-2">
                    {b.failed_calls} failed
                  </Badge>
                )}
              </Td>
              <Td className="text-right tabular-nums">{b.calls.toLocaleString(appLocale())}</Td>
              <Td className="text-right tabular-nums max-md:hidden">{b.prompt_tokens.toLocaleString(appLocale())}</Td>
              <Td className="text-right tabular-nums max-md:hidden">{b.completion_tokens.toLocaleString(appLocale())}</Td>
              <Td
                className="text-right tabular-nums"
                title={
                  b.unrated_calls > 0
                    ? `${b.unrated_calls} call(s) have no rate on file and are not counted`
                    : undefined
                }
              >
                {money(b)}
              </Td>
            </tr>
          ))}
        </tbody>
      </TableWrap>
    </div>
  );
}

function RecentCalls({ rows }: { rows: AiUsage["recent"] }) {
  return (
    <TableWrap className="mt-2">
      <thead>
        <tr>
          <Th>When</Th>
          <Th>Task</Th>
          <Th>Model</Th>
          <Th className="text-right">In / out</Th>
          <Th className="text-right">Took</Th>
          <Th className="text-right">Cost</Th>
          <Th>Who</Th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.id}>
            <Td className="whitespace-nowrap">
              {formatDateTime(row.at, {
                day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit",
              })}
            </Td>
            <Td className="min-w-40">
              {row.task}
              {!row.ok && (
                <Badge tone="danger" className="ml-2" title={row.error ?? undefined}>
                  failed
                </Badge>
              )}
              {row.context_trimmed && (
                <Badge tone="warning" className="ml-2" title="Context was dropped to fit the limit">
                  trimmed
                </Badge>
              )}
            </Td>
            <Td className="min-w-40">
              {row.model}
              {row.local && (
                <Badge tone="info" className="ml-2">
                  local
                </Badge>
              )}
            </Td>
            <Td className="text-right tabular-nums whitespace-nowrap">
              {row.prompt_tokens.toLocaleString(appLocale())} / {row.completion_tokens.toLocaleString(appLocale())}
            </Td>
            <Td className="text-right tabular-nums whitespace-nowrap">
              {(row.duration_ms / 1000).toFixed(1)}s
            </Td>
            <Td className="text-right tabular-nums whitespace-nowrap">
              {row.cost === null
                ? "—"
                : `${row.cost_currency ?? ""} ${Number(row.cost).toFixed(5)}`.trim()}
            </Td>
            <Td className="min-w-40">{row.user_name ?? "—"}</Td>
          </tr>
        ))}
      </tbody>
    </TableWrap>
  );
}

function UnratedNotice({ models }: { models: string[] }) {
  return (
    <p className="text-xs text-amber-700 bg-amber-50 rounded-lg px-3 py-2">
      No price on file for {models.join(", ")}. Those calls are counted in tokens but left out of
      the cost totals. Add a rate below and future calls will carry money.
    </p>
  );
}

/** Prices, per million tokens, because that is the unit providers quote in.
 *
 *  Deliberately unseeded: inventing prices I cannot verify would make the panel
 *  look authoritative and be wrong.
 *
 *  AI-SET-1 (the operator, 2026-11-30): the model is PICKED, not typed. A rate counts
 *  only for the exact name a call was logged under, and the free-text field let
 *  `claude-soonet-5` through for `anthropic/claude-sonnet-5`: saved, listed,
 *  and never matching a single call. The list holds what this installation has
 *  called plus what its cloud tasks are set to. Where the provider publishes
 *  prices in its model list (PPQ does), picking a model fills them in, still
 *  editable, and the hint names where the number came from. A stored rate whose
 *  name matches no use is marked, which is how an old typo shows itself.
 */
function RatesEditor() {
  const qc = useQueryClient();
  const empty = { model: "", input: "", output: "", currency: "USD" };
  const [form, setForm] = useState(empty);
  const [error, setError] = useState("");

  const { data: rates = [] } = useQuery<AiModelRate[]>({
    queryKey: ["ai-rates"],
    queryFn: () => api.get("/settings/ai-rates").then((r) => r.data),
  });
  const { data: candidates } = useQuery<AiRateCandidates>({
    queryKey: ["ai-rate-candidates"],
    queryFn: () => api.get("/settings/ai-rates/candidates").then((r) => r.data),
    staleTime: 5 * 60_000,
  });
  const models = candidates?.models ?? [];
  const picked = models.find((m) => m.model === form.model) ?? null;

  function pick(model: string) {
    const existing = rates.find((r) => r.model === model);
    const price = models.find((m) => m.model === model)?.provider_price;
    setError("");
    // A rate already on file is the starting point for an edit; otherwise the
    // provider's own price, if it publishes one; otherwise empty fields.
    const source = existing ?? price;
    setForm(
      source
        ? {
            model,
            input: String(Number(source.input_per_million)),
            output: String(Number(source.output_per_million)),
            currency: source.currency,
          }
        : { ...empty, model },
    );
  }

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["ai-rates"] });
    qc.invalidateQueries({ queryKey: ["ai-rate-candidates"] });
    qc.invalidateQueries({ queryKey: ["ai-usage"] });
  };

  const save = useMutation({
    mutationFn: () =>
      api.put(`/settings/ai-rates/${encodeURIComponent(form.model)}`, {
        input_per_million: form.input || "0",
        output_per_million: form.output || "0",
        currency: form.currency,
      }),
    onSuccess: () => {
      invalidate();
      setForm(empty);
      setError("");
    },
    onError: () => setError("Could not save that rate."),
  });

  const remove = useMutation({
    mutationFn: (model: string) => api.delete(`/settings/ai-rates/${encodeURIComponent(model)}`),
    onSuccess: invalidate,
  });

  let priceHint = "Pick a model this installation has called or is set to call.";
  if (form.model && picked?.rated) {
    priceHint = "A price is on file; saving replaces it for calls from now on.";
  } else if (form.model && picked?.provider_price) {
    priceHint = `Filled in from the model list of ${picked.provider_price.source}. Check it before saving.`;
  } else if (form.model) {
    priceHint = "The provider publishes no price for this model. Copy it from their pricing page.";
  }

  return (
    <div className="border-t border-border pt-4">
      <h4 className="text-sm font-medium text-gray-900">Model prices</h4>
      <p className="text-xs text-gray-500 mt-1 mb-3">
        Per million tokens, as the provider quotes them. Changing a price never rewrites calls
        that already happened.
      </p>

      {rates.length > 0 && (
        <TableWrap className="mb-3">
          <thead>
            <tr>
              <Th>Model</Th>
              <Th className="text-right">In</Th>
              <Th className="text-right">Out</Th>
              <Th />
            </tr>
          </thead>
          <tbody>
            {rates.map((rate) => (
              <tr key={rate.model}>
                <Td className="min-w-40 text-gray-900">
                  <span className="break-all">{rate.model}</span>
                  {!rate.used && (
                    <span
                      className="ml-2 inline-block"
                      title="No call was made under this name and no task is set to it. A mistyped name never matches."
                    >
                      <Badge tone="warning">Not used</Badge>
                    </span>
                  )}
                </Td>
                <Td className="text-right tabular-nums whitespace-nowrap">
                  {rate.currency} {Number(rate.input_per_million).toFixed(2)}
                </Td>
                <Td className="text-right tabular-nums whitespace-nowrap">
                  {rate.currency} {Number(rate.output_per_million).toFixed(2)}
                </Td>
                <Td className="text-right">
                  <Button size="sm" variant="danger-ghost" onClick={() => remove.mutate(rate.model)}>
                    Remove
                  </Button>
                </Td>
              </tr>
            ))}
          </tbody>
        </TableWrap>
      )}

      {models.length === 0 ? (
        <p className="text-xs text-gray-400">
          No cloud model has been called or configured yet, so there is nothing to price.
        </p>
      ) : (
        <div className="space-y-2">
          <div className="flex flex-wrap items-end gap-2">
            <Select
              fluid
              // A full row of its own: model ids are long.
              className="w-full"
              aria-label="Model"
              value={form.model}
              onChange={(e) => pick(e.target.value)}
            >
              <option value="">Choose a model…</option>
              {models.map((m) => (
                <option key={m.model} value={m.model}>
                  {m.model}
                  {m.rated ? " (priced)" : m.calls > 0 ? ` (${m.calls} calls, no price)` : " (configured, no price)"}
                </option>
              ))}
            </Select>
            <Input
              fluid
              className="w-24"
              aria-label="Price in, per million tokens"
              placeholder="In"
              inputMode="decimal"
              value={form.input}
              disabled={!form.model}
              onChange={(e) => setForm((f) => ({ ...f, input: e.target.value }))}
            />
            <Input
              fluid
              className="w-24"
              aria-label="Price out, per million tokens"
              placeholder="Out"
              inputMode="decimal"
              value={form.output}
              disabled={!form.model}
              onChange={(e) => setForm((f) => ({ ...f, output: e.target.value }))}
            />
            <Input
              fluid
              className="w-20"
              aria-label="Currency"
              placeholder="USD"
              value={form.currency}
              disabled={!form.model}
              onChange={(e) => setForm((f) => ({ ...f, currency: e.target.value }))}
            />
            <Button variant="secondary" disabled={!form.model || save.isPending} onClick={() => save.mutate()}>
              {picked?.rated ? "Update price" : "Add price"}
            </Button>
          </div>
          <p className="text-xs text-gray-400">{priceHint}</p>
        </div>
      )}
      {candidates && candidates.price_errors.length > 0 && (
        <p className="text-xs text-gray-400 mt-2">
          Could not read prices from {candidates.price_errors.join("; ")}. Type them instead.
        </p>
      )}
      {error && <p className="text-xs text-red-600 mt-2">{error}</p>}
    </div>
  );
}
