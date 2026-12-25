import { Button } from "@/components/ui";
import { useAuth } from "@/contexts/AuthContext";
import { useMeetingRecorder } from "@/components/meetings/MeetingRecorderProvider";

/** "Record meeting" for a contact page header (MEET-1 feedback A, the operator
 *  2026-10-16): on a phone the History card sits far below the danger zone, so
 *  the button that starts the most phone-bound action on the page was the
 *  hardest one to reach. Same rule as the History card's button: only for
 *  Contacts `manage`, because the server refuses the upload otherwise — after
 *  the meeting, which is the worst moment to find out. */
export default function RecordMeetingButton({
  type,
  id,
  label,
}: {
  type: "person" | "company";
  id: number;
  label: string;
}) {
  const { can } = useAuth();
  const { openRecorder, recording } = useMeetingRecorder();
  if (!can("contacts", "manage")) return null;
  return (
    <Button
      disabled={recording}
      title={recording ? "A meeting is already being recorded." : undefined}
      onClick={() => openRecorder({ type, id, label })}
    >
      Record meeting
    </Button>
  );
}
