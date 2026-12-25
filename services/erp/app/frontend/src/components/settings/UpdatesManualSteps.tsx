import { useState } from "react";
import { Button } from "@/components/ui";
import { useToast } from "@/components/Toast";

/** The steps the Updates card cannot take itself (UPD-1 follow-up, the operator
 *  2026-11-06: "ich hätte gerne im erp eine kurze instruction-sektion mit den
 *  manuellen schritten, sonst muss ich jedes mal hierher zurückkommen").
 *
 *  Each command has a copy button, by the standing rule that anything typed on
 *  the server is pasted, not retyped (CLAUDE.md §3). The wording follows what
 *  was measured, not what is usual: `poweroff` and the power button rather than
 *  `reboot`, because a warm restart has hung this board three times
 *  (known-context.md → "Der the production box läuft durch"), while a cold start has
 *  always come back. The kernel round on 2026-11-06 went exactly this way. */

function Command({ text }: { text: string }) {
  const toast = useToast();
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      toast("Could not copy. Select the command and copy it by hand.", "error");
    }
  }

  return (
    <div className="flex items-center gap-2 min-w-0">
      {/* Wraps instead of truncating: on a phone four of these were cut to
          "bash ~/bf2/deploy/bf2-ho…", and a command you cannot read is not
          one you should paste into a root shell. */}
      <code className="min-w-0 flex-1 break-all rounded border border-border bg-card-raised px-2 py-1 font-mono text-xs text-gray-900">
        {text}
      </code>
      <Button size="sm" variant="ghost" onClick={copy} aria-label={`Copy: ${text}`}>
        {copied ? "Copied" : "Copy"}
      </Button>
    </div>
  );
}

function Step({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <li className="space-y-1.5">
      <p className="text-sm font-medium text-gray-900">{title}</p>
      {children}
    </li>
  );
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="text-xs text-gray-500">{children}</p>;
}

export default function UpdatesManualSteps() {
  return (
    <details className="group rounded-lg border border-border">
      <summary className="cursor-pointer select-none px-3 py-2 text-sm font-medium text-gray-700">
        Manual steps on the server
      </summary>
      <div className="space-y-4 border-t border-border px-3 py-3">
        <Note>
          Run these in a terminal on the server (as the user that runs the ERP, for example in the VS Code terminal). This
          page checks hourly, five minutes after the server starts and around updates started here.
          It does not see commands typed on the server until then; step 4 refreshes it at once.
        </Note>
        <ol className="list-decimal space-y-4 pl-5 marker:text-gray-500 marker:text-sm">
          <Step title="Install a kernel update (someone must be at the machine)">
            <Command text="sudo apt-get full-upgrade" />
            <Note>
              The button above runs a plain upgrade, which keeps new kernels back on purpose.
              Installing is safe at any time; the new kernel only runs after the restart below.
            </Note>
          </Step>
          <Step title="Restart cold, never warm">
            <Command text="sudo poweroff" />
            <Note>
              Wait until it is off, then press the power button. Do not use <code>sudo reboot</code>: a
              warm restart has hung this machine three times. If it hangs anyway or does not come
              back within five minutes, hold the power button until it is off (or pull the power
              cord for 60 seconds) and start it again.
            </Note>
          </Step>
          <Step title="Check that everything is back">
            <Command text="bash ~/bf2/deploy/bf2-host-audit.sh" />
            <Note>
              The section CVE-2026-98432 should say the kernel carries the fix. A finding about the
              time the box was down is expected after a restart and ages out by itself.
            </Note>
          </Step>
          <Step title="Refresh this page now">
            <Command text="bash ~/bf2/deploy/bf2-updates-status.sh" />
          </Step>
          <Step title="Remove old kernels and packages (optional)">
            <Command text="sudo apt autoremove" />
            <Note>Removes only what apt lists as no longer needed, never the running kernel.</Note>
          </Step>
          <Step title="Read the log of a run">
            <Command text="tail -n 50 /var/lib/bf2-updates/apt.log" />
            <Command text="tail -n 50 ~/bf2/updates/deploy.log" />
          </Step>
          <Step title="Deploy OpenBackoffice by hand">
            <Command text="bash ~/bf2/deploy.sh" />
            <Note>The same as the Update now button above.</Note>
          </Step>
        </ol>
      </div>
    </details>
  );
}
