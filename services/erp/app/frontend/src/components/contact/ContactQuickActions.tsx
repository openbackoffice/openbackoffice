import { Link } from "react-router-dom";
import { useAuth } from "@/contexts/AuthContext";
import { Button } from "@/components/ui";

// "auf kontakt-crm-ebene: new invoice, new email" (the operator’s extra round,
// 2026-07-29). The two things you actually want to DO with a contact, one click
// from the contact itself instead of a trip through Finance or Mail and a
// search for the name you were just looking at.
//
// Plain links, not handlers: both targets already know how to start from a
// prefill (?person= on the invoice form, ?compose=1&to= on the mail page), so
// this stays a navigation and the two modules keep owning their own screens.
//
// Rights are checked at "manage" level: these buttons START something. Read-only
// access to Finance should not offer to write an invoice. The target route
// checks again — hiding a button is never the permission (Session 12).

export default function ContactQuickActions({
  kind,
  id,
  name,
  email,
}: {
  kind: "person" | "company";
  id: number;
  name: string;
  email: string | null;
}) {
  const { can } = useAuth();
  const invoiceHref =
    `/finance/invoices/new?${kind}=${id}&name=${encodeURIComponent(name)}`;
  const mailHref = `/mail?compose=1${email ? `&to=${encodeURIComponent(email)}` : ""}`;

  if (!can("finance", "manage") && !can("mail", "manage")) return null;

  return (
    <>
      {/* Link wrapping Button — the pattern the finance list already uses; the
          Button primitive renders a <button> and is not polymorphic. */}
      {can("mail", "manage") && (
        <Link to={mailHref}><Button>New email</Button></Link>
      )}
      {can("finance", "manage") && (
        <Link to={invoiceHref}><Button>New invoice</Button></Link>
      )}
    </>
  );
}
