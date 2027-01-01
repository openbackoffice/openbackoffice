import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Channel, ChannelMember } from "@/lib/types";
import { useAuth } from "@/contexts/AuthContext";
import { useToast } from "@/components/Toast";
import { useSelectableUsers } from "@/lib/useSelectableUsers";
import { formatDateTime } from "@/lib/datetime";
import { Badge, Button, Modal, Select } from "@/components/ui";

// Who is in this channel (Session 22-B, D132).
//
// The membership row means two different things depending on the channel, and
// this screen has to say which: in an OPEN channel it is a read marker that
// appeared the first time somebody looked, in a PRIVATE one it IS the
// permission. Presenting them identically would make "remove" look harmless in
// the one case where it takes access away.

export default function MembersModal({
  channel,
  onClose,
  onLeft,
}: {
  channel: Channel;
  onClose: () => void;
  /** The caller removed themselves — the page has to stop showing the channel
   *  if it was private, because the next read is a 403. */
  onLeft: () => void;
}) {
  const toast = useToast();
  const queryClient = useQueryClient();
  const { user } = useAuth();
  const users = useSelectableUsers();
  const [adding, setAdding] = useState("");
  const [busy, setBusy] = useState(false);

  const { data: members = [], isLoading, refetch } = useQuery<ChannelMember[]>({
    queryKey: ["channel-members", channel.id],
    queryFn: () => api.get(`/channels/${channel.id}/members`).then((r) => r.data),
  });

  const isChannelAdmin =
    channel.membership_role === "admin" || user?.role === "admin" || channel.created_by_user_id === user?.id;

  async function add() {
    if (adding === "" || busy) return;
    setBusy(true);
    try {
      await api.post(`/channels/${channel.id}/members`, { user_id: Number(adding), role: "member" });
      setAdding("");
      await refetch();
      queryClient.invalidateQueries({ queryKey: ["channels"] });
      toast("Member added.");
    } catch {
      toast("That member could not be added.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function setRole(member: ChannelMember, role: "member" | "admin") {
    setBusy(true);
    try {
      await api.post(`/channels/${channel.id}/members`, { user_id: member.user_id, role });
      await refetch();
    } catch {
      toast("That role could not be changed.", "error");
    } finally {
      setBusy(false);
    }
  }

  async function remove(member: ChannelMember) {
    const self = member.user_id === user?.id;
    const question = self
      ? channel.is_private
        ? "Leave this private channel? You will not be able to open it again unless someone adds you back."
        : "Leave this channel? You can come back at any time; it is open."
      : `Remove ${member.user_name ?? "this member"} from the channel?`;
    if (!window.confirm(question)) return;
    setBusy(true);
    try {
      await api.delete(`/channels/${channel.id}/members/${member.user_id}`);
      queryClient.invalidateQueries({ queryKey: ["channels"] });
      if (self) {
        onLeft();
        onClose();
        return;
      }
      await refetch();
    } catch {
      toast("That member could not be removed.", "error");
    } finally {
      setBusy(false);
    }
  }

  const memberIds = new Set(members.map((m) => m.user_id));
  const candidates = users.filter((candidate) => !memberIds.has(candidate.id));

  return (
    <Modal title={`Members of ${channel.name}`} onClose={onClose} wide>
      <div className="space-y-4">
        <p className="text-xs text-gray-400">
          {channel.is_private
            ? "This channel is private: this list is the access list."
            : "This channel is open: everyone with the module can read it, and a row appears here the first time somebody does."}
        </p>

        {isLoading ? (
          <p className="text-sm text-gray-400">Loading…</p>
        ) : (
          <ul className="divide-y divide-border border border-border rounded-lg">
            {members.map((member) => (
              <li key={member.user_id} className="flex items-center gap-2 px-3 py-2 flex-wrap">
                <span className="text-sm text-gray-900 min-w-0 truncate">
                  {member.user_name ?? `User ${member.user_id}`}
                </span>
                {member.role === "admin" && <Badge tone="accent">channel admin</Badge>}
                {member.user_id === user?.id && <Badge>you</Badge>}
                <div className="ml-auto flex flex-wrap items-center justify-end gap-2">
                  <span className="text-xs text-gray-400">
                    joined {formatDateTime(member.joined_at, { day: "2-digit", month: "short", year: "numeric" })}
                  </span>
                  {isChannelAdmin && member.user_id !== user?.id && (
                    <Button
                      size="sm"
                      variant="ghost"
                      disabled={busy}
                      onClick={() => setRole(member, member.role === "admin" ? "member" : "admin")}
                    >
                      {member.role === "admin" ? "Make member" : "Make admin"}
                    </Button>
                  )}
                  {(isChannelAdmin || member.user_id === user?.id) && (
                    <Button size="sm" variant="danger-ghost" disabled={busy} onClick={() => remove(member)}>
                      {member.user_id === user?.id ? "Leave" : "Remove"}
                    </Button>
                  )}
                </div>
              </li>
            ))}
            {members.length === 0 && (
              <li className="px-3 py-2 text-sm text-gray-400">Nobody has opened this channel yet.</li>
            )}
          </ul>
        )}

        {isChannelAdmin && (
          <div className="flex items-end gap-2">
            <div className="flex-1 min-w-0">
              <label htmlFor="add-member" className="block text-xs font-medium text-gray-500 mb-1.5">
                Add someone
              </label>
              <Select id="add-member" value={adding} onChange={(e) => setAdding(e.target.value)}>
                <option value="">Choose an account</option>
                {candidates.map((candidate) => (
                  <option key={candidate.id} value={candidate.id}>
                    {candidate.name}
                  </option>
                ))}
              </Select>
            </div>
            <Button variant="primary" onClick={add} disabled={adding === "" || busy}>
              Add
            </Button>
          </div>
        )}
      </div>
    </Modal>
  );
}
