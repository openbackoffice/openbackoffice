import { Modal } from "@/components/ui";

const KEYS: [string, string][] = [
  ["j / k", "Next or previous mail"],
  ["r", "Reply"],
  ["a", "Reply all"],
  ["f", "Forward"],
  ["#", "Move to Trash"],
  ["u", "Mark read or unread"],
  ["s", "Star"],
  ["c", "New mail"],
  ["/", "Search mail"],
  ["Ctrl + Enter", "Send"],
  ["Esc", "Close the reply, the draft stays"],
  ["?", "This list"],
];

export default function MailShortcuts({ onClose }: { onClose: () => void }) {
  return (
    <Modal title="Keyboard shortcuts" onClose={onClose}>
      <dl className="grid grid-cols-[auto_1fr] items-center gap-x-4 gap-y-2 text-sm">
        {KEYS.map(([key, what]) => (
          <div key={key} className="contents">
            <dt>
              <kbd className="inline-block min-w-8 rounded border border-border-strong bg-card-raised px-2 py-0.5 text-center font-sans text-xs font-medium text-gray-800">
                {key}
              </kbd>
            </dt>
            <dd className="text-gray-700">{what}</dd>
          </div>
        ))}
      </dl>
    </Modal>
  );
}
