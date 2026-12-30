import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { useEffect, useState } from "react";
import { Card, Input, Segmented, TOUCH_TARGET, cx } from "@/components/ui";
import { useInstanceBranding } from "@/lib/useInstanceBranding";
import type {
  NotificationDigest,
  NotificationSettings,
  NotificationSourceKey,
} from "@/lib/types";

/** What reaches the bell, and whether a digest reaches your inbox (23-A).
 *
 *  Lives on the profile because it belongs to the PERSON, like the theme and
 *  the text size (14-D): an admin cannot set another user's notifications, and
 *  should not be able to.
 *
 *  Mail and Streams are not offered. Both already count in the sidebar, and
 *  the operator’s rule (2026-08-01) is that the menu and the header never announce the
 *  same thing twice — so it is not a choice the user was denied, it is a
 *  duplicate that does not exist. */

const DIGEST_LABELS: Record<NotificationDigest, string> = {
  off: "Off",
  weekly_monday: "Monday morning",
};

const SOURCE_HINTS: Record<NotificationSourceKey, string> = {
  tasks: "Your own tasks, due today or already late",
  bookings: "Arrivals and departures in the next seven days",
  finance: "Overdue invoices either way, and scanned drafts to review",
  staff_inbox: "People waiting on an approval or a kiosk message",
  suggestions: "Notes {assistant} proposed, waiting for you to accept or dismiss",
  newsletter: "Website sign-ups that could not be read, and newsletter bounces",
  // UPD-1 (admins only). Missing here from 2026-11-01 to 2026-11-23, and the
  // lookup below had no fallback, so Settings → Profile crashed for every
  // admin. tests/test_notification_sources_in_frontend.py now holds this list
  // equal to the backend's SOURCES.
  updates: "New versions of the ERP or the machine, ready to install",
};

export default function NotificationSection() {
  const qc = useQueryClient();
  const { assistantName } = useInstanceBranding();
  const { data } = useQuery<NotificationSettings>({
    queryKey: ["notification-settings"],
    queryFn: () => api.get("/notifications/settings").then((r) => r.data),
    staleTime: 60_000,
  });

  const save = useMutation({
    mutationFn: (body: {
      sources: NotificationSourceKey[];
      digest: NotificationDigest;
      messenger_reminder?: string;
    }) =>
      api.put("/notifications/settings", body).then((r) => r.data),
    onSuccess: (fresh: NotificationSettings) => {
      qc.setQueryData(["notification-settings"], fresh);
      // The bell reads a different endpoint; without this it keeps showing a
      // source the user just switched off until the next poll.
      void qc.invalidateQueries({ queryKey: ["notifications"] });
    },
  });

  // BOT-1b (blueprint E101): the time is typed, so it is held locally and
  // saved when the field is left, not on every keystroke.
  const [reminderTime, setReminderTime] = useState("07:30");
  useEffect(() => {
    if (data && data.messenger_reminder !== "off") setReminderTime(data.messenger_reminder);
  }, [data]);

  if (!data) return null;

  const enabled = data.sources.filter((s) => s.enabled).map((s) => s.key);

  function toggle(key: NotificationSourceKey) {
    const next = enabled.includes(key)
      ? enabled.filter((k) => k !== key)
      : [...enabled, key];
    save.mutate({ sources: next, digest: data!.digest });
  }

  return (
    <Card className="p-4 md:p-6">
      <h3 className="text-base font-medium text-gray-900 mb-1">Notifications</h3>
      <p className="text-xs text-gray-400 mb-4">
        The bell shows what is true right now, not a history: an item disappears
        once the thing behind it is dealt with. Mail and Streams are not listed
        because they already count in the menu.
      </p>

      <dl className="space-y-3">
        {data.sources.map((source) => (
          <div
            key={source.key}
            className="flex items-center justify-between gap-4 flex-wrap py-2 border-t border-border"
          >
            <dt className="text-xs text-gray-500 min-w-0">
              {source.label}
              <span className="block text-xs text-gray-400 mt-0.5">
                {source.allowed
                  ? // A source this build does not know gets no hint, never a crash.
                    (SOURCE_HINTS[source.key] ?? "").replace("{assistant}", assistantName)
                  : "You do not have this module, so nothing would appear"}
              </span>
            </dt>
            <dd className="flex-shrink-0">
              {/* The floor goes on the LABEL, not on the box (23-D): a checkbox
                  is 16px and is meant to be, and the label is what a thumb
                  actually presses. Measured at 56x16 before this. */}
              <label className={cx("flex items-center gap-2 cursor-pointer", TOUCH_TARGET)}>
                <input
                  type="checkbox"
                  checked={source.enabled}
                  onChange={() => toggle(source.key)}
                  disabled={save.isPending}
                  className="w-4 h-4 rounded border-border-strong bg-card-raised text-accent-fill focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent-500"
                />
                <span className="text-xs text-gray-500">Show</span>
              </label>
            </dd>
          </div>
        ))}

        <div className="flex items-center justify-between gap-4 flex-wrap py-2 border-t border-border">
          <dt className="text-xs text-gray-500">
            Weekly email
            <span className="block text-xs text-gray-400 mt-0.5">
              One mail that opens the week. Nothing to report means nothing sent
            </span>
          </dt>
          <dd>
            <Segmented<NotificationDigest>
              ariaLabel="Weekly email digest"
              value={data.digest}
              onChange={(digest) => save.mutate({ sources: enabled, digest })}
              options={data.digest_choices.map((choice) => ({
                value: choice,
                label: DIGEST_LABELS[choice] ?? choice,
              }))}
            />
          </dd>
        </div>

        <div className="flex items-center justify-between gap-4 flex-wrap py-2 border-t border-border">
          <dt className="text-xs text-gray-500 min-w-0">
            Messenger morning list
            <span className="block text-xs text-gray-400 mt-0.5">
              Your tasks due today, sent by the messenger bot if you linked it (time of this
              installation). Missed while the bot was off, it comes until noon
            </span>
          </dt>
          <dd className="flex items-center gap-2">
            <Segmented<"on" | "off">
              ariaLabel="Messenger morning list"
              value={data.messenger_reminder === "off" ? "off" : "on"}
              onChange={(choice) =>
                save.mutate({
                  sources: enabled,
                  digest: data.digest,
                  messenger_reminder: choice === "off" ? "off" : reminderTime,
                })
              }
              options={[
                { value: "on", label: "On" },
                { value: "off", label: "Off" },
              ]}
            />
            {data.messenger_reminder !== "off" && (
              <Input
                dense
                type="time"
                aria-label="Time of the morning list"
                value={reminderTime}
                onChange={(e) => setReminderTime(e.target.value)}
                onBlur={() => {
                  if (/^\d{2}:\d{2}$/.test(reminderTime) && reminderTime !== data.messenger_reminder) {
                    save.mutate({ sources: enabled, digest: data.digest, messenger_reminder: reminderTime });
                  }
                }}
                disabled={save.isPending}
              />
            )}
          </dd>
        </div>
      </dl>

      {save.isError && (
        <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2 mt-3">
          Could not save that. Your last saved setting is back.
        </p>
      )}
    </Card>
  );
}
