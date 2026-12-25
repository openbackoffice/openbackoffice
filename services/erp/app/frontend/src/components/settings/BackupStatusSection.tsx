import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { Badge, Skeleton } from "@/components/ui";

/**
 * How the nightly backup is doing, without an SSH session.
 *
 * There is no "Back up now" button, and that is a decision rather than an
 * omission (the operator’s scope-sync choice, 24-PRE-2). The backup script runs on the
 * host and reaches Postgres through `docker exec`; for this container to start
 * it, it would need the Docker socket, which is root on the box handed to a web
 * process. The question the panel is actually asked is "is it still running",
 * and that it can answer.
 *
 * Nothing here is a path, a download or a key. The backend mounts the status
 * directory read-only and does not mount the backups at all, so the panel is a
 * summary by construction and not by restraint.
 */

interface BackupChain {
  key: string;
  label: string;
  present: boolean;
  file: string | null;
  at: string | null;
  age_hours: number | null;
  stale: boolean;
  bytes: number | null;
  encrypted: boolean;
  /** Uploaded files only, since NIGHT-2: a weekly full archive and nightly
   *  differentials. For a diff, `base_*` is the full it needs to restore. */
  kind: "full" | "diff" | null;
  base_file: string | null;
  base_at: string | null;
  base_bytes: number | null;
}

/** The script writes a full after 7 days; the host audit flags one past 9. */
const FULL_STALE_AFTER_DAYS = 9;

function daysSince(iso: string | null): number | null {
  if (!iso) return null;
  return (Date.now() - new Date(iso).getTime()) / 86_400_000;
}

interface BackupStatus {
  available: boolean;
  detail: string;
  ran_at: string | null;
  outcome: string | null;
  warnings: number;
  encryption: boolean;
  retain_days: number | null;
  stale_after_hours: number;
  chains: BackupChain[];
}

function humanSize(bytes: number | null): string {
  if (bytes === null) return "";
  const units = ["B", "KB", "MB", "GB"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value < 10 && unit > 0 ? value.toFixed(1) : Math.round(value)} ${units[unit]}`;
}

function humanAge(hours: number | null): string {
  if (hours === null) return "never";
  if (hours < 1) return "under an hour ago";
  if (hours < 48) return `${Math.round(hours)}h ago`;
  return `${Math.round(hours / 24)} days ago`;
}

const OUTCOME_TONE: Record<string, "success" | "warning" | "danger"> = {
  ok: "success",
  partial: "warning",
  failed: "danger",
};

const OUTCOME_LABEL: Record<string, string> = {
  ok: "Complete",
  partial: "Partial",
  failed: "Failed",
};

export default function BackupStatusSection() {
  const { data, isLoading } = useQuery<BackupStatus>({
    queryKey: ["backup-status"],
    queryFn: () => api.get("/settings/backup-status").then((r) => r.data),
    // The chain runs once a night; refetching on every focus would be noise.
    staleTime: 5 * 60_000,
  });

  return (
    <div className="space-y-3">
      <div>
        <h3 className="text-base font-medium text-gray-900">Backup</h3>
        <p className="text-xs text-gray-500 mt-1">
          The nightly chain on the host: database, uploaded files, the
          supplier-invoice mirror and the stack configuration, encrypted and
          copied to OneDrive. Read-only here — starting a run needs a shell on
          the box, deliberately.
        </p>
      </div>

      {isLoading && <Skeleton className="h-24" />}

      {data && !data.available && (
        <p className="text-xs text-gray-500 bg-card-raised border border-border rounded-lg px-3 py-2">
          {data.detail}
        </p>
      )}

      {data?.available && (
        <>
          <div className="flex items-center gap-2 flex-wrap">
            {data.outcome && (
              <Badge tone={OUTCOME_TONE[data.outcome] ?? "neutral"}>
                {OUTCOME_LABEL[data.outcome] ?? data.outcome}
              </Badge>
            )}
            <span className="text-xs text-gray-500">
              last run {data.ran_at ? formatDateTime(data.ran_at) : "unknown"}
            </span>
            {data.warnings > 0 && (
              <span className="text-xs text-amber-700">
                {data.warnings} warning{data.warnings === 1 ? "" : "s"}
              </span>
            )}
            <Badge tone={data.encryption ? "success" : "danger"}>
              {data.encryption ? "Encrypted" : "NOT encrypted"}
            </Badge>
          </div>

          <ul className="space-y-1.5">
            {data.chains.map((c) => (
              <li
                key={c.key}
                className="flex items-baseline gap-2 flex-wrap text-xs border-b border-border last:border-0 pb-1.5 last:pb-0"
              >
                <span className="text-gray-700 font-medium break-words max-md:basis-full">
                  {c.label}
                </span>
                {c.present ? (
                  <>
                    <span className={c.stale ? "text-amber-700" : "text-gray-500"}>
                      {humanAge(c.age_hours)}
                    </span>
                    <span className="text-gray-400">·</span>
                    <span className="text-gray-500">
                      {humanSize(c.bytes)}
                      {c.kind === "full" && " full archive"}
                      {c.kind === "diff" && " changes"}
                    </span>
                    {c.kind === "diff" && c.base_at && (
                      <span
                        className={
                          (daysSince(c.base_at) ?? 0) > FULL_STALE_AFTER_DAYS
                            ? "text-amber-700"
                            : "text-gray-500"
                        }
                      >
                        since the full archive of{" "}
                        {formatDateTime(c.base_at, {
                          day: "numeric",
                          month: "short",
                        })}{" "}
                        ({humanSize(c.base_bytes)})
                      </span>
                    )}
                    {!c.encrypted && <Badge tone="warning">plaintext</Badge>}
                    {c.stale && <Badge tone="warning">stale</Badge>}
                  </>
                ) : (
                  <span className="text-gray-500">nothing archived</span>
                )}
              </li>
            ))}
          </ul>

          <p className="text-xs text-gray-400">
            {data.retain_days ?? 7} nights can be restored from the box; uploaded
            files are archived in full once a week and as changes in between. Anything
            older than {data.stale_after_hours} hours is flagged here and by the
            host audit. The decryption key exists only in the operator's
            password manager, by design, and is never shown or stored on the server.
          </p>
        </>
      )}
    </div>
  );
}
