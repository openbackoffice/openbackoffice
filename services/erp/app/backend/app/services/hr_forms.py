"""HR / disciplinary forms (HR-1, 2026-09-28).

The paper side of the disciplinary chain the Code of Conduct and the Disciplinary
Code describe: rule -> incident -> explanation -> hearing -> finding -> sanction ->
record. The two policies themselves are Word documents the operator keeps in OneDrive
(they change by editing text, not by deploying code); the FORMS live here because
they repeat per employee and are worth prefilling.

Nothing is stored. A form renders live — prefilled from the employee record, or
blank for a case that has no record yet (an applicant) — and the filled-in,
signed scan is linked into the personnel file like every other document (D166,
link-only). A form therefore never needs a migration, and a wording fix reaches
the next printout without touching a single row.

Bumping `version` is how a changed form stays traceable: the footer prints it, so
a signed sheet in a file says which wording the employee saw.
"""
from dataclasses import asdict, dataclass
from typing import Optional


@dataclass(frozen=True)
class HrForm:
    key: str
    title: str
    purpose: str
    template: str
    version: int = 1
    # Only the warnings use these; kept on the registry so the sheet and the
    # outcome record cannot disagree about how long a warning lasts.
    final: bool = False
    valid_months: Optional[int] = None

    def public(self) -> dict:
        d = asdict(self)
        d.pop("template")
        return d


# Order = the order a case moves through. The UI lists them this way.
# Warning validity: 6 / 12 months, the operator 2026-09-28.
FORMS: tuple[HrForm, ...] = (
    HrForm("incident_report", "Incident Report",
           "Record what happened — facts, witnesses, evidence. Allegations stay allegations.",
           "hr/incident_report.html.jinja"),
    HrForm("request_for_explanation", "Request for Written Explanation",
           "Ask the employee for their side before deciding anything. Not a warning.",
           "hr/request_for_explanation.html.jinja"),
    HrForm("absence_ultimatum", "Absence — Instruction to Return to Work",
           "Unexplained absence: return or make contact by a set date. Needed before any "
           "dismissal for desertion.",
           "hr/absence_ultimatum.html.jinja"),
    HrForm("precautionary_suspension", "Notice of Precautionary Suspension",
           "Keep someone away from work during an investigation. Always on full pay; not a sanction.",
           "hr/precautionary_suspension.html.jinja"),
    HrForm("notice_of_hearing", "Notice to Attend Disciplinary Enquiry",
           "Allegations, date and the employee's rights. At least 48 hours' notice.",
           "hr/notice_of_hearing.html.jinja"),
    HrForm("hearing_outcome", "Disciplinary Enquiry — Record and Outcome",
           "Minutes of the enquiry: evidence, finding, mitigating factors, sanction.",
           "hr/hearing_outcome.html.jinja"),
    HrForm("written_warning", "Written Warning",
           "Valid 6 months.",
           "hr/warning.html.jinja", valid_months=6),
    HrForm("final_written_warning", "Final Written Warning",
           "Valid 12 months. Further misconduct may lead to dismissal.",
           "hr/warning.html.jinja", final=True, valid_months=12),
    HrForm("dismissal_letter", "Notice of Dismissal",
           "After an enquiry. States the CCMA route (30 days).",
           "hr/dismissal_letter.html.jinja"),
    HrForm("policy_acknowledgement", "Acknowledgement of Workplace Policies",
           "Employee confirms receiving the Code of Conduct and Disciplinary Code.",
           "hr/policy_acknowledgement.html.jinja"),
    HrForm("screening_consent", "Background Screening Consent",
           "POPIA consent before reference or criminal-record checks on an applicant.",
           "hr/screening_consent.html.jinja"),
)

BY_KEY: dict[str, HrForm] = {f.key: f for f in FORMS}
