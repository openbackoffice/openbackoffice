import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import { Badge, Button, Input } from "@/components/ui";
import type { ContactRef } from "@/lib/taskFormat";

// Search persons + companies to link a task to a CRM contact.
export default function ContactPicker({ value, onChange }: { value: ContactRef; onChange: (v: ContactRef) => void }) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);

  const { data: persons = [] } = useQuery({
    queryKey: ["contact-picker-persons", query],
    queryFn: () => api.get("/persons", { params: { search: query } }).then((r) => r.data),
    enabled: open && query.length >= 2,
  });
  const { data: companies = [] } = useQuery({
    queryKey: ["contact-picker-companies", query],
    queryFn: () => api.get("/companies", { params: { search: query } }).then((r) => r.data),
    enabled: open && query.length >= 2,
  });

  if (value) {
    return (
      <div className="flex items-center gap-2 min-w-0">
        <span className="text-sm bg-gray-100 text-gray-700 px-2 py-1 rounded-lg truncate">{value.label}</span>
        <Button variant="ghost" size="sm" onClick={() => onChange(null)} className="flex-shrink-0">
          Remove
        </Button>
      </div>
    );
  }

  return (
    <div className="relative">
      <Input
        type="text"
        placeholder="Search a person or company to link…"
        value={query}
        onChange={(e) => { setQuery(e.target.value); setOpen(true); }}
        onFocus={() => setOpen(true)}
      />
      {open && query.length >= 2 && (persons.length > 0 || companies.length > 0) && (
        <>
          <div className="fixed inset-0 z-10" onClick={() => setOpen(false)} />
          <div className="absolute left-0 right-0 mt-1 bg-card border border-border rounded-lg shadow-overlay z-20 max-h-52 overflow-y-auto">
            {persons.map((p: { id: number; first_name: string; last_name: string }) => (
              <button
                key={`p-${p.id}`}
                type="button"
                onClick={() => {
                  onChange({ id: p.id, type: "person", label: `${p.first_name} ${p.last_name}` });
                  setQuery(""); setOpen(false);
                }}
                className="w-full max-md:min-h-[44px] text-left px-3 py-1.5 text-sm hover:bg-gray-100 flex items-center gap-2"
              >
                <Badge tone="neutral">Person</Badge> <span className="truncate">{p.first_name} {p.last_name}</span>
              </button>
            ))}
            {companies.map((c: { id: number; name: string }) => (
              <button
                key={`c-${c.id}`}
                type="button"
                onClick={() => {
                  onChange({ id: c.id, type: "company", label: c.name });
                  setQuery(""); setOpen(false);
                }}
                className="w-full max-md:min-h-[44px] text-left px-3 py-1.5 text-sm hover:bg-gray-100 flex items-center gap-2"
              >
                <Badge tone="neutral">Company</Badge> <span className="truncate">{c.name}</span>
              </button>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
