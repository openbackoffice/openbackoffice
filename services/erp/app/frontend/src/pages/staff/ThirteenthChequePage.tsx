import { useState } from "react";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { ThirteenthChequeRound, ThirteenthChequeRoundItem } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { StaffShell } from "@/components/staff/StaffNav";
import { EmploymentTypeBadge } from "@/components/staff/StaffBadges";
import { Badge, Button, Card, CardBody, CardHeader, EmptyState, Field, Input, Select, Stat } from "@/components/ui";
import { formatDate } from "@/lib/staffFormat";
import { formatWithSign } from "@/lib/regional";
import { useActiveCompany } from "@/lib/jurisdiction";

// The 13th cheque December round (Session 4d, decision D2). One screen for the
// whole company, because it is one budget decision across everyone — not eleven
// decisions scattered over the year. Reviews moved to each employee's hire-date
// anniversary, which is why this had to leave the review form.
//
// A row with no decision is "not decided yet"; an amount of 0 is a real,
// recorded decision. The two must stay distinguishable or the round can't tell
// what is still open.

function Row({ item, year, onSaved }: {
  item: ThirteenthChequeRoundItem; year: number; onSaved: () => void;
}) {
  const { can } = useAuth();
  const toast = useToast();
  const { currency } = useActiveCompany();
  // Working the December round is `staff: manage`, not admin (2026-09-18 round).
  const canDecide = can("staff", "manage");
  const [amount, setAmount] = useState(item.decision?.amount ?? "");
  const [note, setNote] = useState(item.decision?.note ?? "");
  const [saving, setSaving] = useState(false);

  const cap = item.salary_amount ? Number(item.salary_amount) : null;
  const overCap = cap !== null && amount !== "" && Number(amount) > cap;

  async function save() {
    setSaving(true);
    try {
      await api.put(`/staff/thirteenth-cheque/${item.employee_id}`, {
        amount: amount || "0",
        note: note || null,
      }, { params: { year } });
      toast(`Decision recorded for ${item.employee_name}.`);
      onSaved();
    } catch (err) {
      const detail = (err as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
      toast(detail ?? "Could not save the decision.", "error");
    } finally {
      setSaving(false);
    }
  }

  return (
    <li className="px-4 py-3 grid grid-cols-1 md:grid-cols-12 gap-3 items-start">
      <div className="md:col-span-4 space-y-1">
        <Link to={`/staff/${item.employee_id}`} className="text-sm font-medium text-gray-900 hover:text-accent-500">
          {item.employee_name}
        </Link>
        <div className="flex items-center gap-2">
          <EmploymentTypeBadge type={item.employment_type} />
          {item.decision ? (
            <Badge tone="success">Decided</Badge>
          ) : (
            <Badge tone="neutral">Open</Badge>
          )}
        </div>
        <p className="text-xs text-gray-400">
          {cap !== null ? `Cap: ${formatWithSign(item.salary_amount, currency)} (one monthly salary)` : "No salary on file, so no cap to check"}
        </p>
      </div>

      <div className="md:col-span-3">
        <Field label={`Amount (${currency})`} error={overCap ? "Above one monthly salary. That's the cap." : undefined}>
          <Input
            type="number" min="0" step="0.01" disabled={!canDecide || saving}
            value={amount} onChange={(e) => setAmount(e.target.value)}
            className={overCap ? "border-red-400" : undefined}
          />
        </Field>
      </div>

      <div className="md:col-span-4">
        <Field label="Note" hint={item.decision ? `Last decided ${formatDate(item.decision.decided_at)}` : undefined}>
          <Input
            type="text" disabled={!canDecide || saving}
            value={note} onChange={(e) => setNote(e.target.value)}
          />
        </Field>
      </div>

      <div className="md:col-span-1 md:pt-6">
        {canDecide && (
          <Button variant="primary" size="sm" onClick={save} disabled={saving || overCap} className="w-full">
            Save
          </Button>
        )}
      </div>
    </li>
  );
}

export default function ThirteenthChequePage() {
  const qc = useQueryClient();
  const { currency } = useActiveCompany();
  const [year, setYear] = useState(new Date().getFullYear());

  const key = ["thirteenth-cheque", year];
  const { data: round, isLoading } = useQuery<ThirteenthChequeRound>({
    queryKey: key,
    queryFn: () => api.get("/staff/thirteenth-cheque", { params: { year } }).then((r) => r.data),
  });

  const currentYear = new Date().getFullYear();
  const years = [currentYear - 1, currentYear, currentYear + 1];
  const open = round?.items.filter((i) => !i.decision).length ?? 0;

  return (
    <StaffShell
      actions={
        <Select dense value={year} onChange={(e) => setYear(Number(e.target.value))} aria-label="Round year">
          {years.map((y) => <option key={y} value={y}>{y}</option>)}
        </Select>
      }
    >
      <Card>
        <CardHeader
          title={`13th cheque, December round ${year}`}
          subtitle="Discretionary, decided once a year for everyone, capped at one monthly salary. Recording 0 is a decision; leaving a row untouched is not."
        />
        <CardBody>
          {isLoading || !round ? (
            <p className="py-8 text-center text-sm text-gray-400">Loading…</p>
          ) : round.items.length === 0 ? (
            <EmptyState title="No active employees for this company." />
          ) : (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-4 max-w-md">
                <Stat label={`Total ${year}`} value={formatWithSign(round.total_amount, currency)} size="sm" />
                <Stat label="Still open" value={`${open} of ${round.items.length}`} size="sm" />
              </div>

              <ul className="divide-y divide-border border border-border rounded-xl bg-card">
                {round.items.map((item) => (
                  <Row
                    key={item.employee_id}
                    item={item}
                    year={year}
                    onSaved={() => qc.invalidateQueries({ queryKey: key })}
                  />
                ))}
              </ul>
            </div>
          )}
        </CardBody>
      </Card>
    </StaffShell>
  );
}
