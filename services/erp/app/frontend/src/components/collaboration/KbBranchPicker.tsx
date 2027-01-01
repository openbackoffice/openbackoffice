import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { KbBranch } from "@/lib/types";
import { cx, Input, Segmented } from "@/components/ui";

// Choosing a whole branch of the knowledge base to pin (Session 22-C, D146).
//
// Two tabs because the operator needs two things and they are not the same thing:
// "für den accounting stream muss ich den gesamten accounting-ordnerzweig
// auswählen können" — a folder, mirroring what OneDrive syncs — and, for town
// planning, several subjects that cut across folders, which is what the curated
// topics from Session 19 already are.
//
// The file count is shown on every row because it is what will be indexed, and
// because pinning a folder of 1 200 files should not be a surprise.

const TABS: { value: "folder" | "topic"; label: string }[] = [
  { value: "folder", label: "Folders" },
  { value: "topic", label: "Topics" },
];

export default function KbBranchPicker({
  onPick,
}: {
  onPick: (branch: KbBranch) => void;
}) {
  const [kind, setKind] = useState<"folder" | "topic">("folder");
  const [query, setQuery] = useState("");
  const [picked, setPicked] = useState<string | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["kb-branches", kind],
    queryFn: async () => {
      const { data } = await api.get<KbBranch[]>("/channels/kb-branches", {
        params: { kind },
      });
      return data;
    },
  });

  const needle = query.trim().toLowerCase();
  const rows = (data ?? []).filter(
    (branch) =>
      needle === "" ||
      branch.label.toLowerCase().includes(needle) ||
      branch.path.toLowerCase().includes(needle),
  );

  return (
    <div className="space-y-3">
      <Segmented
        ariaLabel="Branch kind"
        value={kind}
        options={TABS}
        onChange={(value) => {
          setKind(value);
          setPicked(null);
        }}
      />
      <Input
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={kind === "folder" ? "Filter folders" : "Filter topics"}
        aria-label="Filter branches"
      />

      {isLoading ? (
        <p className="text-sm text-gray-400 py-2">Reading the knowledge base…</p>
      ) : rows.length === 0 ? (
        <p className="text-sm text-gray-400 py-2">
          Nothing matches. The knowledge base syncs from OneDrive once a day, so a
          folder added today may not be here yet.
        </p>
      ) : (
        <ul className="max-h-64 overflow-y-auto divide-y divide-border border border-border rounded-lg">
          {rows.map((branch) => {
            const isPicked = picked === branch.ref;
            // Indented by nesting level (22-C walkthrough, c4: the operator could not
            // find Accounting and Town Planning in a flat list of 52 equal rows,
            // even though both were in it). The tree is the navigation.
            const indent = kind === "folder" ? Math.min(branch.depth, 3) * 14 : 0;
            return (
              <li key={branch.ref}>
                <button
                  type="button"
                  onClick={() => {
                    setPicked(branch.ref);
                    onPick(branch);
                  }}
                  aria-pressed={isPicked}
                  className={cx(
                    "w-full max-md:min-h-[44px] text-left px-3 py-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500",
                    isPicked ? "bg-card-raised" : "hover:bg-gray-100",
                  )}
                >
                  <span
                    className="flex items-baseline justify-between gap-3"
                    style={{ paddingLeft: indent }}
                  >
                    <span className="text-sm text-gray-900 truncate">
                      {branch.depth > 0 && (
                        <span aria-hidden className="text-gray-400">
                          └&nbsp;
                        </span>
                      )}
                      {branch.label}
                    </span>
                    <span className="text-xs text-gray-400 shrink-0">
                      {branch.file_count} {branch.file_count === 1 ? "file" : "files"}
                    </span>
                  </span>
                  <span
                    className="block text-xs text-gray-400 truncate"
                    style={{ paddingLeft: indent }}
                  >
                    {branch.path || "—"}
                    {branch.curated && " · curated topic"}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
