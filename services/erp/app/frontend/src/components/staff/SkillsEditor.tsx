import Icon from "@/components/Icon";
import { Button, Input } from "@/components/ui";
import type { SkillAcquired } from "@/lib/types";

// Skills the employee LEARNED here — Elton is picking up tiling and flooring.
// Decision D12 (the operator, 2026-07-16): maintained as it happens, NOT reconstructed at
// issuing time. Nobody remembers three years later what someone learned, and that gap
// is exactly what makes a Proof of Work Certificate worthless to the person holding
// it. Entering one takes ten seconds on the day it happens.
//
// The date is optional on purpose: "he learned tiling, no idea when" is still worth
// far more on a certificate than an empty list.

export default function SkillsEditor({
  skills,
  onChange,
}: {
  skills: SkillAcquired[];
  onChange: (next: SkillAcquired[]) => void;
}) {
  function update(i: number, patch: Partial<SkillAcquired>) {
    onChange(skills.map((s, idx) => (idx === i ? { ...s, ...patch } : s)));
  }

  return (
    <div className="space-y-2">
      {/* Both texts have a width to start from, so on a phone the note goes to the
          next line. As two tracks of a grid they were 58px wide there, six
          letters each (2026-12-31). `min-w-0`, because a long skill name would
          push the row, and with it the page, sideways (23-D). */}
      {skills.map((s, i) => (
        <div key={i} className="flex flex-wrap gap-2 items-start">
          <Input
            dense
            fluid
            className="min-w-0 grow basis-40"
            placeholder="Skill, e.g. Tiling"
            value={s.skill}
            onChange={(e) => update(i, { skill: e.target.value })}
          />
          <Input
            dense
            fluid
            type="date"
            className="w-36"
            value={s.acquired_on ?? ""}
            onChange={(e) => update(i, { acquired_on: e.target.value || null })}
          />
          <Input
            dense
            fluid
            className="min-w-0 grow basis-40"
            placeholder="Note (optional)"
            value={s.note ?? ""}
            onChange={(e) => update(i, { note: e.target.value || null })}
          />
          <Button
            variant="danger-ghost"
            size="sm"
            onClick={() => onChange(skills.filter((_, idx) => idx !== i))}
            aria-label="Remove skill"
          >
            <Icon name="close" inline />
          </Button>
        </div>
      ))}
      <Button type="button" variant="ghost" size="sm" icon="plus"
        onClick={() => onChange([...skills, { skill: "", acquired_on: null, note: null }])}>
        Add skill
      </Button>
      <p className="text-xs text-gray-400">
        What this person learned while working here. Add it when it happens; this is what
        the Proof of Work Certificate is built from.
      </p>
    </div>
  );
}
