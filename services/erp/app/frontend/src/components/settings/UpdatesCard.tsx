import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { formatDateTime } from "@/lib/datetime";
import { useToast } from "@/components/Toast";
import { Badge, Button, Card, CardBody, CardHeader, Modal, Skeleton } from "@/components/ui";
import type { HostUpdateRun, HostUpdates } from "@/lib/types";
import UpdatesManualSteps from "@/components/settings/UpdatesManualSteps";

/** Settings → Instance → Updates (UPD-1).
 *
 *  What there is to install on this machine, and a button for each of the two
 *  things the ERP may start: OS packages (`apt-get upgrade`, root on the host)
 *  and OpenBackoffice itself (`deploy.sh`). A reboot is never a button: this
 *  board hangs on a warm restart, so the page says "only with someone at the
 *  box" and leaves it there.
 *
 *  Starting is refused by the server unless the request comes from the LAN or
 *  over Tailscale; `start_refused` carries the reason so the buttons can say it
 *  instead of answering a click with 403. */

const QUERY_KEY = ["instance-updates"];
type Target = "apt" | "bf2";

const ON_SITE =
  "A restart happens only with someone at the machine. A warm restart has hung it three times; it needs a long press on the power button to come back.";

function errorText(err: unknown, fallback: string): string {
  return axios.isAxiosError(err) ? err.response?.data?.detail ?? fallback : fallback;
}

function RunLine({ run, label }: { run: HostUpdateRun; label: string }) {
  const at = (iso: string | null) => (iso ? formatDateTime(iso) : "");
  let line: React.ReactNode = null;
  switch (run.state) {
    case "requested":
      line = <Badge tone="info">Waiting for the server to start…</Badge>;
      break;
    case "running":
      line = <Badge tone="info">{label} running since {at(run.started_at)}</Badge>;
      break;
    case "done":
      line = <span className="text-xs text-gray-500">Last run {at(run.finished_at)}: done.</span>;
      break;
    case "failed":
      line = (
        <Badge tone="danger">
          Last run {at(run.finished_at ?? run.started_at)} failed
          {run.exit_code !== null ? ` (exit ${run.exit_code})` : ""}
        </Badge>
      );
      break;
    case "not_picked_up":
      line = (
        <Badge tone="warning">
          The server did not pick the request up. Are the update units installed on it?
        </Badge>
      );
      break;
  }
  if (!line && !run.log.length) return null;
  return (
    <div className="space-y-1">
      {line}
      {run.log.length > 0 && (
        <details className="text-xs text-gray-500">
          <summary className="cursor-pointer select-none">Log of the last run</summary>
          <pre className="mt-1 max-h-64 overflow-auto rounded border border-border bg-card-raised p-2 text-xs text-gray-700 whitespace-pre-wrap">
            {run.log.join("\n")}
          </pre>
        </details>
      )}
    </div>
  );
}

function ConfirmStart({
  target,
  data,
  onClose,
}: {
  target: Target;
  data: HostUpdates;
  onClose: () => void;
}) {
  const qc = useQueryClient();
  const toast = useToast();
  const [busy, setBusy] = useState(false);

  async function start() {
    setBusy(true);
    try {
      const { data: next } = await api.post<HostUpdates>(`/instance/updates/${target}`);
      qc.setQueryData(QUERY_KEY, next);
      toast(target === "apt" ? "Update requested. The server starts it in a moment." : "Update requested. The app will restart shortly.", "success");
      onClose();
    } catch (err) {
      toast(errorText(err, "Could not start the update."), "error");
    } finally {
      setBusy(false);
    }
  }

  const apt = data.apt;
  return (
    <Modal
      title={target === "apt" ? "Install operating system updates?" : "Update OpenBackoffice?"}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" onClick={start} disabled={busy}>
            {target === "apt" ? "Install now" : "Update now"}
          </Button>
        </>
      }
    >
      <div className="space-y-3 text-sm text-gray-700">
        {target === "apt" ? (
          <>
            <p>
              Installs {apt ? apt.security + apt.other : "the"} package update
              {apt && apt.security + apt.other === 1 ? "" : "s"}. Local configuration files are kept.
            </p>
            <p>
              If Docker is among them, every container restarts and this app is unreachable for about a
              minute. A Tailscale update drops remote connections for a few seconds.
            </p>
            <p>A new kernel is not installed from here, and the machine is never restarted.</p>
          </>
        ) : (
          <>
            <p>
              Deploys the newest version from main ({data.bf2?.behind ?? "?"} change
              {data.bf2?.behind === 1 ? "" : "s"}), exactly like a manual deploy.
            </p>
            <p>The app restarts during the update. This page reconnects by itself after a minute or two.</p>
          </>
        )}
      </div>
    </Modal>
  );
}

export default function UpdatesCard() {
  const [confirm, setConfirm] = useState<Target | null>(null);
  const { data, isError } = useQuery<HostUpdates>({
    queryKey: QUERY_KEY,
    queryFn: () => api.get("/instance/updates").then((r) => r.data),
    // Fast while something runs (the deploy takes this very API away for a
    // while, so errors are expected then and simply retried), slow otherwise.
    refetchInterval: (query) => {
      const d = query.state.data;
      const busy = d && Object.values(d.runs).some((r) => r.state === "requested" || r.state === "running");
      return busy ? 5_000 : 60_000;
    },
    retry: true,
  });

  if (!data) {
    return isError ? null : <Skeleton className="h-40" />;
  }

  const header = (
    <CardHeader
      title="Updates"
      subtitle={
        data.generated_at
          ? `Checked hourly on this machine. Last check ${formatDateTime(data.generated_at)}.`
          : "Checked hourly on this machine."
      }
    />
  );

  if (!data.configured) {
    return (
      <Card>
        {header}
        <CardBody>
          <p className="text-sm text-gray-500">
            Not set up on this machine. On the server, run{" "}
            <code className="text-xs">sudo bash ~/bf2/deploy/upd1-install.sh</code> once.
          </p>
        </CardBody>
      </Card>
    );
  }

  const { apt, bf2, runs } = data;
  const aptBusy = runs.apt.state === "requested" || runs.apt.state === "running";
  const bf2Busy = runs.bf2.state === "requested" || runs.bf2.state === "running";
  const installable = apt ? apt.security + apt.other : 0;
  // Two different states that used to share one sentence (and, with nothing
  // left to install, sat under an "Up to date" badge): a kernel apt has NOT
  // installed yet, and one that IS installed but does not run until a restart.
  const kernelWaiting = !!apt && apt.kernel > 0;
  const kernelInstalledNotRunning =
    !!apt &&
    !!apt.newest_installed_kernel &&
    !!apt.running_kernel &&
    apt.newest_installed_kernel !== apt.running_kernel;
  const restartNeeded = !!apt && (apt.reboot_required || kernelInstalledNotRunning);

  return (
    <Card>
      {header}
      <CardBody className="space-y-6">
        {data.stale && (
          <Badge tone="warning">
            This status is older than three hours. The hourly check on the server is not running.
          </Badge>
        )}
        {data.start_refused && <p className="text-xs text-gray-500">{data.start_refused}</p>}

        <section className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-gray-900">Operating system</h3>
            <Button
              variant="secondary"
              onClick={() => setConfirm("apt")}
              disabled={!!data.start_refused || aptBusy || installable === 0}
              title={data.start_refused ?? undefined}
            >
              Install updates
            </Button>
          </div>
          {!apt ? (
            <p className="text-sm text-gray-500">No package information yet.</p>
          ) : (
            <>
              <div className="flex flex-wrap gap-2">
                {installable === 0 && !kernelWaiting && !restartNeeded && <Badge tone="success">Up to date</Badge>}
                {apt.security > 0 && <Badge tone="danger">{apt.security} security</Badge>}
                {apt.other > 0 && <Badge tone="neutral">{apt.other} other</Badge>}
                {kernelWaiting && <Badge tone="warning">Kernel update waiting</Badge>}
                {restartNeeded && <Badge tone="warning">Restart needed, on site</Badge>}
                {!apt.ok && <Badge tone="warning">The package list could not be read</Badge>}
              </div>
              {apt.packages.length > 0 && (
                <details className="text-xs text-gray-500">
                  <summary className="cursor-pointer select-none">
                    {apt.packages.length} package{apt.packages.length === 1 ? "" : "s"}
                  </summary>
                  <ul className="mt-1 space-y-0.5">
                    {apt.packages.map((p) => (
                      <li key={p.name} className="flex flex-wrap gap-x-2">
                        <span className="text-gray-700">{p.name}</span>
                        <span>
                          {p.from_version} → {p.to_version}
                        </span>
                        {p.kind !== "other" && <span className="text-gray-400">{p.kind}</span>}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
              {kernelWaiting && !restartNeeded && (
                <p className="text-xs text-gray-500">
                  A new kernel is waiting. It is installed by hand, not from here, because it needs a
                  restart: see Manual steps below. Running kernel: {apt.running_kernel ?? "unknown"}.
                </p>
              )}
              {restartNeeded && (
                <p className="text-xs text-gray-500">
                  {kernelInstalledNotRunning
                    ? `Kernel ${apt.newest_installed_kernel} is installed; ${apt.running_kernel} still runs until the next restart. `
                    : `A restart is pending${apt.reboot_required_by.length ? ` (${apt.reboot_required_by.join(", ")})` : ""}. `}
                  {ON_SITE} The steps are under Manual steps below.
                </p>
              )}
            </>
          )}
          <RunLine run={runs.apt} label="Package update" />
        </section>

        <section className="space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-gray-900">OpenBackoffice</h3>
            <Button
              variant="secondary"
              onClick={() => setConfirm("bf2")}
              disabled={!!data.start_refused || bf2Busy || !bf2?.behind}
              title={data.start_refused ?? undefined}
            >
              Update now
            </Button>
          </div>
          {!bf2 ? (
            <p className="text-sm text-gray-500">No version information yet.</p>
          ) : !bf2.ok ? (
            <Badge tone="warning">Could not check for a new version: {bf2.error ?? "unknown error"}</Badge>
          ) : bf2.behind === 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone="success">Up to date</Badge>
              <span className="text-xs text-gray-500">{bf2.deployed?.slice(0, 7)}</span>
            </div>
          ) : (
            <>
              <p className="text-sm text-gray-700">
                {bf2.behind} new change{bf2.behind === 1 ? "" : "s"} on main. Running {bf2.deployed?.slice(0, 7)}.
              </p>
              <ul className="text-xs text-gray-500 space-y-0.5">
                {bf2.commits.map((c) => (
                  <li key={c.sha} className="truncate">
                    <span className="text-gray-400">{c.sha}</span> {c.subject}
                  </li>
                ))}
              </ul>
            </>
          )}
          <RunLine run={runs.bf2} label="Update" />
        </section>

        <UpdatesManualSteps />
      </CardBody>
      {confirm && <ConfirmStart target={confirm} data={data} onClose={() => setConfirm(null)} />}
    </Card>
  );
}
