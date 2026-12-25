import type { FieldOrigin, OnboardingDraft } from "@/lib/types";

/**
 * What a document scan may do to an onboarding draft.
 *
 * THE RULE, in one line: a scan fills what is empty and OFFERS what disagrees.
 *
 * It exists because three writers fill one draft — the office pre-fills, the
 * scan reads, the person types — and the wizard puts the ID photo FIRST so that
 * most of the typing disappears. That reordering is what makes the wizard fast,
 * and it is also what would have made silent overwriting dangerous: more
 * pre-filled values for a blurry photo to quietly replace, and a reviewer who
 * cannot tell the difference afterwards.
 *
 * So the scan never wins by default. Same shape as the HR review one level up:
 * the system prepares, a human decides.
 *
 * Pulled out of the component because it is the whole rule and deserves a test —
 * a browser run cannot produce a genuine OCR disagreement without a real ID
 * document, so this is where the branch gets exercised.
 */

export interface ScanConflict {
  field: string;
  existing: string;
  scanned: string;
  /** Changes what can honestly be said: "The office has" vs "You entered". */
  existingOrigin: FieldOrigin;
}

export interface ScanMerge {
  /** Safe to apply straight away — these boxes were empty. */
  fills: OnboardingDraft;
  /** Needs a person: both values are shown and one is chosen. */
  conflicts: ScanConflict[];
}

export function splitScanResult(
  scanned: OnboardingDraft,
  draft: OnboardingDraft,
  origin: Record<string, FieldOrigin>,
): ScanMerge {
  const fills: Record<string, unknown> = {};
  const conflicts: ScanConflict[] = [];

  for (const [field, raw] of Object.entries(scanned)) {
    const value = String(raw ?? "").trim();
    if (!value) continue;                       // the model declined to guess
    const existing = String(
      (draft as Record<string, unknown>)[field] ?? "",
    ).trim();

    if (!existing) {
      fills[field] = raw;
    } else if (existing !== value) {
      conflicts.push({
        field,
        existing,
        scanned: value,
        // Unknown provenance reads as "typed": it is the assumption that
        // protects the person's own input, and the wording it produces ("You
        // entered") is the safer thing to be wrong about.
        existingOrigin: origin[field] ?? "typed",
      });
    }
    // Equal values need neither — the photo agrees with what is there.
  }
  return { fills: fills as OnboardingDraft, conflicts };
}
