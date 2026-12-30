import { useQuery } from "@tanstack/react-query";
import { api } from "@/lib/api";
import type { Employee } from "@/lib/types";
import Icon from "@/components/Icon";
import { useToast } from "@/components/Toast";
import { SectionHeading } from "@/components/DetailPrimitives";
import { PrintPdfButton } from "@/components/PrintPdfButton";
import { fetchBlob } from "@/lib/staffFormat";

// HR / disciplinary forms (HR-1). Printed, filled in by hand, signed, scanned and
// linked under Documents like every other paper — nothing is stored per form.
// The catalogue comes from the backend so its order (the order a case moves
// through) and the warning validities live in one place.

type HrForm = {
  key: string;
  title: string;
  purpose: string;
  version: number;
  final: boolean;
  valid_months: number | null;
};

export default function HrFormsSection({ employee }: { employee: Employee }) {
  const toast = useToast();
  const { data: forms = [] } = useQuery<HrForm[]>({
    queryKey: ["staff-hr-forms"],
    queryFn: () => api.get("/staff/hr-forms").then((r) => r.data),
    staleTime: Infinity,
  });

  async function open(url: string, title: string) {
    try {
      await fetchBlob(url, { open: true });
    } catch {
      toast(`Could not open the ${title.toLowerCase()}.`, "error");
    }
  }

  return (
    <div className="space-y-2">
      <SectionHeading title="HR & disciplinary forms" />
      <p className="text-xs text-gray-400">
        Prefilled with this employee's name, position and ID. Record allegations as
        allegations, give the employee a chance to respond before any sanction, then
        link the signed scan above.
      </p>
      <ul className="border border-border rounded-lg divide-y divide-border bg-card">
        {forms.map((f) => {
          const url = `/staff/employees/${employee.id}/hr-forms/${f.key}/pdf`;
          return (
            <li key={f.key} className="px-3 py-2 flex items-start gap-2">
              <div className="flex-1 min-w-0">
                <button
                  onClick={() => open(url, f.title)}
                  className="text-xs text-accent-500 hover:underline text-left"
                >
                  {f.title} <Icon name="external" inline />
                </button>
                <p className="text-xs text-gray-400">{f.purpose}</p>
              </div>
              <PrintPdfButton url={url} label="" title={`Print the ${f.title.toLowerCase()}`} />
            </li>
          );
        })}
      </ul>
      {/* An applicant has no record yet, so the consent also exists blank —
          in the active company's letterhead. */}
      <p className="text-xs text-gray-400">
        For an applicant without a record:{" "}
        <button
          onClick={() => open("/staff/hr-forms/screening_consent/pdf", "Background Screening Consent")}
          className="text-accent-500 hover:underline"
        >
          blank Background Screening Consent <Icon name="external" inline />
        </button>
      </p>
    </div>
  );
}
