import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import axios from "axios";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import { Button, Input } from "@/components/ui";

// Inline tag creation from the contact detail pages (the operator’s Test-Protokoll
// 2026-07-10, row 6: "Add Tag fehlt"). Backend POST /tags is admin-only, so
// the form only renders for admins.
export default function NewTagForm() {
  const { user } = useAuth();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  // Same starting colour as the backend default, and one that clears AA on the
  // dark surface these badges render on (see TagBadge's TAG_FALLBACK).
  const [color, setColor] = useState("#4b5563");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  if (user?.role !== "admin") return null;

  async function create() {
    if (!name.trim()) return;
    setSaving(true);
    setError(null);
    try {
      await api.post("/tags", { name: name.trim(), color });
      qc.invalidateQueries({ queryKey: ["tags"] });
      setName("");
      setOpen(false);
    } catch (err) {
      setError(
        axios.isAxiosError(err) && err.response?.status === 409
          ? "A tag with this name already exists."
          : "Could not create tag.",
      );
    } finally {
      setSaving(false);
    }
  }

  if (!open) {
    return (
      <Button size="sm" onClick={() => setOpen(true)}>
        New tag
      </Button>
    );
  }

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-2 flex-wrap">
        <Input
          dense
          fluid
          autoFocus
          type="text"
          placeholder="Tag name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") create();
          }}
          className="w-40"
        />
        {/* A native colour swatch, sized to match the dense field beside it.
            It carries no text, so it is styled here rather than through the
            field primitive. */}
        <input
          type="color"
          value={color}
          onChange={(e) => setColor(e.target.value)}
          className="w-7 h-7 p-0.5 bg-card-raised border border-border-strong rounded-lg cursor-pointer"
          title="Tag colour"
          aria-label="Tag colour"
        />
        <Button size="sm" variant="primary" onClick={create} disabled={saving || !name.trim()}>
          {saving ? "Saving…" : "Add"}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => {
            setOpen(false);
            setError(null);
          }}
        >
          Cancel
        </Button>
      </div>
      {error && <p className="text-xs text-red-700">{error}</p>}
    </div>
  );
}
