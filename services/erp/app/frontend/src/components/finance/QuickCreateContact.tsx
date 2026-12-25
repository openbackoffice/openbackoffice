import { useState } from "react";
import axios from "axios";
import { api } from "@/lib/api";
import { useAuth } from "@/contexts/AuthContext";
import type { Person, Company } from "@/lib/types";
import { useTenants } from "@/components/TenantBadge";
import { Button, Input, Segmented, Select } from "@/components/ui";

/* Create the contact without leaving the invoice.
 *
 * Built for outgoing invoices in the 2026-07-13 round (item 4) and moved here
 * on 2026-07-28, when the operator hit the same wall from the other side: he scanned
 * a supplier invoice, wanted to add the supplier to the CRM on the spot, found
 * no way to, and carried on without a link. Incoming invoices need it at least
 * as much as outgoing ones — a new supplier is far more common than a new
 * customer.
 *
 * Shared rather than copied: two of these would drift on which fields they
 * offer, and the second copy is where the company badge would be forgotten. */
/** Everything a scanned letterhead can contribute. All optional: a photo of a
 *  handwritten note fills none of it, and the form still works. */
export interface ContactPrefill {
  email?: string | null;
  address?: string | null;
  vatNumber?: string | null;
  /** Company registration number. Added 2026-08-02 with the column that stores
   *  it: the CRM has had the field since Session 1, but nothing ever offered it
   *  here, so it was the one number still typed from the paper. */
  registration?: string | null;
  phone?: string | null;
}

export default function QuickCreateContact({
  initialName,
  prefill,
  tenantId: tenantIdProp,
  onCreated,
  onCancel,
}: {
  initialName: string;
  /** Read off the invoice by the scanner, so filing a new supplier is
   *  confirming what is on the page rather than retyping it. */
  prefill?: ContactPrefill;
  /** The company the document belongs to. Without it the new contact would get
   *  the creator's default badge, which is the same mistake the New-invoice
   *  form made until 2026-07-28. */
  tenantId?: string;
  onCreated: (type: "person" | "company", id: number, label: string) => void;
  onCancel: () => void;
}) {
  const { user } = useAuth();
  const tenants = useTenants();
  const nameParts = initialName.trim().split(/\s+/);
  const [type, setType] = useState<"person" | "company">("company");
  const [firstName, setFirstName] = useState(nameParts[0] ?? "");
  const [lastName, setLastName] = useState(nameParts.slice(1).join(" "));
  const [companyName, setCompanyName] = useState(initialName.trim());
  const [email, setEmail] = useState(prefill?.email ?? "");
  const [address, setAddress] = useState(prefill?.address ?? "");
  const [vatNumber, setVatNumber] = useState(prefill?.vatNumber ?? "");
  const [registration, setRegistration] = useState(prefill?.registration ?? "");
  const [phone, setPhone] = useState(prefill?.phone ?? "");
  const [tenantId, setTenantId] = useState(tenantIdProp || String(user?.default_tenant_id ?? ""));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canSave = type === "person" ? Boolean(firstName.trim() && lastName.trim()) : Boolean(companyName.trim());

  async function create() {
    setSaving(true);
    setError(null);
    try {
      if (type === "person") {
        const res = await api.post<Person>("/persons", {
          first_name: firstName.trim(),
          last_name: lastName.trim(),
          tenant_id: tenantId ? Number(tenantId) : null,
          primary_email: email.trim() || null,
          address: address.trim() || null,
          phone: phone.trim() || null,
        });
        onCreated("person", res.data.id, `${res.data.first_name} ${res.data.last_name}`);
      } else {
        const res = await api.post<Company>("/companies", {
          name: companyName.trim(),
          tenant_id: tenantId ? Number(tenantId) : null,
          primary_email: email.trim() || null,
          primary_address: address.trim() || null,
          vat_number: vatNumber.trim() || null,
          registration: registration.trim() || null,
          phone: phone.trim() || null,
        });
        onCreated("company", res.data.id, res.data.name);
      }
    } catch (err) {
      setError(
        axios.isAxiosError(err) && typeof err.response?.data?.detail === "string"
          ? err.response.data.detail
          : "Could not create the contact."
      );
      setSaving(false);
    }
  }

  return (
    <div className="border border-border rounded-lg p-3 mt-2 space-y-2 bg-card-raised">
      <div className="flex items-center justify-between gap-2">
        <p className="text-sm font-medium text-gray-700">Create contact</p>
        <Segmented
          value={type}
          options={[
            { value: "company", label: "Company" },
            { value: "person", label: "Person" },
          ]}
          onChange={setType}
          size="sm"
          ariaLabel="Contact type"
        />
      </div>
      {type === "person" ? (
        <div className="grid grid-cols-2 gap-2">
          <Input type="text" placeholder="First name *" value={firstName} onChange={(e) => setFirstName(e.target.value)} />
          <Input type="text" placeholder="Last name *" value={lastName} onChange={(e) => setLastName(e.target.value)} />
        </div>
      ) : (
        <Input type="text" placeholder="Company name *" value={companyName} onChange={(e) => setCompanyName(e.target.value)} />
      )}
      <div className="grid grid-cols-2 gap-2">
        <Input type="email" placeholder="Email" value={email} onChange={(e) => setEmail(e.target.value)} />
        <Input type="text" placeholder="Phone" value={phone} onChange={(e) => setPhone(e.target.value)} />
      </div>
      <Input type="text" placeholder="Address" value={address} onChange={(e) => setAddress(e.target.value)} />
      {/* Registration and VAT number describe an ORGANISATION, so they only
          appear for a company — a person has neither, and offering the boxes
          would be modelling the document instead of the world. */}
      {type === "company" && (
        <div className="grid grid-cols-2 gap-2">
          <Input type="text" placeholder="VAT number" value={vatNumber} onChange={(e) => setVatNumber(e.target.value)} />
          <Input type="text" placeholder="Registration no." value={registration} onChange={(e) => setRegistration(e.target.value)} />
        </div>
      )}
      <div className="grid grid-cols-2 gap-2">
        <Select value={tenantId} onChange={(e) => setTenantId(e.target.value)} title="Company badge for the new contact">
          {tenants.map((t) => (
            <option key={t.id} value={t.id}>{t.display_name}</option>
          ))}
        </Select>
      </div>
      {error && <p className="text-xs text-red-700 bg-red-50 border border-red-200 rounded px-2 py-1.5">{error}</p>}
      <div className="flex items-center justify-end gap-2">
        <Button size="sm" variant="ghost" onClick={onCancel}>Cancel</Button>
        <Button size="sm" variant="primary" onClick={create} disabled={saving || !canSave}>
          {saving ? "Creating…" : "Create and select"}
        </Button>
      </div>
    </div>
  );
}
