export interface Tag {
  id: number;
  name: string;
  color: string | null;
}

export interface Person {
  id: number;
  tenant_id: number;
  first_name: string;
  last_name: string;
  birthday: string | null;
  show_birthday_in_calendar: boolean;
  primary_email: string | null;
  secondary_email: string | null;
  phone: string | null;
  phone_secondary: string | null;
  address: string | null;
  /** FB2 — for the one-person "companies" like a landscape gardener where
   *  opening a Company row would be more paperwork than the contact ever
   *  gets, but a job title still belongs on the record. Free text. */
  website: string | null;
  profession: string | null;
  bank_name: string | null;
  bank_account_holder: string | null;
  bank_account_number: string | null;
  bank_branch_code: string | null;
  bank_swift_bic: string | null;
  /** The whole-contact analogue of `crm_notes.document_url`: one link to the
   *  shared OneDrive folder where correspondence, contracts and receipts live. */
  onedrive_folder_url: string | null;
  notes: string | null;
  is_archived: boolean;
  /** GS-1: language for guest mails and guest-site links. */
  language: GuestLanguage;
  created_at: string;
  updated_at: string;
  tags: Tag[];
  /** Which companies this person belongs to, for the contact card. The full
   *  affiliation (dates, notes) lives on the detail page. */
  companies: CompanyRef[];
  /** When anything last happened on this contact (FB8) — note, mail, invoice,
   *  task, booking or document. NOT `updated_at`, which only moves when
   *  somebody saves the edit mask and therefore misses all six.
   *
   *  LIST ONLY: a single GET leaves these null, because the detail page shows
   *  the full history a section further down. */
  last_activity_at: string | null;
  last_activity_kind: ActivityKind | null;
  /** Preview text. Only notes carry one today — the other sources feed the
   *  ORDER but not the tile (the operator 2026-08-10). */
  last_activity_label: string | null;
}

export type ActivityKind =
  | "note"
  | "mail"
  | "invoice"
  | "incoming_invoice"
  | "task"
  | "booking"
  | "kb_link";

export interface CompanyRef {
  id: number;
  name: string;
  role: string | null;
}

export interface PersonRef {
  id: number;
  first_name: string;
  last_name: string;
  role: string | null;
}

export interface Company {
  id: number;
  tenant_id: number;
  name: string;
  vat_number: string | null;
  registration: string | null;
  industry: string | null;
  primary_address: string | null;
  primary_email: string | null;
  website: string | null;
  phone: string | null;
  /** Supplier bank (FB2). On the two own-company cards these mirror the
   *  Tenant, editing them here is refused by the API — same rule as
   *  `registration`, `vat_number` and the address (see `SYNCED_FIELDS`). */
  bank_name: string | null;
  bank_account_holder: string | null;
  bank_account_number: string | null;
  bank_branch_code: string | null;
  bank_swift_bic: string | null;
  onedrive_folder_url: string | null;
  notes: string | null;
  status: string;
  created_at: string;
  updated_at: string;
  tags: Tag[];
  person_count: number;
  /** Up to CARD_PEOPLE_LIMIT (4) of this company's people, for the card.
   *  `person_count` is the real total — the difference renders as "+N more". */
  people: PersonRef[];
  /** Set when this card IS one of our own companies (D168). Name, registration
   *  number, VAT number, address and email are then maintained in
   *  Settings → Company and the API refuses to change them here. */
  tenant_link_id: number | null;
  /** See the twin fields on `Person` (FB8). */
  last_activity_at: string | null;
  last_activity_kind: ActivityKind | null;
  last_activity_label: string | null;
}

export interface Relationship {
  id: number;
  person_id: number;
  company_id: number;
  company_name: string;
  role: string | null;
  start_date: string | null;
  end_date: string | null;
  notes: string | null;
}

export interface PersonRelationship {
  id: number;
  person_id: number;
  person_first_name: string;
  person_last_name: string;
  company_id: number;
  role: string | null;
  start_date: string | null;
  end_date: string | null;
  notes: string | null;
}

export interface NoteEntry {
  id: number;
  content: string;
  /** Derived from the note's OPEN follow-up task since Session 10 —
   *  completing that task clears this. */
  follow_up_date: string | null;
  document_url: string | null;
  author_name: string;
  created_at: string;
  entry_type: string;
  /** Session 27 — two separate facts, both null for an ordinary typed note.
   *  `proposed_via` is how the TEXT arrived ("bridge" = the bot over Telegram),
   *  `accepted_via` is how the DECISION arrived ("web" = a browser session). */
  proposed_via: string | null;
  accepted_via: string | null;
  /** CRM-FU-1 — the most recently completed follow-up, so a done one stays
   *  visible on its note. Both null while the note has an OPEN follow-up
   *  (`follow_up_date` is the current state then) or never had one. */
  follow_up_done_due: string | null;
  follow_up_done_at: string | null;
}

export interface HistoryOut {
  entries: NoteEntry[];
}

/** Something the bot wants written, waiting for a person to accept it
 *  (Session 27). Nothing here is visible anywhere in the CRM until it is. */
export interface AgentSuggestion {
  id: number;
  kind: string;
  origin: string;
  target_type: string;
  target_id: number;
  target_name: string;
  content: string;
  tenant_id: number | null;
  tenant_name: string | null;
  created_at: string;
  resolved_at: string | null;
  resolved_action: string | null;
  resolved_by_name: string | null;
  resolved_via: string | null;
  resulting_id: number | null;
}

export interface KbLink {
  id: number;
  target_type: string;
  target_id: number;
  kb_path: string;
  title: string;
  source: string;
}

// Session 19: every file carries its place in the structure. `topic` is derived
// (generated topic index first, folder second) unless somebody assigned one by
// hand; `tenant` is derived from the folder and is null for the large part of
// the corpus that is filed by subject and belongs to both companies.
export interface KbFileRef {
  path: string;
  title: string;
  size_bytes: number;
  relation_hint: "supplier" | "customer" | null;
  topic: string;
  topic_slug: string;
  subtopic: string | null;
  tenant: string | null;
}

// GET /kb/search returns SearchHit (with a snippet), NOT KbFileRef.
export interface KbSearchHit {
  path: string;
  title: string;
  snippet: string;
  score: number;
  relation_hint: "supplier" | "customer" | null;
  topic: string;
  topic_slug: string;
  subtopic: string | null;
  tenant: string | null;
}

/** One thing the team taught the messenger assistant (LEARN-1, D201). */
export interface AssistantLearning {
  id: number;
  kind: "fact" | "source" | "alias";
  /** The sentence as typed; for a source the title of the place. */
  text: string;
  questions: string[];
  names: string[];
  /** "kb:<path>", "person:<id>", "company:<id>" or "mail:<id>". */
  target_ref: string | null;
  tenant_id: number;
  tenant_name: string;
  /** Readers need every one of these. Empty: everyone at the company. */
  modules: string[];
  personal: boolean;
  taught_by: string | null;
  mine: boolean;
  used_count: number;
  last_used_at: string | null;
  updated_at: string;
}

/** A question the assistant could not answer, once per wording. */
export interface AssistantGap {
  ask_id: number;
  question: string;
  reason: "not_found" | "wrong";
  asked_by: string | null;
  times: number;
  last_asked_at: string;
}

/** One [[wikilink]] found in a file. `path` is null when it points at something
 *  that is not in the knowledge base — a fact about the corpus, so it renders
 *  as plain text rather than being dropped. */
export interface KbLinkRef {
  target: string;
  path: string | null;
  title: string | null;
}

// GET /kb/file — raw Markdown for inline preview, plus its structure.
export interface KbFileContent {
  path: string;
  title: string;
  content: string;
  meta: KbFileRef | null;
  links: KbLinkRef[];
  backlinks: KbFileRef[];
}

export interface KbTopic {
  topic: string;
  slug: string;
  file_count: number;
  tenants: string[];
  /** Came from the generated topic index rather than from a folder name. */
  curated: boolean;
}

/** One node of GET /kb/folders — the corpus as a folder tree (Session KB-N).
 *
 *  NOT a KbBranch: `path` is stripped of the whitelist prefix, so the two
 *  filings of the same document (`raw/company/X`, `wiki/company/X`) are one
 *  node here and two rows in the pin picker, which has to name a pinnable path.
 *  Sending this `path` to a pin endpoint yields an empty branch, silently. */
export interface KbFolderNode {
  /** Stripped path, e.g. "tenant A/Accounting/Creditors". "" = not in a folder. */
  path: string;
  label: string;
  /** Segments minus one; 0 for a top-level folder. */
  depth: number;
  /** Recursive: every file below this node, sub-folders included. */
  file_count: number;
  /** Files sit deeper than the tree goes — counted here, but with no node. */
  has_more: boolean;
}

export interface KbStatus {
  connected: boolean;
}

/** Where the ERP writes its own records back into the knowledge base (D100). */
export interface KbExportStatus {
  enabled: boolean;
  path: string | null;
  writable: boolean;
  file_count: number;
}

export interface KbExportRun {
  enabled: boolean;
  written: number;
  removed: number;
}

export interface UserAdmin {
  id: number;
  email: string;
  name: string;
  role: "admin" | "user" | "service";
  default_tenant_id: number | null;
  is_active: boolean;
  avatar_url: string | null;
  created_at: string;
  /** Whether this account has a second factor (SEC-2FA). The FACT only —
   *  there is deliberately no endpoint that lets an admin change it, so this
   *  never becomes a control. The way back into a locked-out account is
   *  break-glass on the box (docs/recovery.md). */
  totp_enabled: boolean;
}

/** NI-2: a person is a tenant too (NI-0 N2). */
export type TenantKind = "company" | "person";

export interface TenantBasic {
  id: number;
  name: string;
  display_name: string;
  kind: TenantKind;
  /** The brand colour the accent is derived from at runtime (lib/tenantAccent). */
  accent_color: string | null;
  accent_color_deep: string | null;
  /** NI-2 b2: this company's currency, its own or the installation's. */
  currency: string;
  /** NI-4: which country's labour law Staff applies here; null = none. */
  jurisdiction: Jurisdiction | null;
}

/** NI-4: a jurisdiction package as the backend describes it. */
export interface Jurisdiction {
  code: string;
  /** "South Africa (BCEA/UIF/SARS)" */
  label: string;
  /** "Staff is configured for South Africa (BCEA/UIF/SARS)." */
  staff_notice: string;
  /** SARS/UIF fields, the SARS export, the UIF onboarding task. */
  tax_registrations: boolean;
  /** The default VAT rate of this jurisdiction, in percent ("15"). */
  vat_rate_percent: string;
}

// ── Permissions (Session 12, RBAC) ──────────────────────────────────────────
// Rights are a second axis next to tenant_id: which MODULE a user may open, and
// which COMPANY they may work in. The registry below is served by the backend
// (app/core/permissions.py) rather than hardcoded here, so the checkboxes in
// Settings can never drift from what the server actually enforces.

export type ModuleKey =
  | "dashboard"
  | "mail"
  | "contacts"
  // Own key since D63: holding any single module used to open the whole
  // document store through the auto-match on a contact page.
  | "knowledge"
  | "finance"
  | "rentals"
  // HK-2: calendar and week sheet for whoever cleans, read-only and without
  // amounts or guest contacts. Not a level of "rentals": even "view" there
  // reads both.
  | "housekeeping"
  | "staff"
  | "pos"
  // Session 22-A. Labelled "Streams" in the UI since the 22-B feedback round;
  // the KEY stays "collaboration" because renaming it would mean rewriting
  // every stored permission row just to change a label.
  | "collaboration"
  // D137 (22-B feedback round). The board had no key of its own in 22-A: it
  // rode on "dashboard", because moving a card is a write on a task. It got one
  // together with a narrow write path (PUT /tasks/{id}/board), so the key can
  // move cards without also opening the task editor.
  | "board"
  // Session MK-1, sending path MK-2 Teil B. Newsletter subscribers, channels,
  // consent and campaigns. The key is `marketing` rather than `newsletter`
  // because the module is meant to grow past the mailing list. It is also the
  // only key the broad presets do NOT hand out (PRESET_EXCLUDED on the
  // backend) — so an account can hold "full access" and still not have this
  // one, which is deliberate.
  //
  // That exception was expected to end with MK-2 and did NOT (the operator,
  // 2026-08-17): with a send path behind the module, applying `full_access`
  // would hand somebody the ability to write to 92 people as a side effect of a
  // company assignment. It now ends when a SECOND person is meant to hold the
  // module.
  | "marketing";

export type PermissionLevel = "view" | "manage";

/** module key -> level. A missing key means no access at all. */
export type ModuleGrants = Partial<Record<ModuleKey, PermissionLevel>>;

export interface ModuleInfo {
  key: ModuleKey;
  label: string;
}

export interface PresetInfo {
  key: string;
  label: string;
  description: string;
  modules: ModuleGrants;
}

export interface PermissionRegistry {
  modules: ModuleInfo[];
  levels: PermissionLevel[];
  presets: PresetInfo[];
}

export interface EmployeeLink {
  employee_id: number;
  tenant_id: number;
  full_name: string;
  position: string | null;
  /** A link to a DEACTIVATED record is reported rather than hidden (FB6): it is
   *  the one explanation for "My page is empty although the login is linked". */
  is_active: boolean;
}

export interface UserPermissions {
  user_id: number;
  role_preset: string | null;
  modules: ModuleGrants;
  tenant_ids: number[];
  default_tenant_id: number | null;
  employee_links: EmployeeLink[];
  /** Company cards that list this login as staff in the CRM (D169). A separate
   *  axis from `tenant_ids`: rights say what a login may open, this says who
   *  works here. */
  crm_staff_tenant_ids: number[];
  /** Listings kept although unticked, because they carry dates or notes. */
  crm_staff_warnings: string[];
}

// ── /me self-service area (employee logins) ─────────────────────────────────

export interface MyEmployee {
  employee_id: number;
  tenant_id: number;
  company_name: string;
  first_name: string;
  last_name: string;
  position: string | null;
  employment_type: string;
  hire_date: string | null;
  is_active: boolean;
}

/** Own master data (FB6). Read-only: these fields print on the contract, the
 *  SARS export and the information form, so a correction goes through HR. Own
 *  bank and ID numbers are in (the operator: they are that person's own numbers);
 *  salary, rates and contract history stay in the personnel file. */
export interface MyProfile {
  employee_id: number;
  company_name: string;
  /** NI-4: SARS/UIF fields exist for this company. */
  tax_registrations: boolean;
  first_name: string;
  last_name: string;
  date_of_birth: string | null;
  gender: string | null;
  marital_status: string | null;
  nationality: string | null;
  address: string | null;
  phone: string | null;
  email: string | null;
  position: string | null;
  employment_type: string;
  hire_date: string | null;
  working_hours_per_day: string | null;
  working_days_per_week: number | null;
  id_number: string | null;
  tax_number: string | null;
  sars_income_tax_ref: string | null;
  uif_reference_no: string | null;
  work_permit_required: boolean;
  work_permit_number: string | null;
  work_permit_expires: string | null;
  bank_name: string | null;
  bank_account_number: string | null;
  bank_branch_code: string | null;
  bank_account_holder: string | null;
}

/** One document from the own personnel file (FB6). `external_url` set means a
 *  OneDrive link (D166) and there is nothing on the server to download. */
export interface MyDocument {
  id: number;
  doc_type: string;
  filename: string;
  mime_type: string | null;
  size_bytes: number | null;
  external_url: string | null;
  uploaded_at: string;
  description: string | null;
}

export interface MyLeaveType {
  id: number;
  code: string;
  name_display: string;
}

export interface MyLeaveContext {
  types: MyLeaveType[];
  balance: LeaveBalance;
  requests: MyLeaveRequest[];
}

export interface MyLeaveRequest {
  id: number;
  leave_type_name: string;
  start_date: string;
  end_date: string;
  workdays_count: string;
  half_day: boolean;
  status: string;
  decision_note: string | null;
}

export interface MyLeavePreview {
  workdays_count: string | null;
  blocking_error: string | null;
  peak_season_conflict: boolean;
  accrual_shortfall_days: string | null;
}

export interface MyReview {
  id: number;
  year: number;
  status: string;
  employee_highlights: string | null;
  employee_lowlights: string | null;
  employee_general: string | null;
  employee_input_released: boolean;
  manager_highlights: string | null;
  manager_lowlights: string | null;
  manager_general: string | null;
  manager_input_withheld: boolean;
}

export interface Tenant {
  id: number;
  name: string;
  display_name: string;
  kind: TenantKind;
  accent_color: string | null;
  accent_color_deep: string | null;
  /** NI-2 b2: the company's OWN currency, null = the installation's. */
  currency: string | null;
  currency_effective: string;
  invoice_prefix: string | null;
  legal_name: string | null;
  registration_no: string | null;
  vat_number: string | null;
  vat_enabled: boolean;
  /** NI-4: the company's own VAT rate in percent; null = its jurisdiction's. */
  vat_rate_percent: string | null;
  /** The rate that applies (own, else the jurisdiction's); null = none. */
  vat_rate_percent_effective: string | null;
  /** NI-4: package code ("ZA") or null. */
  jurisdiction: string | null;
  jurisdiction_detail: Jurisdiction | null;
  physical_address: string | null;
  postal_address: string | null;
  invoice_email: string | null;
  invoice_due_days: number;
  late_payment_note: string | null;
  logo_path: string | null;
  logo_url: string | null;
  /** the test box-1: the logo printed on documents; null = they print `logo_url`. */
  logo_document_url: string | null;
  bank_name: string | null;
  bank_account_holder: string | null;
  bank_account_number: string | null;
  bank_branch_name: string | null;
  bank_branch_code: string | null;
  bank_swift_bic: string | null;
  leave_working_days: number[];
  /** Session 4f: who receives this tenant's HR notifications (self-service
   * submissions). null = nobody, sends are skipped. */
  hr_notify_user_id: number | null;
  /** Session 9 (D33): the TEAM signature under automated guest mails —
   * custom HTML plus an optional image URL (future WhatsApp Business QR).
   * Empty = default "The <account> Team" block. */
  guest_signature_html: string | null;
  guest_signature_image_url: string | null;
  /** GS-1: the standard number (invoices, signatures, {{contact_phone}}),
   *  whether it takes WhatsApp, and who to try if nobody answers. */
  contact_phone: string | null;
  contact_whatsapp: boolean;
  contact_fallback: string | null;
  /** FIN-FILE-1: rclone path of the accounting folder sent and paid invoices
   *  are filed into. Null = no filing for this company. */
  accounting_root: string | null;
  rental_docs_owner_user_id: number | null;
  rental_docs_bank_owner_user_id: number | null;
  rental_docs_from: string | null;
  crm_company_id: number | null;
  /** NI-2: why slug and prefix can no longer change (table names, or
   *  "instance settings"). Empty = both still editable. */
  locked_by: string[];
}

/** NI-2: GET /branding — public, the login page reads it before sign-in. */
export interface InstanceBranding {
  /** Empty = not set; the UI then shows the product name. */
  name: string;
  logo_url: string | null;
  logo_dark_url: string | null;
  /** NI-2 b2: read once at start by main.tsx (lib/regional.ts). */
  time_zone: string;
  currency: string;
  locale: string;
  /** ID-2: what the Streams assistant is called here ("Assistant" by default). */
  assistant_name: string;
}

/** GET/PUT /instance/regional and the /setup payload (NI-2 b2). */
export interface RegionalValues {
  time_zone: string;
  currency: string;
  locale: string;
  holiday_country: string | null;
  holiday_region: string | null;
}

export interface CodeLabel {
  code: string;
  label: string;
}

export interface RegionalOptions {
  time_zones: string[];
  /** `label` is the sign the app prints, "R" for ZAR. */
  currencies: CodeLabel[];
  locales: CodeLabel[];
  /** Country names come from `Intl.DisplayNames`, not from the API. */
  holiday_countries: { code: string; regions: CodeLabel[] }[];
}

export interface InstanceRegional {
  values: RegionalValues;
  options: RegionalOptions;
}

/** GET/PUT /instance/modules (NI-2 b). */
export interface InstanceModuleState {
  key: string;
  label: string;
  enabled: boolean;
  /** Cannot be switched off (the start page). */
  always_on: boolean;
  /** Channels that serve only this module and are out of use while it is off. */
  channels: string[];
}

export interface InstanceModules {
  modules: InstanceModuleState[];
}

export type RecurrenceUnit = "monthly" | "quarterly" | "yearly" | "custom";

export interface UserBasic {
  id: number;
  name: string;
}

export interface Task {
  id: number;
  /** Null = not a matter of one company (D138). */
  tenant_id: number | null;
  owner_user_id: number;
  owner_name: string | null;
  title: string;
  description: string | null;
  due_date: string | null;
  /** Where the task should actually surface: `due_date`, pulled back off a
   *  weekend when `shift_weekend_to_friday` is set (payroll on a Saturday 24th
   *  shows on the Friday). Derived server-side, never stored. */
  effective_due_date: string | null;
  completed_at: string | null;
  recurring_pattern: string | null;
  recurrence: RecurrenceUnit | null;
  recurrence_interval: number;
  recurrence_parent_id: number | null;
  links: string[];
  visibility: "private" | "company";
  contact_id: number | null;
  contact_type: "person" | "company" | null;
  contact_name: string | null;
  /** Set when the task was born from a CRM note's follow-up date (Session 10).
   *  Read-only marker — the notes API manages the link. */
  crm_note_id: number | null;
  /** Which module surface owns this task. null = a plain dashboard task,
   *  "staff" = a staff reminder (2026-07-25). A marker, not a permission. */
  module: string | null;
  /** Payroll is due on the 24th but has to be paid by the Friday when the 24th
   *  is a weekend — see `effective_due_date`. */
  shift_weekend_to_friday: boolean;
  /** Session 22-A: the board's grouping. Null = ungrouped. */
  project_id: number | null;
  project_name: string | null;
  /** The lane this task sits in. Always "done" while `completed_at` is set:
   *  the column is DERIVED, never stored, so a task cannot be in Done and open
   *  at the same time (D135, which is D80 one floor up). */
  stage: BoardStage;
  created_at: string;
}

/** The board's vocabulary. "done" is accepted by the API and translated into
 *  `completed_at` — the database only ever stores the three open lanes. */
export type BoardStage = "todo" | "doing" | "blocked" | "done";

// ---- Dashboard widgets (Session 10) ----

export interface WidgetPref {
  key: string;
  enabled: boolean;
  /** 1 = half width, 2 = full row; null/undefined = registry default. */
  span?: 1 | 2 | null;
  /** Widget-specific options (calendar view, company filter) — whitelisted
   *  per widget key in the backend. */
  settings?: Record<string, unknown> | null;
}

export interface DashboardConfig {
  widgets: WidgetPref[];
}

export interface CashflowItem {
  id: number;
  kind: "invoice" | "incoming_invoice";
  /** Invoice number (money in) / counterparty (money out) — the hover line. */
  label: string;
  contact_name: string;
  amount: string;
  due_date: string;
  overdue: boolean;
}

export interface CashflowDirection {
  total: string;
  items: CashflowItem[];
}

export interface CashflowTenant {
  tenant_id: number;
  tenant_name: string;
  currency: string;
  incoming: CashflowDirection;
  outgoing: CashflowDirection;
  net: string;
}

export interface CashflowOut {
  /** 0 = no window (outstanding view). */
  window_days: number;
  tenants: CashflowTenant[];
}

export interface LineItem {
  id: number;
  description: string;
  quantity: string;
  unit_price: string;
  line_total: string;
  sort_order: number;
}

/** The money axis, derived from payment rows and never stored (D80). It sits
 *  alongside `status`, which is the workflow axis: an invoice can be overdue
 *  AND partially paid, and the screens show both. */
export type PaymentState = "unpaid" | "partially_paid" | "paid";

export interface Payment {
  id: number;
  tenant_id: number;
  invoice_id: number | null;
  incoming_invoice_id: number | null;
  amount: string;
  paid_on: string;
  note: string | null;
  /** Who paid, or from which account (Session 25, D121). Not the ERP user who
   *  typed the row — a colleague files a settled invoice into "Paid by a colleague" /
   *  "Paid by tenant A_the bank", and that fact had nowhere to live. */
  paid_by: string | null;
  created_at: string;
  /** FIN-PAY-1: also recorded on our other company's copy of this invoice;
   *  removing this row removes that one too. */
  mirrored: boolean;
}

/** Returned by every payment write, so a screen never has to re-fetch the
 *  invoice just to learn what is left. */
export interface PaymentSummary {
  payments: Payment[];
  total_amount: string;
  amount_paid: string;
  amount_outstanding: string;
  payment_state: PaymentState;
}

/** FIN-FILE-1: one document on its way into the accountants' OneDrive folders. */
export interface AccountingFiling {
  id: number;
  tenant_id: number;
  /** `expense_sheet` is the only one with no document behind it: it is
   *  `Expenses_<yyyy>.xlsx`, rebuilt from the database (EXP-1). Both it and
   *  `replace` were added with EXP-1 and missing here until 2026-12-11, which
   *  nothing noticed because no screen read either field. */
  kind:
    | "sales_invoice"
    | "purchase_invoice"
    | "purchase_receipt"
    | "bank_statement"
    | "proof_of_payment"
    | "expense_sheet"
    /** FIN-PL-1: `Profit_and_Loss_<yyyy>.xlsx`, the same way. */
    | "profit_loss_sheet"
    /** RENT-FIN-5: `Rental_Payments_<yyyy>.xlsx`, the same way. */
    | "rental_payments_sheet"
    /** RENT-FIN-5: a file that leaves the accounting folder's inbox. */
    | "inbox_done";
  action: "copy" | "move" | "replace";
  /** Full rclone path, file name included. */
  target: string;
  status: "queued" | "filed" | "failed";
  error: string | null;
  invoice_id: number | null;
  incoming_invoice_id: number | null;
  payment_id: number | null;
  created_at: string;
  done_at: string | null;
  /** Set once somebody left this failure as it is: it stops counting as open,
   *  and the row keeps its status and error on the document's own page. */
  dismissed_at: string | null;
  /** Where this file belongs now, when that is not where it is (EXP-1c).
   *  What a corrected date leaves behind: the month folder came from the old
   *  date and the file never moved. Only ever set on a filed row, and only on
   *  the document's own page. Null is the normal state. */
  should_be_at: string | null;
}

export interface AccountingFilingState {
  filings: AccountingFiling[];
  /** The installation has a filing outbox at all. */
  enabled: boolean;
  /** This document's company has an accounting folder set. */
  root_configured: boolean;
  /** Incoming only: what the ERP can file without an upload. */
  document_source: "onedrive" | "box" | "mail" | null;
}

export interface Invoice {
  id: number;
  tenant_id: number;
  invoice_number: string;
  version: number;
  superseded_by_id: number | null;
  recurring_parent_id: number | null;
  /** How often this invoice was corrected after going out (extra round,
   *  2026-07-29). Non-zero puts the "edited" marker on the row; the trail
   *  itself is GET /invoices/{id}/revisions. */
  revision_count: number;
  status: "draft" | "sent" | "paid" | "overdue" | "reminded";
  recipient_person_id: number | null;
  recipient_company_id: number | null;
  recipient_name: string;
  recipient_email: string | null;
  issue_date: string;
  due_date: string;
  customer_reference: string | null;
  currency: string;
  subtotal_amount: string;
  vat_amount: string;
  total_amount: string;
  /** Derived from the payment rows (D80) — `status` above already reads "paid"
   *  when nothing is outstanding. Never sent back on a write. */
  amount_paid: string;
  amount_outstanding: string;
  payment_state: PaymentState;
  /** Money due EARLIER than due_date. Not a payment. */
  deposit_amount: string | null;
  deposit_due_date: string | null;
  notes: string | null;
  pdf_path: string | null;
  /** INV-BTC-1: the PDF carries a "Pay with Bitcoin" link and QR. Off by default. */
  bitcoin_enabled: boolean;
  created_at: string;
  updated_at: string;
  line_items: LineItem[];
}

/** GET /invoices/bitcoin-offer — whose invoices may offer Bitcoin (INV-BTC-1). */
export interface InvoiceBitcoinOffer {
  tenant_id: number | null;
  company_name: string | null;
}

export interface IncomingLineItem {
  description: string;
  amount: string;
}

export interface IncomingInvoice {
  id: number;
  tenant_id: number;
  counterparty_name: string;
  counterparty_company_id: number | null;
  counterparty_person_id: number | null;
  counterparty_bank_name: string | null;
  counterparty_account_number: string | null;
  counterparty_branch_code: string | null;
  counterparty_swift_bic: string | null;
  counterparty_reference_to_use: string | null;
  /** The supplier's letterhead as this document printed it (D171) — kept so
   *  filing them in the CRM never means retyping, including on drafts the
   *  automatic intake created while nobody was watching. */
  counterparty_address: string | null;
  counterparty_vat_number: string | null;
  counterparty_registration_no: string | null;
  counterparty_email: string | null;
  counterparty_phone: string | null;
  amount: string;
  currency: string;
  issue_date: string;
  due_date: string;
  status: "draft" | "approved" | "paid";
  /** What kind of document this row was filed from (FB10). Display label only. */
  document_kind: "invoice" | "quotation" | "payment_slip";
  /** EXP-1, and only ever set on a `payment_slip`. The category KEY; the
   *  label comes from `GET /expenses/categories`. */
  expense_category: string | null;
  /** Already a sentence ("Private card"), resolved server-side. */
  expense_paid_with_label: string | null;
  expense_paid_by_person: string | null;
  amount_paid: string;
  amount_outstanding: string;
  payment_state: PaymentState;
  deposit_amount: string | null;
  deposit_due_date: string | null;
  line_items: IncomingLineItem[];
  external_ref: string | null;
  /** Where this paid bill was booked in the rentals ledger (FB10, IMP3), or
   *  null. `property_name` is null when the reader may see the invoice but not
   *  the property — the ledger is company-blind, the rentals module is not. */
  rental_assignment: {
    entry_id: number;
    property_id: number;
    property_name: string | null;
    entry_type: LedgerEntryType;
    category: string;
    amount: string;
  } | null;
  /** The automatic folder intake could not read everything (Session 25).
   *  Cleared when a human edits or approves the draft. */
  needs_review: boolean;
  review_reason: string | null;
  created_at: string;
  updated_at: string;
}

/** "absence" shows staff of BOTH companies — a narrow, documented exception to
 *  the staff module's tenant binding, because the team helps out across the two.
 *  Name only, never the leave type (that stays in the staff module).
 *  "work_anniversary" (FB4) reads the same table under the same exception and
 *  carries the same little: a name, a number of years, the company.
 *  "booking" (Session 6) is cross-tenant by design — the rentals module follows
 *  the CRM pattern, so its calendar layer shows both companies too. */
export type CalendarEntryType =
  | "birthday" | "task" | "absence" | "work_anniversary"
  | "booking" | "checklist" | "holiday" | "external";

export interface CalendarEntry {
  id: string;
  type: CalendarEntryType;
  entry_date: string;
  time: string | null;
  title: string;
  subtitle: string | null;
  link: string | null;
  done: boolean;
  /** A colour token: a booking's unit (GS-2), an external entry's calendar. */
  color?: string | null;
  /** CAL-BARS-1: last day a multi-day entry covers (inclusive). Null = a
   *  single-day chip. `entry_date` may lie before the requested range. */
  end_date?: string | null;
  /** The bar starts/ends at mid-day (bookings: afternoon in, morning out). */
  start_half?: boolean;
  end_half?: boolean;
  /** What the bar belongs to (`property-<id>`), for stable lanes. */
  group_key?: string | null;
  /** External entries only: the subscribed calendar's name. */
  calendar_name?: string | null;
}

export interface CalendarOut {
  entries: CalendarEntry[];
  /** The subscribed calendars this user sees. */
  calendars: { id: number; name: string; color: string; failing: boolean }[];
}

/** A calendar subscribed by address (CAL-MULTI). The address itself is never
 *  part of a response. */
export interface SubscribedCalendar {
  id: number;
  scope: "personal" | "shared";
  /** Shared only: null = for everyone. */
  tenant_id: number | null;
  name: string;
  color: string;
  active: boolean;
  /** Why it cannot be read at the moment. */
  error: string | null;
}

// ── Integrations (Session 20) ────────────────────────────────────
// The AI provider behind mail drafting and invoice OCR. The API key is never
// part of any response — `key_set` says one exists, `key_from_settings` says it
// came from the database rather than the server environment.
/** One routing task (extra round after Session 22, D140). Five of them, and the
 *  key is enumerated on the backend: mail_draft, ocr, collaboration_chat,
 *  embedding, default. */
export interface AiTaskConfig {
  task: string;
  label: string;
  description: string;
  kind: "chat" | "vision" | "embedding";
  /** False for `embedding` and for `default` itself. Rendered, because the
   *  asymmetry is the first thing the screen has to explain. */
  inherits_default: boolean;

  // In effect, after task -> default -> environment.
  base_url: string;
  model: string;
  max_input_tokens: number;
  configured: boolean;
  key_set: boolean;
  key_from_settings: boolean;
  /** A key is saved on this task's own row and the server cannot open it. */
  stored_key_unreadable: boolean;
  local: boolean;
  status_detail: string;
  /** field -> "task" | "default" | "env" | "". Drives the "inherited" hints. */
  sources: Record<string, string>;

  // What is stored on this task's OWN row.
  stored_base_url: string;
  stored_model: string;
  stored_max_input_tokens: number | null;
  preset_key: string | null;

  /** AI-SET-1: the section of Settings → AI this task is shown in. */
  group: string;
  /** False when nothing on this installation can make the call (module off,
   *  no X search, no private lane, no messenger bot). The screen hides it. */
  in_use: boolean;
  unavailable_reason: string;
}

export interface AiGroup {
  key: string;
  label: string;
  /** The module the group belongs to; null = every installation. */
  module: string | null;
}

export interface AiPreset {
  key: string;
  label: string;
  base_url: string;
  needs_api_key: boolean;
  suggested_models: string[];
  hint: string;
}

export interface AiProvider {
  tasks: AiTaskConfig[];
  presets: AiPreset[];
  /** In display order. */
  groups: AiGroup[];
}

/** Omitted field = keep, "" = clear back to the inherited value. For
 *  `max_input_tokens` the same rule with 0 in place of "". */
export interface AiTaskUpdate {
  base_url?: string;
  model?: string;
  api_key?: string;
  max_input_tokens?: number;
}

export interface AiModelList {
  available: boolean;
  models: string[];
  detail: string;
}

export interface AiUsageBucket {
  key: string;
  label: string;
  calls: number;
  failed_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  /** currency code -> amount. Summed per currency: USD and ZAR are not added. */
  cost: Record<string, string>;
  unrated_calls: number;
}

export interface AiUsageRow {
  id: number;
  at: string;
  task: string;
  model: string;
  local: boolean;
  prompt_tokens: number;
  completion_tokens: number;
  duration_ms: number;
  ok: boolean;
  error: string | null;
  context_trimmed: boolean;
  cost: string | null;
  cost_currency: string | null;
  user_name: string | null;
}

export interface AiUsage {
  since: string;
  by_month: AiUsageBucket[];
  by_task: AiUsageBucket[];
  by_model: AiUsageBucket[];
  recent: AiUsageRow[];
  unrated_models: string[];
}

/** GET /settings/ai-instance (AI-1b): tier, measurement, cloud clearance. */
export interface AiLocalLane {
  lane: string;
  model: string;
  label: string;
  placement: "gpu" | "cpu" | "any" | "";
  gen_tps: number | null;
  docs_per_s: number | null;
  error: string | null;
}

export interface AiProfile {
  tier: string;
  tier_proposed: string;
  tier_reasons: string[];
  measured_at: string;
  fingerprint: string;
  cpu: string;
  ram_gb: number | null;
  accelerator: string;
  accelerator_mem_gb: number | null;
  local_server: boolean;
}

export type AiKeyFileState = "written" | "unarmed" | "no_key" | "no_dir" | "error" | "pending";

export interface AiInstance {
  catalog: boolean;
  profile: AiProfile | null;
  local_lanes: AiLocalLane[];
  cloud_key_set: boolean;
  cloud_armed: boolean;
  local_armed: boolean;
  key_file: AiKeyFileState;
}

export interface AiModelRate {
  model: string;
  input_per_million: string;
  output_per_million: string;
  currency: string;
  updated_at: string;
  /** Called or configured here. False is how a mistyped model name shows. */
  used: boolean;
}

/** A model the rate form offers (AI-SET-1): called here or set on a task. */
export interface AiRateCandidate {
  model: string;
  calls: number;
  configured: boolean;
  rated: boolean;
  provider_price: {
    input_per_million: string;
    output_per_million: string;
    currency: string;
    source: string;
  } | null;
}

export interface AiRateCandidates {
  models: AiRateCandidate[];
  price_errors: string[];
}

/** The ERP's own outbound mailbox (Session 21). Editable since this round; the
 *  `stored_*` fields say what is saved, the rest what is actually in effect. */
export interface SystemEmail {
  from_email: string | null;
  from_name: string;
  host: string | null;
  port: number;
  user: string | null;
  use_tls: boolean;
  configured: boolean;
  password_set: boolean;
  password_from_settings: boolean;
  credentials_readable: boolean;
  status_detail: string;
  stored_host: string;
  stored_port: string;
  stored_user: string;
  stored_from_email: string;
  stored_from_name: string;
  stored_use_tls: string;
}

/** The editable welcome mail (Session 24-ONB). `subject`/`body_html` are the
 *  text in force — the stored one, or the repo suggestion while nobody has
 *  saved. The password button is appended by the shell and is not part of
 *  `body_html`. */
export interface InvitationEmail {
  subject: string;
  body_html: string;
  customised: boolean;
  suggested_subject: string;
  suggested_body_html: string;
  placeholders: string[];
  preview_html: string;
}

/** Omitted field = keep, "" = clear back to the .env value. */
export interface SystemEmailUpdate {
  host?: string;
  port?: number;
  user?: string;
  password?: string;
  from_email?: string;
  from_name?: string;
  use_tls?: boolean;
}

export interface ApiTokenRow {
  id: number;
  label: string;
  scope: string;
  state: "active" | "revoked";
  user_id: number;
  user_name: string;
  user_email: string;
  last_used_at: string | null;
  revoked_at: string | null;
  created_at: string;
}

/** The only shape that ever carries the usable token — shown once, never again. */
export interface ApiTokenCreated {
  id: number;
  label: string;
  scope: string;
  token: string;
  user_id: number;
  user_name: string;
}

// ── Staff / HR (Session 4c) ──────────────────────────────────────
// Decimal fields arrive as strings ("21.00") — parse with Number() when doing math.

export type EmploymentType = "permanent" | "part_time" | "casual" | "contractor";

/** One skill the employee learned on the job (Elton: tiling, flooring) — the
 *  substance of the Proof of Work Certificate. Maintained as it happens, not
 *  reconstructed years later when someone leaves (decision D12). */
export interface SkillAcquired {
  skill: string;
  acquired_on: string | null;
  note: string | null;
}

export const GENDERS = ["male", "female", "other", "prefer_not_to_say"] as const;
export const MARITAL_STATUSES = ["single", "married", "divorced", "widowed", "life_partner"] as const;

export interface Employee {
  id: number;
  tenant_id: number;
  first_name: string;
  last_name: string;
  employment_type: EmploymentType;
  id_number: string | null;
  /** "VAT/TAX Number" on the information form — NOT the SARS income tax ref below;
   *  the form lists them as two separate rows. */
  tax_number: string | null;
  sars_income_tax_ref: string | null;
  uif_reference_no: string | null;
  /** Foreign nationals need a permit, SA citizens / permanent residents do not. */
  work_permit_required: boolean;
  work_permit_number: string | null;
  work_permit_expires: string | null;
  date_of_birth: string | null;
  gender: string | null;
  marital_status: string | null;
  nationality: string | null;
  address: string | null;
  phone: string | null;
  email: string | null;
  /** Session 26. Not in the change log: that list is bank/ID/pay, where "who
   *  changed this, and from what" has money behind it. */
  emergency_contact_name: string | null;
  emergency_contact_phone: string | null;
  emergency_contact_relationship: string | null;
  bank_name: string | null;
  bank_account_number: string | null;
  bank_branch_code: string | null;
  /** May differ from the employee's own name (joint or third-party account). */
  bank_account_holder: string | null;
  uif_contributor: boolean;
  paye_applicable: boolean;
  position: string | null;
  hire_date: string | null;
  /** These two drive the rate calculation and the form's "Est. Monthly" line.
   *  Null falls back to the company standard (7 hours, 5 days). */
  working_hours_per_day: string | null;
  working_days_per_week: number | null;
  salary_amount: string | null;
  hourly_rate: string | null;
  daily_rate: string | null;
  /** FB4 — the OneDrive folder holding this personnel file's documents. A URL,
   *  never an upload, same as the CRM's (D75, D166). */
  onedrive_folder_url: string | null;
  skills_acquired: SkillAcquired[];
  is_active: boolean;
  /** END-EMP-1. Pay, the certificate and the leave balance follow
   *  employment_end_date; the record turns inactive the day after it. */
  last_working_day: string | null;
  employment_end_date: string | null;
  termination_reason: string | null;
  crm_person_id: number | null;
  user_account_id: number | null;
  /** D67. Only the FACT is exposed, never the stored path: the image itself
   *  comes from GET /staff/employees/{id}/photo, which checks the tenant. A
   *  personnel photo is class-4 data and deliberately not on the public /media
   *  mount that user avatars use. */
  has_photo: boolean;
  created_at: string;
  updated_at: string;
}

/** Annual leave earned and not taken on a given last day of employment. */
export interface FinalLeave {
  end_date: string;
  /** False for casuals and contractors: no quota, the day counts are null. */
  applies: boolean;
  cycle_start: string | null;
  entitled_days: string | null;
  earned_days: string | null;
  carry_over_days: string | null;
  used_days: string | null;
  /** Negative = more taken than earned. */
  outstanding_days: string | null;
  approved_after_end: number;
}

/** A login a new personnel record can be started from (2026-08-07).
 *
 *  Everything the New-employee form would otherwise ask somebody to type for
 *  the third time — the login knows it, its contact card knows it, and until
 *  this session the staff form asked anyway. */
export interface EmployeeCandidate {
  user_id: number;
  name: string;
  email: string;
  crm_person_id: number | null;
  first_name: string;
  last_name: string;
  phone: string | null;
  address: string | null;
  date_of_birth: string | null;
  position: string | null;
  /** Already recorded at the ACTIVE company — offered as a link to that file
   *  rather than as a candidate, because the backend refuses a second one. */
  employee_id_here: number | null;
  /** A record at this company with the same email and NO login link — a colleague
   *  and a colleague, the open point at the end of FB6. Recording a new one here
   *  would duplicate a person who already has a file. */
  unlinked_employee_id_here: number | null;
  /** …and at the other one, which is legitimate (same human, two employers). */
  also_employed_at: number[];
}

/** One field where a personnel file and its contact card still disagree. Empty
 *  for everything recorded since the write-through went in; the records that
 *  predate it are why this exists. */
export interface IdentityDiffRow {
  field: string;
  label: string;
  kind: "shared" | "email" | "bank";
  file_value: string | null;
  card_value: string | null;
  resolvable: boolean;
  note: string | null;
}

export interface IdentityDiff {
  crm_person_id: number | null;
  rows: IdentityDiffRow[];
}

export type ContractType = "indefinite" | "fixed_term";

export interface EmploymentContract {
  id: number;
  employee_id: number;
  version: number;
  start_date: string;
  end_date: string | null;
  // Contract clause 3: the two are mutually exclusive — fixed_term needs an end
  // date, indefinite must not have one. The backend rejects the contradiction.
  contract_type: ContractType;
  reports_to: string | null;
  department: string | null;
  duties: string[];
  summer_hours: string | null;
  winter_hours: string | null;
  thirteenth_cheque_eligible: boolean;
  salary_amount: string | null;
  hourly_rate: string | null;
  daily_rate: string | null;
  content_pdf_path: string | null;
  superseded_by_id: number | null;
  signed_at: string | null;
  uploaded_at: string;
  uploaded_by_user_id: number | null;
}

/** Given one rate (monthly, hourly or daily), the other two for one employee.
 *  Computed by the backend, not here: the inputs (hours per day, working week) live
 *  there, and duplicating the formula is how two documents start disagreeing. */
export interface RatePreview {
  monthly: string | null;
  hourly: string | null;
  daily: string | null;
  hours_per_day: string;
  days_per_week: number;
  uses_default_hours: boolean;
  uses_default_days: boolean;
  hours_look_like_weekly: boolean;
  formula: string | null;
}

export interface EmployeeDocument {
  id: number;
  employee_id: number;
  doc_type: string;
  filename: string;
  /** Both null for LINK documents (4e) — the UI keys "download vs. open" off external_url. */
  mime_type: string | null;
  size_bytes: number | null;
  /** Set = the document lives in the shared OneDrive workspace, nothing on this server. */
  external_url: string | null;
  uploaded_at: string;
  uploaded_by_user_id: number | null;
  description: string | null;
  /** The leave request this belongs to, when it is a signed leave sheet
   *  (2026-08-19). NULL for everything else. One row, two surfaces: the
   *  Documents tab lists it, the request shows it as its signed copy — which is
   *  why neither place needs its own copy of the link. */
  leave_request_id: number | null;
}

export interface CommunicationLogEntry {
  id: number;
  employee_id: number;
  author_user_id: number;
  log_type: string;
  body: string;
  created_at: string;
}

/** Cycles run from the employee's hire_date, never from 1 January (Session 4d).
 *  credit_based (4h) has no cycle at all: it spends earned time-off credits. */
export type AccrualMode = "cycle_12_months" | "cycle_36_months" | "untracked" | "credit_based";

/** Why a balance is what it is — drives the derivation text on the tile. */
export type AccrualBasis =
  | "full_cycle"
  | "sick_accrual_cap"
  | "family_qualifying"
  | "untracked"
  | "quota_exempt"
  | "credit_based";

export interface LeaveType {
  id: number;
  tenant_id: number;
  code: string;
  name_display: string;
  default_days_per_cycle: string | null;
  allow_negative_balance: boolean;
  accrual_mode: AccrualMode;
}

export interface BalanceItem {
  leave_type_id: number;
  code: string;
  name_display: string;
  accrual_mode: AccrualMode;
  policy_id: number | null;
  cycle_start: string | null;
  cycle_end: string | null;
  /** The contractual base. Not the same as remaining_days — BCEA gates apply on top. */
  entitled_days: string;
  carry_over: string;
  used_days: string;
  /** null = not quota-checked (untracked type or quota-exempt employee) */
  remaining_days: string | null;
  accrual_basis: AccrualBasis;
  /** sick, first 6 months: the 1-day-per-26-worked ceiling */
  accrual_cap: string | null;
  /** sick, first 6 months: the input to that ceiling */
  days_worked: number | null;
  /** family: first day it may be taken */
  available_from: string | null;
  low_balance_warning: boolean;
  /** credit_based (4h) only: entitled_days carries "earned", used_days
   *  "redeemed" — these three complete the ledger derivation. */
  credit_expired_days: string | null;
  credit_count: number | null;
  next_credit_expiry: string | null;
}

/** One worked public holiday/Sunday and the paid time off it earned (4h). */
export interface TimeOffCredit {
  id: number;
  employee_id: number;
  worked_on: string;
  occasion: "public_holiday" | "sunday";
  /** Resolved server-side from the holidays library — never client-sent. */
  holiday_name: string | null;
  days: string;
  expires_on: string;
  note: string | null;
  redeemed_days: string;
  remaining_days: string;
  /** Past expiry with days still open (forfeited). */
  expired: boolean;
  created_by_user_id: number;
  created_at: string;
}

export interface TimeOffCreditSummary {
  earned: string;
  redeemed: string;
  expired: string;
  open: string;
  credit_count: number;
  next_expiry: string | null;
}

export interface TimeOffCreditList {
  employee_id: number;
  as_of: string;
  items: TimeOffCredit[];
  summary: TimeOffCreditSummary;
}

export interface LeaveBalance {
  employee_id: number;
  as_of: string;
  hire_date: string | null;
  quota_exempt: boolean;
  items: BalanceItem[];
}

export type LeaveRequestStatus = "draft" | "submitted" | "approved" | "rejected" | "cancelled";

export interface LeaveRequest {
  id: number;
  employee_id: number;
  employee_name: string;
  leave_type_id: number;
  leave_type_code: string;
  leave_type_name: string;
  start_date: string;
  end_date: string;
  workdays_count: string;
  /** Half a day off (4h) — single-day time_off_in_lieu requests only. */
  half_day: boolean;
  status: LeaveRequestStatus;
  reason: string | null;
  peak_season_conflict: boolean;
  /** Annual taken ahead of what has accrued. Advisory only — never blocks. */
  accrual_shortfall_days: string | null;
  is_historic: boolean;
  /** No `document_url` here any more (2026-08-19): the signed sheet is an
   *  `EmployeeDocument` carrying this request's id, so it shows up in the
   *  Documents tab and on the request without either holding a second copy. */
  created_by_user_id: number | null;
  /** Set when the employee filed it themselves via a 4f magic link. */
  self_service_token_id: number | null;
  submitted_at: string | null;
  decided_by_user_id: number | null;
  decided_at: string | null;
  decision_note: string | null;
  cancelled_at: string | null;
  created_at: string;
}

export interface AbsenceBlock {
  request_id: number;
  employee_id: number;
  employee_name: string;
  leave_type_code: string;
  leave_type_name: string;
  start_date: string;
  end_date: string;
  workdays_count: string;
  half_day: boolean;
  status: string;
}

export interface HolidayDay {
  holiday_date: string;
  name: string;
  /** The compensatory Monday after a Sunday holiday (Public Holidays Act §2(1)). */
  observed: boolean;
}

export interface PayrollLine {
  employee_id: number;
  name: string;
  position: string | null;
  monthly: string;
  /** "monthly_salary" = stored snapshot; "hourly_rate"/"daily_rate" = derived
   *  via the information-form formula — an estimate, flagged as such. */
  basis: "monthly_salary" | "hourly_rate" | "daily_rate";
}

export interface PayrollSummary {
  tenant_id: number;
  tenant_name: string;
  /** NI-4: every figure below is in this currency. */
  currency: string;
  total_monthly: string;
  lines: PayrollLine[];
  missing: { employee_id: number; name: string }[];
}

/** The employment FACT a CRM person page may show (4g). The personnel file
 *  behind it stays tenant-bound — only link into /staff when the active
 *  tenant matches. */
export interface StaffRecordRef {
  employee_id: number;
  tenant_id: number;
  position: string | null;
  employment_type: string;
  is_active: boolean;
}

export interface PeakSeason {
  id: number;
  tenant_id: number;
  name_display: string;
  start_month: number;
  start_day: number;
  end_month: number;
  end_day: number;
  block_types: string[];
}

/** The employer-side rating vocabulary (D9). Words, not 1–5: a reference letter reads
 *  "punctuality: excellent". Ordered best to worst for the dropdown. */
export const RATING_SCALE = ["excellent", "good", "satisfactory", "needs_improvement"] as const;
export const RATING_LABELS: Record<string, string> = {
  excellent: "Excellent",
  good: "Good",
  satisfactory: "Satisfactory",
  needs_improvement: "Needs improvement",
};

export interface AnnualReview {
  id: number;
  employee_id: number;
  year: number;
  /** The incoming cycle this review opens — where a carry-over lands. */
  cycle_start: string;
  cycle_end: string;
  status: "open" | "completed";
  employee_highlights: string | null;
  employee_lowlights: string | null;
  employee_general: string | null;
  manager_highlights: string | null;
  manager_lowlights: string | null;
  manager_general: string | null;
  /** Employer-side rating (D9). The Proof of Work Certificate reads it from here.
   *  Follows the manager release gate, like the manager notes. */
  punctuality: string | null;
  reliability: string | null;
  rating_note: string | null;
  employee_input_released: boolean;
  manager_input_released: boolean;
  /** True = the employee prep fields came back null because the release gate
   *  withheld them (open review, not yet released, no reveal requested) — NOT
   *  because they are empty. The covered card keys off this. (4g) */
  employee_input_withheld: boolean;
  carry_over_days: string | null;
  days_paid_out: string | null;
  outcome_note: string | null;
  /** OneDrive link to the signed, filed review (4e: link, not upload). */
  document_url: string | null;
  completed_at: string | null;
  completed_by_user_id: number | null;
  created_at: string;
}

/** The 13th cheque moved out of the review into its own December round (4d, D2). */
export interface ThirteenthChequeDecision {
  id: number;
  employee_id: number;
  year: number;
  amount: string;
  note: string | null;
  decided_by_user_id: number;
  decided_at: string;
}

export interface ThirteenthChequeRoundItem {
  employee_id: number;
  employee_name: string;
  employment_type: string;
  /** The cap. null = no salary on file, so nothing to cap against. */
  salary_amount: string | null;
  decision: ThirteenthChequeDecision | null;
}

/** A voluntary reference certificate (Session 4e, D9–D13). Each issuing is a frozen
 *  snapshot: the printed ratings and skills are stored on the row, not read live. */
export interface ProofOfWorkCertificate {
  id: number;
  employee_id: number;
  issued_at: string;
  issued_by_user_id: number;
  period_from: string;
  period_to: string;
  punctuality: string | null;
  reliability: string | null;
  /** "review" = prefilled from a completed review, "manual" = entered by hand (D10). */
  rating_source: "review" | "manual";
  source_review_id: number | null;
  highlights: string | null;
  skills_snapshot: SkillAcquired[];
  employee_requested: boolean;
  document_url: string | null;
}

/** What the issuing dialog starts from — ratings from the latest completed review,
 *  skills from the employee record. All overridable (the certificate stores what was
 *  actually printed). */
export interface PowcPrefill {
  punctuality: string | null;
  reliability: string | null;
  source_review_id: number | null;
  source_review_year: number | null;
  skills: SkillAcquired[];
  period_from: string | null;
  period_to: string;
}

export interface ThirteenthChequeRound {
  year: number;
  items: ThirteenthChequeRoundItem[];
  total_amount: string;
}

export interface StaffInboxItem {
  id: number;
  tenant_id: number;
  submitted_name: string;
  request_kind: "leave" | "sick" | "document" | "other";
  note: string | null;
  matched_employee_id: number | null;
  matched_employee_name: string | null;
  status: "new" | "in_progress" | "done" | "dismissed";
  resolved_by_user_id: number | null;
  resolved_at: string | null;
  created_at: string;
}

/** Per-company pending counts (D17, 2026-07-19): the staff notification badge.
 * The narrow second cross-tenant exception in the staff module (first: the
 * dashboard absence layer). Since D61 it carries the NAMES of the people who
 * are waiting as well as the counts; the leave type, dates and note stay inside
 * the staff module, which is what the original restriction was protecting. */
export interface InboxSummaryPerson {
  name: string;
  kind: "approval" | "kiosk";
  /** null for a kiosk report that has not been matched to a personnel file yet. */
  employee_id: number | null;
  tenant_id: number;
}

export interface InboxSummaryTenant {
  tenant_id: number;
  display_name: string;
  pending_approvals: number;
  new_kiosk_items: number;
  people: InboxSummaryPerson[];
}

export interface InboxSummary {
  tenants: InboxSummaryTenant[];
}

// ── Self-service magic links (Session 4f) ─────────────────────────

export type TokenPurpose = "leave_request" | "review_prep" | "onboarding";
export type TokenState = "active" | "used" | "expired" | "revoked";

export interface StaffAccessTokenInfo {
  id: number;
  purpose: TokenPurpose;
  annual_review_id: number | null;
  /** NULL for the two older purposes. Listed so HR can tell two onboarding links
   *  apart — the plaintext link is long gone by the time they wonder. */
  include_competency_check: boolean | null;
  state: TokenState;
  expires_at: string;
  used_at: string | null;
  revoked_at: string | null;
  created_by_user_id: number;
  created_at: string;
}

/** Creation response — the ONLY place the usable link ever appears. */
export interface StaffAccessTokenCreated {
  id: number;
  purpose: TokenPurpose;
  url: string;
  expires_at: string;
}

export interface SelfRequestInfo {
  leave_type_name: string;
  start_date: string;
  end_date: string;
  workdays_count: string;
  status: string;
}

export interface SelfLeaveContext {
  types: { id: number; code: string; name_display: string }[];
  balance: LeaveBalance;
  upcoming_requests: SelfRequestInfo[];
}

export interface SelfReviewContext {
  year: number;
  employee_highlights: string | null;
  employee_lowlights: string | null;
  employee_general: string | null;
}

// ── Onboarding wizard (Session 26) ────────────────────────────────

export type OnboardingPhotoKind = "id_copy" | "bank_card" | "work_permit" | "other";
export type OnboardingStatus = "draft" | "submitted" | "applied" | "rejected";

/** Who put a value into the draft. A scan may fill an EMPTY field and may never
 *  silently replace an `office` or `typed` one — it offers, the person chooses. */
export type FieldOrigin = "office" | "scan" | "typed";

export interface OnboardingPhotoInfo {
  id: number;
  kind: OnboardingPhotoKind;
  created_at: string;
}

/** Exactly what the new hire may propose about themselves. Every key is an
 *  Employee column except `banking_on_paper`, which is a note to HR. */
export interface OnboardingDraft {
  first_name?: string | null;
  last_name?: string | null;
  date_of_birth?: string | null;
  gender?: string | null;
  marital_status?: string | null;
  nationality?: string | null;
  id_number?: string | null;
  tax_number?: string | null;
  sars_income_tax_ref?: string | null;
  uif_reference_no?: string | null;
  address?: string | null;
  phone?: string | null;
  email?: string | null;
  bank_name?: string | null;
  bank_account_number?: string | null;
  bank_branch_code?: string | null;
  bank_account_holder?: string | null;
  work_permit_required?: boolean | null;
  work_permit_number?: string | null;
  work_permit_expires?: string | null;
  emergency_contact_name?: string | null;
  emergency_contact_phone?: string | null;
  emergency_contact_relationship?: string | null;
  banking_on_paper?: boolean | null;
}

export interface CompetencyAnswer {
  task_id: number;
  answer: string;
  answered_at: string;
}

export interface SelfOnboardingContext {
  /** NI-4: the company's jurisdiction country, null = none. */
  country: string | null;
  /** "South African" — for the ID and permit wording. */
  country_adjective: string | null;
  /** NI-4: the tax step asks for SARS/UIF numbers. */
  tax_registrations: boolean;
  employee_first_name: string;
  employee_last_name: string;
  position: string | null;
  email: string | null;
  include_competency_check: boolean;
  /** False hides the scan button rather than offering one that always degrades. */
  scan_available: boolean;
  payload: OnboardingDraft;
  /** {field: "office"|"scan"|"typed"} — lets the wizard say "the office has X,
   *  your ID says Y" instead of silently replacing X. */
  payload_origin: Record<string, FieldOrigin>;
  photos: OnboardingPhotoInfo[];
  review_note: string | null;
  /** Raw answers only, never the scores — those are manage-only on the HR side. */
  competency_answers: CompetencyAnswer[] | null;
}

export interface OnboardingScanResult {
  recognized: boolean;
  reason: string | null;
  document_kind: string | null;
  fields: OnboardingDraft;
  confidence: string | null;
  notes: string[];
}

export interface CompetencyTaskInfo {
  id: number;
  section: "numeracy" | "reading" | "writing";
  prompt: string;
  options: string[] | null;
}

export interface OnboardingFieldRow {
  field: string;
  submitted: string | null;
  current: string | null;
  differs: boolean;
  transferable: boolean;
  /** null on drafts from before the provenance column existed. */
  origin: FieldOrigin | null;
}

export interface OnboardingReviewPhoto {
  id: number;
  kind: OnboardingPhotoKind;
  content_type: string;
  size_bytes: number;
  created_at: string;
  /** False for a bank card: it is never filed in the personnel record (D15). */
  can_adopt: boolean;
}

export interface OnboardingDetail {
  id: number;
  status: OnboardingStatus;
  submitted_at: string | null;
  review_note: string | null;
  fields: OnboardingFieldRow[];
  photos: OnboardingReviewPhoto[];
  competency_result: {
    answers?: CompetencyAnswer[];
    sections?: Record<string, { correct: number; total: number }>;
    /** Carried with their prompt: an answer without its question is unreadable,
     *  and the pool is editable, so the wording at answering time is the only
     *  wording that explains it. Never scored. */
    writing?: { task_id: number; prompt: string; answer: string }[];
  } | null;
  ocr_scan_count: number;
}

/** Dates and counters. Open to a read-only Staff account — nothing personal. */
export interface OnboardingStatusInfo {
  exists: boolean;
  status: OnboardingStatus | null;
  submitted_at: string | null;
  reviewed_at: string | null;
  reviewed_by_user_id: number | null;
  link_state: TokenState | null;
  link_expires_at: string | null;
  required_filled: number;
  required_total: number;
  photo_count: number;
  has_competency_result: boolean;
}

export interface SelfContext {
  state: TokenState;
  purpose: TokenPurpose | null;
  employee_first_name: string | null;
  company_name: string | null;
  expires_at: string | null;
  leave: SelfLeaveContext | null;
  review: SelfReviewContext | null;
  onboarding: SelfOnboardingContext | null;
}

export interface SelfLeavePreview {
  workdays_count: string | null;
  blocking_error: string | null;
  peak_season_conflict: boolean;
  accrual_shortfall_days: string | null;
}

// ── Rentals (Session 6) ──────────────────────────────────────────
// Cross-tenant like the CRM (scope-sync 2026-07-20): tenant_id is a visible
// badge, never a view filter. Decimal fields arrive as strings.

export interface Property {
  id: number;
  tenant_id: number;
  /** The building this unit belongs to; null = a root (Session RS).
   *  A property is a BUILDING when `child_ids` is non-empty and a UNIT when it
   *  is empty — the role follows from the tree, there is no flag. */
  parent_id: number | null;
  /** Which of the five inheritable fields in THIS response came from the
   *  building rather than from the unit itself. Mark them as inherited; do not
   *  present them as the unit's own data. */
  inherited_fields: string[];
  /** The units under this property. Empty means bookable. */
  child_ids: number[];
  name: string;
  type: string | null;
  description: string | null;
  address: string | null;
  /** One pasted Google-Maps link — replaced the separate lat/lon fields
   *  (finetuning round 2026-07-21). */
  google_maps_url: string | null;
  bedrooms: number | null;
  max_guests: number | null;
  listing_url_airbnb: string | null;
  listing_url_booking: string | null;
  ical_url_airbnb: string | null;
  ical_url_booking: string | null;
  /** The guest booklet the booking-day mail links to ({{booklet_url}}).
   *  A guest slug wins over it since GS-1. */
  guest_booklet_url: string | null;
  /** GS-1: the unit's slug on the guest site, e.g. "mountain-view-studio". */
  guest_slug: string | null;
  /** The three guest-site links in English; null without a slug. */
  guest_links: GuestLinks | null;
  /** GS-2: the unit's own calendar colour token, null = not set. */
  calendar_color: string | null;
  /** The colour the calendars use: own, else the building's, else automatic. */
  calendar_color_effective: string;
  electricity_meter_number: string | null;
  /** Fixed prepaid tariff — the utility cost is DERIVED from meter deltas ×
   *  this, never typed in by hand. (Water metering was removed entirely in
   *  finetuning round 1 — water costs are manual ledger entries.) */
  electricity_price_per_kwh: string | null;
  /** RENT-FIN-3: the bed can be a double or two singles. Its guests get the
   *  pre-arrival mail with the bed question, automatically. */
  bed_can_be_split: boolean;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

/** Named external link of a property — primarily OneDrive folders picked via
 *  the shared picker (link-not-upload philosophy from 4e). */
export interface PropertyLink {
  id: number;
  property_id: number;
  label: string;
  url: string;
  /** 'general' (Files tab, OneDrive folders) or 'booking_admin' (master data —
   *  direct links to the platforms' reservation admin pages). */
  category: "general" | "booking_admin";
  created_at: string;
}

export interface PropertyFile {
  id: number;
  property_id: number;
  kind: "plan" | "image";
  filename: string;
  mime_type: string;
  size_bytes: number;
  uploaded_at: string;
  uploaded_by_user_id: number | null;
}

export type BookingSource = "manual" | "ical_airbnb" | "ical_booking" | "nightsbridge_mail";
/** "blocked" = owner/maintenance block (occupies the calendar, no guest, no
 *  checklists) — real iCal feeds mix reservations with such blocks. */
export type BookingStatus = "confirmed" | "completed" | "cancelled" | "blocked";

/** HK-2: `GET /housekeeping-plan`. No amounts and no guest contacts: the
 *  response model leaves them out, see api/v1/housekeeping_plan.py. */
export interface HousekeepingStay {
  id: number;
  property_id: number;
  property_name: string;
  status: Exclude<BookingStatus, "cancelled">;
  guest_name: string | null;
  guests_count: number | null;
  check_in: string;
  /** Departure day, exclusive, like `Booking.check_out`. */
  check_out: string;
  nights: number;
  /** The agreed time; null = the house rule in `*_effective`. */
  arrival_time: string | null;
  arrival_time_effective: string;
  departure_time: string | null;
  departure_time_effective: string;
  bed_can_be_split: boolean;
  bed_setup: BedSetup | null;
  notes: string | null;
  /** null once the link has expired, and for a blocked period. */
  checklist_url: string | null;
}

export interface HousekeepingPlan {
  start: string;
  /** Inclusive. */
  end: string;
  units: { id: number; name: string; calendar_color: string }[];
  stays: HousekeepingStay[];
}

export interface Booking {
  id: number;
  property_id: number;
  property_name: string | null;
  guest_name: string | null;
  guest_email: string | null;
  guest_phone: string | null;
  guests_count: number | null;
  check_in: string;
  /** Departure day, EXCLUSIVE — nights occupied are [check_in, check_out).
   *  Back-to-back turnover is not an overlap. */
  check_out: string;
  /** HK-1b: agreed times ("16:00:00"); null = the house rule. */
  arrival_time: string | null;
  departure_time: string | null;
  /** The agreed time or the house rule (15:00 in, 10:00 out). */
  arrival_time_effective: string;
  departure_time_effective: string;
  nights: number;
  source: BookingSource;
  status: BookingStatus;
  /** Business channel (free text, suggestions: direct/airbnb/booking_com/
   *  referral) — distinct from `source`, which records how the row entered
   *  the system. Auto-set on iCal import, never overwritten by feed updates. */
  channel: string | null;
  /** Deep link to the guest conversation (platform thread, WhatsApp, …). */
  guest_chat_url: string | null;
  /** NightsBridge id ("NB-123113493"), written by the mail import. */
  platform_ref: string | null;
  /** RENT-FIN-0: Booking.com reservation no. or Airbnb code. Ties the
   *  guest's Booking.com relay mails to the CRM contact. */
  channel_ref: string | null;
  ical_uid: string | null;
  ical_summary: string | null;
  /** What the guest pays for the stay — derives an auto income ledger entry
   *  (category from the channel). */
  booking_value: string | null;
  /** DERIVED since RENT-FIN-1: what the guest paid outside BTCPay, from the
   *  payment rows. Read-only; the Bitcoin page asks for the rest. */
  amount_prepaid: string | null;
  /** RENT-FIN-1: who takes the money, and the Finance invoice of an invoiced stay. */
  collection: RentalCollection | null;
  invoice_id: number | null;
  /** RENT-FIN-1: payment status in words — only in the list (GET /bookings). */
  payment_status?: BookingMoney["status"] | null;
  payment_status_text?: string | null;
  /** Prepaid meter| null;
  /** Prepaid meter readings — the meter counts DOWN (remaining credit). */
  electricity_meter_start: string | null;
  electricity_meter_end: string | null;
  notes: string | null;
  crm_person_id: number | null;
  /** D70 (14-C): HOW the guest was matched to a CRM person on this save —
   *  "email" | "phone" | "name" | "created", or null when nothing ran (no
   *  guest name, blocked row, iCal import). Response-only, never stored: a
   *  name-only match can silently merge two same-named guests, so the UI
   *  warns exactly once, right after the save that did it. */
  guest_match_basis: "email" | "phone" | "name" | "created" | null;
  /** GS-1: when the matched online indemnity was submitted; null = none. */
  indemnity_confirmed_at: string | null;
  /** GUEST-COMM-2: wa.me link from guest_phone; null = no number, or one
   *  written without its country code (then the screen asks for it). */
  guest_whatsapp_url: string | null;
  /** True once a human edited an imported booking — the sync then only follows
   *  date moves and never touches status/summary or auto-cancels it. */
  user_modified: boolean;
  /** Session 9: guest-communication activation — NEVER on by default. */
  automation_mode: AutomationMode;
  automation_touchpoints: GuestTouchpoint[];
  /** RENT-FIN-3: the guest's bed answer (null = not answered, made up as a
   *  double), the off switch for the studio mail and the payment follow-ups,
   *  and whether the unit's bed can be split at all. */
  bed_setup: BedSetup | null;
  auto_followups_off: boolean;
  bed_can_be_split: boolean;
  cancelled_at: string | null;
  created_at: string;
  updated_at: string;
  /** Computed on detail/create/update responses: WARN, never a hard block —
   *  a double booking across two platforms is exactly what must be SEEN. */
  overlap_warning: boolean;
  overlapping_booking_ids: number[];
}

// ── Guest-communication automation (Session 9, D30–D33) ─────────

export type AutomationMode = "off" | "full_series" | "custom";
export type BedSetup = "double" | "two_singles";
/** RENT-FIN-3 added the pre-arrival mail with the bed question (automatic on
 *  a unit whose bed can be split) and the payment reminder (prepared by the
 *  ERP, sent by a person). */
export type GuestTouchpoint =
  | "on_booking" | "before_7d" | "before_1d" | "during_stay" | "after_3d" | "review_7d"
  | "indemnity_reminder" | "bitcoin_payment" | "before_7d_beds" | "balance_reminder";
/** Sent by hand, never by the runner (D127) — an iCal booking has no guest
 *  address at import, so a date trigger would skip every platform stay.
 *  GS-1 added the indemnity reminder, manual for the D32 reason. */
export type ManualGuestTouchpoint = "on_booking" | "indemnity_reminder" | "bitcoin_payment";
export type GuestTouchpointState =
  | "off" | "manual" | "scheduled" | "due" | "sent" | "failed" | "skipped" | "window_missed";

export interface GuestTouchpointStatus {
  touchpoint: GuestTouchpoint;
  /** False when the schedule drops it (during_stay on stays under 3 nights). */
  applicable: boolean;
  enabled: boolean;
  /** True for touchpoints with a send button instead of a schedule. */
  manual: boolean;
  /** RENT-FIN-3: goes on its own, without a series (the bed question). */
  automatic: boolean;
  due_date: string | null;
  last_valid_date: string | null;
  state: GuestTouchpointState;
  sent_at: string | null;
  mail_id: number | null;
  error: string | null;
  /** GUEST-COMM-2: how a sent message went out. "manual" = pasted into the
   *  Airbnb chat or WhatsApp by a person; null while nothing was sent. */
  sent_via: "email" | "manual" | null;
  /** Who marked it as sent by hand; null for mails. */
  marked_by_name: string | null;
  template_source: "property" | "default" | null;
  /** Placeholders the template uses that would render empty for THIS booking —
   *  a valid template that is still incomplete here (e.g. {{booklet_url}} on a
   *  property with no booklet link). */
  empty_placeholders: string[];
}

export interface GuestAutomationStatus {
  booking_id: number;
  mode: AutomationMode;
  touchpoints_selected: GuestTouchpoint[];
  prerequisites: {
    guest_email: boolean;
    /** There is an address and it looks like one (GL-1b). False = copying is
     *  the way for this guest, not an error (GUEST-COMM-2). */
    guest_email_valid: boolean;
    guest_name: boolean;
    status_ok: boolean;
    account_configured: boolean;
  };
  touchpoints: GuestTouchpointStatus[];
}

export interface GuestMessageTemplate {
  id: number;
  /** null = global default for every property without its own override. */
  property_id: number | null;
  property_name: string | null;
  touchpoint: GuestTouchpoint;
  subject: string;
  body_html: string;
  /** GS-1: German version; null = German guests get the English text. */
  subject_de: string | null;
  body_html_de: string | null;
  updated_at: string;
}

export interface SuggestedGuestTemplate {
  touchpoint: GuestTouchpoint;
  subject: string;
  body_html: string;
  subject_de: string;
  body_html_de: string;
}

// ── Guest site + online indemnity (GS-1) ────────────────────────

export type GuestLanguage = "en" | "de";

export interface GuestLinks {
  language: GuestLanguage;
  guest_folder: string;
  indemnity: string;
}

export type IndemnityStatus = "matched" | "ambiguous" | "unmatched" | "test" | "unreadable";

export interface IndemnityBookingRef {
  id: number;
  property_name: string | null;
  guest_name: string | null;
  check_in: string;
  check_out: string;
  status: string;
}

export interface IndemnitySubmission {
  id: number;
  tenant_id: number;
  mail_id: number | null;
  status: IndemnityStatus;
  error: string | null;
  matched_manually: boolean;
  text_version: string | null;
  text_language: string | null;
  unit_slug: string | null;
  property_id: number | null;
  property_name: string | null;
  arrival: string | null;
  departure: string | null;
  guest_name: string | null;
  guest_email: string | null;
  guest_phone: string | null;
  adults: number | null;
  children: number | null;
  other_adults: string | null;
  indemnity_accepted: boolean;
  privacy_accepted: boolean;
  signature: string | null;
  submitted_at: string | null;
  /** Set once the 3-year retention blanked the personal fields. */
  anonymized_at: string | null;
  person_id: number | null;
  booking: IndemnityBookingRef | null;
  candidates: IndemnityBookingRef[];
}

export interface BookingGuestSite {
  booking_id: number;
  language: GuestLanguage;
  language_source: "crm_person" | "default";
  guest_slug: string | null;
  links: GuestLinks | null;
  indemnity: IndemnitySubmission | null;
  reminder_due: boolean;
  open_reviews: number;
  /** GS-IND-OFF: off = no online link, no "no indemnity yet" (paper at check-in). */
  indemnity_online: boolean;
}

/** GS-1 review round: one NightsBridge booking or cancellation mail. */
export type BookingImportStatus =
  | "created" | "merged" | "updated" | "cancelled" | "unmatched" | "unreadable" | "dismissed";

export interface BookingImport {
  id: number;
  mail_id: number | null;
  kind: "new" | "cancel";
  status: BookingImportStatus;
  error: string | null;
  resolved_manually: boolean;
  nb_ref: string | null;
  source_label: string | null;
  ota_ref: string | null;
  room_name: string | null;
  property_id: number | null;
  property_name: string | null;
  arrival: string | null;
  departure: string | null;
  guest_name: string | null;
  guest_email: string | null;
  guest_phone: string | null;
  adults: number | null;
  total_amount: string | null;
  booking_id: number | null;
  created_at: string;
}

/** RENT-MAIL-1: another name NightsBridge uses for a unit. "learned" when
 *  somebody chose the unit for a booking mail, "manual" when typed on the unit. */
export interface RoomAlias {
  id: number;
  property_id: number;
  name: string;
  origin: "learned" | "manual";
  created_at: string;
}

export interface InventoryLine {
  section: string;
  name: string;
  quantity: string | null;
}

export interface InventoryItem extends InventoryLine {
  id: number;
  sort_order: number;
}

export interface PropertyInventory {
  property_id: number;
  items: InventoryItem[];
  updated_at: string | null;
  suggestion_label: string;
  suggestion: InventoryLine[];
}

export interface GuestTemplatesResponse {
  templates: GuestMessageTemplate[];
  touchpoints: GuestTouchpoint[];
  manual_touchpoints: GuestTouchpoint[];
  placeholders: string[];
  /** Researched starting texts (Session 21) — offered per touchpoint, never
   *  applied without a click on any scope the seed migration left alone. */
  suggestions: SuggestedGuestTemplate[];
}

export interface GuestAutomationPreview {
  touchpoint: GuestTouchpoint;
  to_addr: string | null;
  subject: string;
  body_html: string;
  signature_html: string;
  template_source: "property" | "default";
  /** GS-1: the language this guest gets. */
  language: GuestLanguage;
  /** GUEST-COMM-2: the same message as plain text for a chat (links spelled
   *  out, team signature as text, no subject). */
  chat_text: string;
  /** BTC-PHANTOM-1: the Bitcoin link is not made yet; the texts carry a
   *  placeholder address until the message is sent or copied. */
  sample_link: boolean;
  /** RENT-FIN-3: what to know before sending (payment reminder only). */
  warnings: string[];
}

// ── RENT-FIN-3: the payment reminder ────────────────────────────

export interface RentalFollowup {
  kind: "reminder" | "contact" | "release";
  due_on: string;
  task_id: number | null;
  closed_at: string | null;
  note: string | null;
}

export interface BalanceReminder {
  booking_id: number;
  /** A reminder makes sense now: we collect, confirmed, not arrived, open. */
  applies: boolean;
  reason: string | null;
  open_amount: string | null;
  link_sent_on: string | null;
  /** The day the ERP asks for the reminder (task, mail, bell). */
  reminder_day: string | null;
  sent_at: string | null;
  sent_channel: "email" | "manual" | null;
  last_error: string | null;
  guest_email: string | null;
  guest_email_valid: boolean;
  auto_followups_off: boolean;
  followups: RentalFollowup[];
}

/** `kind` marks the two meter-reading reminders so the UI can offer the input
 *  right on the item; the reading itself lives on the Booking. GS-1 added
 *  `inventory_check` (links the unit's printable list) and `indemnity` (ticks
 *  itself when the online indemnity is matched). */
export type ChecklistItemKind =
  | "generic" | "meter_reading_start" | "meter_reading_end" | "inventory_check" | "indemnity";
export type ChecklistAnchor = "check_in" | "check_out";

export interface RentalChecklistItem {
  id: number;
  property_id: number;
  booking_id: number | null;
  title: string;
  kind: ChecklistItemKind;
  /** List-name snapshot the item belongs to; null = ad-hoc ("General"). */
  group_name: string | null;
  due_date: string | null;
  sort_order: number;
  /** Shared completion: first completer wins, visible to everyone. */
  completed_by_user_id: number | null;
  completed_by_name: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface ChecklistTemplateItem {
  id: number;
  title: string;
  kind: ChecklistItemKind;
  anchor: ChecklistAnchor | null;
  offset_days: number;
  sort_order: number;
}

/** "booking" flows instantiate per stay; "standalone" lists (maintenance,
 *  amenities) run as rounds — recurrence_months auto-starts the next round
 *  once the previous one is fully completed. */
export type ChecklistTemplateKind = "booking" | "standalone";

export interface ChecklistTemplate {
  id: number;
  /** null = default template for every property without its own. */
  property_id: number | null;
  name: string;
  kind: ChecklistTemplateKind;
  recurrence_months: number | null;
  items: ChecklistTemplateItem[];
}

export type LedgerEntryType = "investment" | "income" | "expense";

export interface LedgerEntry {
  id: number;
  property_id: number;
  booking_id: number | null;
  entry_type: LedgerEntryType;
  category: string;
  amount: string;
  entry_date: string;
  note: string | null;
  /** Derived from meter readings — locked against manual edit/delete (409);
   *  corrections go through the readings on the booking. */
  is_auto: boolean;
  /** The paid incoming invoice this entry books (FB10, IMP3), or null. */
  incoming_invoice_id: number | null;
  created_by_user_id: number | null;
  created_at: string;
}

/** All raw sums included so the UI can show the derivation (4d precedent). */
export interface Roi {
  total_investment: string;
  total_income: string;
  total_expense: string;
  net_result: string;
  roi_pct: string | null;
  first_investment_date: string | null;
  years_elapsed: string | null;
  annualized_roi_pct: string | null;
}

export interface PropertyRoi extends Roi {
  property_id: number;
  property_name: string;
  is_active: boolean;
}

/** `GET /properties/{id}/roi` — the figures plus WHOSE they are (Session RS).
 *  ROI is kept per BUILDING, so asking a unit answers with its building's
 *  numbers and names it here. */
export interface PropertyRoiScope extends Roi {
  scope_property_id: number;
  scope_property_name: string;
}

export interface RoiSummary {
  items: PropertyRoi[];
  totals: Roi;
}

export interface SyncResult {
  source: string;
  created: number;
  updated: number;
  cancelled: number;
  skipped: number;
  errors: string[];
}

// ── Mail (Session 7 backend, Session 8 UI) ──────────────────────────────
// Mail is tenant-BOUND (class 4): the API only ever returns the active
// company's mailbox; tenant A has no account until phase 2.

export interface MailListItem {
  id: number;
  tenant_id: number;
  account_key: string;
  imap_folder: string;
  subject: string | null;
  from_addr: string;
  from_name: string | null;
  to_addrs: string[];
  /** Server-built 160-char preview (text or de-styled HTML). */
  snippet: string | null;
  thread_id: string;
  received_at: string;
  read_at: string | null;
  replied_at: string | null;
  starred: boolean;
  attachment_count: number;
}

export interface MailAttachment {
  id: number;
  filename: string;
  mime_type: string;
  size_bytes: number;
  /** Set for inline images — body_html references them as cid:<content_id>;
   *  rewrite those to the authenticated download URL before rendering. */
  content_id: string | null;
}

export interface MailContactLink {
  id: number;
  person_id: number | null;
  person_name: string | null;
  company_id: number | null;
  company_name: string | null;
  match_type: string;
}

export interface MailDetail extends MailListItem {
  cc_addrs: string[];
  message_id: string | null;
  in_reply_to: string | null;
  /** NEVER render raw — DOMPurify first (mail can carry XSS payloads). */
  body_html: string | null;
  body_text: string | null;
  soft_deleted: boolean;
  sent_by_user_id: number | null;
  attachments: MailAttachment[];
  contact_links: MailContactLink[];
}

export interface InboxResponse {
  items: MailListItem[];
  total: number;
  /** Unread count of the current folder — feeds the nav badge. */
  unread: number;
}

/** The mailboxes THIS user may work with — the source for the switcher (D97)
 *  and the sender picker. Company mailboxes are listed regardless of the active
 *  company (D17 precedent: existence, not content), so the UI can explain an
 *  empty inbox; someone else's personal mailbox is never listed (D94). */
export interface MailAccount {
  account_key: string;
  address: string;
  display_name: string;
  tenant_id: number | null;
  /** Internal name ("tenant B" / "tenant A") — keys the company colour. */
  tenant_name: string | null;
  tenant_display_name: string | null;
  /** "company" = shared with everyone holding the company; "personal" = private. */
  scope: "company" | "personal";
  owner_user_id: number | null;
  /** "db" = editable in Settings; "env" = the Session 7 fallback, read-only. */
  source: "db" | "env";
  config_id: number | null;
  can_receive: boolean;
  can_send: boolean;
  credentials_readable: boolean;
}

/** One choice in the "Block sender" dialog (MAIL-BLOCK). */
export interface BlockOption {
  kind: "address" | "domain";
  value: string;
  /** Set = not available, and why. */
  refusal: string | null;
  mail_count: number;
  senders: string[];
  subjects: string[];
}

export interface BlockPreview {
  options: BlockOption[];
  mailboxes: string[];
}

export interface BlockedSender {
  id: number;
  tenant_id: number;
  mailbox: string;
  kind: "address" | "domain";
  value: string;
  /** Whether the mail server blocks it too. The app hides it either way. */
  server_state: "pending" | "active" | "failed";
  server_error: string | null;
  created_at: string;
}

export interface BlockResult {
  hidden_count: number;
  blocks: BlockedSender[];
}

/** Full configuration for the settings screens. Never carries a password —
 *  `*_password_set` says whether one is stored, the value stays server-side. */
export interface MailAccountDetail extends MailAccount {
  imap_host: string;
  imap_port: number;
  imap_user: string;
  imap_password_set: boolean;
  smtp_host: string;
  smtp_port: number;
  smtp_user: string;
  smtp_password_set: boolean;
  active: boolean;
  /** MK-3. Where replies to mail from THIS mailbox go; empty means no
   *  `Reply-To` header at all, so a reply goes to the address itself. Set on
   *  the newsletter mailbox, which is send-only and never polled — without it a
   *  reply lands in a box nobody opens. It is per-mailbox, so setting it here
   *  cannot affect any other one. */
  reply_to: string | null;
  /** MK-2 Teil B. Keep this mailbox out of the Mail module's switcher and the
   *  composer's sender picker. NOT an off switch — it stays fully live for the
   *  newsletter, which resolves it by key. */
  hidden_in_mail_module: boolean;
}

export interface MailAccountTestResult {
  imap_ok: boolean;
  imap_error: string | null;
  smtp_ok: boolean;
  smtp_error: string | null;
}

// AI drafting (D25-D28): context items resolve backend-side; style-flagged
// items switch the prompt from brand voice to tone imitation.
export interface AiSnippet {
  label: string;
  text: string;
  is_style_sample: boolean;
}

export interface AiMailRef {
  mail_id: number;
  is_style_sample: boolean;
}

export interface AiDraftRequest {
  kb_paths: string[];
  snippets: AiSnippet[];
  reference_mails: AiMailRef[];
  instructions?: string;
  /** Set = refine mode: revise this draft instead of writing fresh. */
  current_draft?: string;
}

export interface AiDraftResponse {
  draft_text: string;
  model: string;
  /** Context labels the input budget could not fit (D143). Empty in the normal
   *  case; the card names them rather than letting the draft look complete. */
  dropped_context: string[];
  /** Context kept but shortened to the part relevant to this mail (22-C).
   *  Distinct from `dropped_context`: read in part, not ignored. */
  condensed_context: string[];
}
// (KB search results reuse the existing KbSearchHit above.)

// ── POS (Session 16) ────────────────────────────────────────────────────────
// Tenant-BOUND like Finance and Staff: every call below works in the active
// company, so there is no `?tenant=` escape and no "both companies" view. Money
// arrives as a string (Decimal on the wire), same as Finance — never a float.

export interface PosProduct {
  id: number;
  tenant_id: number;
  name: string;
  category: string | null;
  /** GROSS, i.e. what the guest hands over. VAT is backed out of it. */
  price: string;
  active: boolean;
  /** Quick key on the dashboard till widget. A property of the product, not of
   *  the user: the counter is shared by all three of them. */
  is_favourite: boolean;
  image_url: string | null;
  /** Ever sold. Such a product can only be deactivated, never deleted — its
   *  receipts point at it. */
  was_sold: boolean;
  created_at: string;
  updated_at: string;
}

export interface PosSaleLine {
  id: number;
  product_id: number;
  /** Snapshot of the product name at the time of sale, not a live lookup. */
  description: string;
  category: string | null;
  quantity: string;
  unit_price: string;
  line_total: string;
  sort_order: number;
}

export type PosPaymentStatus = "pending" | "settled" | "failed";

export interface PosSale {
  id: number;
  tenant_id: number;
  receipt_number: string;
  seller_user_id: number | null;
  seller_name: string | null;
  sold_at: string;
  payment_method: string;
  payment_label: string;
  payment_status: PosPaymentStatus;
  payment_reference: string | null;
  paid_at: string | null;
  currency: string;
  subtotal_amount: string;
  vat_amount: string;
  total_amount: string;
  /** GS-BTC: the Bitcoin discount, already off total_amount. */
  discount_amount: string;
  discount_percent: string | null;
  voided_at: string | null;
  void_reason: string | null;
  note: string | null;
  lines: PosSaleLine[];
  delivery: PosSaleDelivery;
  /** FIN-PL-1: set = this sale counts. `recorded_via` without it says why not;
   *  both null = paid, and nobody has decided. */
  recorded_at: string | null;
  recorded_via: PosRecordedVia | null;
  /** Settles-later methods only (POS-BTC-1); null for cash. */
  payment_stage: PosPaymentStage | null;
  payment_flag: PosPaymentFlag | null;
  payment_released_at: string | null;
  /** POS-BTC-2: what BTCPay saw arrive; empty for cash and unpaid sales. */
  remote_payments: PosRemotePayment[];
  /** BTCPay's own page for the invoice. Needs a BTCPay login. */
  payment_link: string | null;
}

export type PosRecordedVia =
  | "receipt_printed"
  | "receipt_opened"
  | "receipt_shared"
  | "manual"
  | "internal"
  | "before_rule";

/** One payment on a Bitcoin invoice: on-chain `<txid>-<vout>`, Lightning the
 *  payment hash. */
export interface PosRemotePayment {
  method: "lightning" | "onchain" | string;
  id: string;
  status: string;
}

// ── Bitcoin at the till (POS-BTC-1) ─────────────────────────────────────────

/** What the payment screen says. Derived on the server from the sale and
 *  BTCPay's status together; the browser never decides a sale is paid. */
export type PosPaymentStage =
  | "awaiting_payment"
  | "partially_paid"
  | "confirming"
  | "paid"
  | "expired"
  | "cancelled"
  | "invalid"
  | "late_payment_confirming"
  | "not_started";

/** Why a person should look (D2): money that came after the till gave up, or
 *  a partial payment that has to be refunded in BTCPay. */
export type PosPaymentFlag =
  | "paid_after_cancel"
  | "paid_after_expiry"
  | "partial_payment"
  | "overpaid"
  | "marked_in_btcpay";

export interface PosSalePayment {
  sale_id: number;
  receipt_number: string;
  payment_status: PosPaymentStatus;
  stage: PosPaymentStage | null;
  flag: PosPaymentFlag | null;
  remote_status: string | null;
  remote_additional_status: string | null;
  amount: string;
  currency: string;
  amount_sats: number | null;
  /** BIP21 with a `lightning=` parameter: the string behind the one QR. */
  payment_uri: string | null;
  bolt11: string | null;
  onchain_address: string | null;
  expires_at: string | null;
  /** Server-computed, because the device's own clock is not trusted. */
  seconds_left: number | null;
  released_at: string | null;
  cancelled_at: string | null;
  last_checked_at: string | null;
  last_error: string | null;
  can_cancel: boolean;
  can_release: boolean;
  voided_at: string | null;
  void_reason: string | null;
  /** POS-BTC-2: listen for a Bolt Card now, beside the QR. */
  card_ready: boolean;
  /** Why a card cannot pay this sale, when the counter should know (over the limit). */
  card_note: string | null;
}

// ── Handing the receipt to the guest (Session 16-B) ─────────────────────────

/** Three facts, deliberately NOT one "delivered" flag.
 *
 *  The system knows the receipt was made AVAILABLE (issued), whether somebody
 *  OPENED it (retrieved), and whether staff PUSHED it out from their own device
 *  (sent). It cannot know the guest received it — someone who ignores the QR
 *  code leaves no trace at all. That limit belongs in the wording on screen. */
export interface PosSaleDelivery {
  /** How many links this sale has had. Re-showing the QR mints another, because
   *  the plaintext token of the first is not recoverable. */
  link_count: number;
  issued_at: string | null;
  /** Every open counts, including a staff preview — a public route cannot tell
   *  a guest's phone from the till by anything it could trust. */
  retrieved_count: number;
  first_retrieved_at: string | null;
  last_retrieved_at: string | null;
  sent_at: string | null;
}

/** A freshly minted link. `url` carries the plaintext token and comes back
 *  exactly once — afterwards it can only be replaced, never recovered. */
export interface PosReceiptLink {
  link_id: number;
  url: string;
  issued_at: string;
  delivery: PosSaleDelivery;
}

/** What the guest sees at /r/{token}. Company details only, no tenant id, no
 *  sale id, no product ids — the receipt they were handed and nothing more. */
export interface PublicReceipt {
  company: {
    name: string;
    registration_no: string | null;
    /** Only present when the company is actually VAT-registered. */
    vat_number: string | null;
    address: string | null;
  };
  receipt_number: string;
  sold_at: string;
  seller_name: string | null;
  payment_label: string;
  currency: string;
  subtotal_amount: string;
  vat_amount: string;
  total_amount: string;
  discount_amount: string;
  discount_label: string | null;
  vat_rate_label: string;
  lines: { description: string; quantity: string; unit_price: string; line_total: string }[];
  note: string | null;
  voided: boolean;
  voided_at: string | null;
  void_reason: string | null;
}

/** Registered methods, including the ones with no device behind them yet — the
 *  till shows those greyed out with their reason rather than hiding them. */
export interface PosPaymentMethod {
  code: string;
  label: string;
  available: boolean;
  unavailable_reason: string | null;
  /** False = listed, but not offered at the till (card, since POS-BTC-2). */
  shown: boolean;
  /** GS-BTC: Bitcoin is this many percent cheaper; null = no discount. */
  discount_percent: string | null;
}

export interface PosJournalGroup {
  key: string;
  label: string;
  count: number;
  quantity: string | null;
  total: string;
}

export interface PosJournal {
  tenant_id: number;
  date_from: string;
  date_to: string;
  currency: string;
  sale_count: number;
  /** Voided by a person. Bitcoin sales the till gave up on are counted below. */
  voided_count: number;
  payment_failed_count: number;
  /** Bitcoin sales still waiting for BTCPay — in no total yet. */
  payment_pending_count: number;
  /** Paid but not recorded, so in no total: waiting for somebody to decide. */
  undecided_count: number;
  undecided_total: string;
  /** Set aside as internal use or a test. */
  internal_count: number;
  total_gross: string;
  total_vat: string;
  total_net: string;
  /** GS-BTC: Bitcoin discounts of the counted sales (categories − this = gross). */
  total_discount: string;
  by_payment_method: PosJournalGroup[];
  by_category: PosJournalGroup[];
  by_seller: PosJournalGroup[];
  by_day: PosJournalGroup[];
}

// ── Invoice corrections, sending and recurring (extra round, 2026-07-29) ──

export interface RevisionLine {
  description: string;
  quantity: string;
  unit_price: string;
  line_total: string;
}

export interface RevisionChange {
  field: string;
  /** How to render before/after: date | money | text | lines. */
  kind: "date" | "money" | "text" | "lines";
  before: string | null;
  after: string | null;
  before_lines: RevisionLine[];
  after_lines: RevisionLine[];
}

export interface InvoiceRevision {
  id: number;
  revision: number;
  changed_at: string;
  changed_by_name: string | null;
  changes: RevisionChange[];
}

export interface InvoiceMailAccount {
  key: string;
  address: string;
  display_name: string;
  is_personal: boolean;
  /** The shared mailbox of the company the invoice belongs to. */
  is_invoice_company: boolean;
}

export interface InvoiceMailResult {
  invoice: Invoice;
  mail_id: number;
  contact_linked: boolean;
}

export interface RecurringPreviewItem {
  /** True for the invoice you are standing on — the first row of the series. */
  exists: boolean;
  invoice_id: number | null;
  /** Stops at the date: the last two digits are drawn when the row is inserted. */
  invoice_number_prefix: string;
  issue_date: string;
  due_date: string;
  total_amount: string;
  line_descriptions: string[];
}

export interface AddressSuggestion {
  kind: "person" | "company";
  id: number;
  name: string;
  email: string;
  tenant_id: number;
}

export interface PosMethodTotal {
  method: string;
  label: string;
  count: number;
  total: string;
}

export interface PosToday {
  tenant_id: number;
  tenant_name: string;
  business_date: string;
  currency: string;
  sale_count: number;
  total: string;
  by_method: PosMethodTotal[];
  voided_count: number;
}

// ── Automatic document intake (Session 25) ──────────────────────────────────

/** A watched OneDrive folder. The folder decides which company a draft is
 *  booked to — the document's own letterhead never does. */
export interface IntakeFolder {
  id: number;
  tenant_id: number;
  remote_path: string;
  label: string | null;
  enabled: boolean;
  /** False until the folder's first check has been dealt with. The first check
   *  IMPORTS what is in the folder — it is a to-pay queue, so its contents are
   *  open invoices. It only stops and asks when it finds more documents than a
   *  queue plausibly holds, which is the signature of a wrong path. */
  initial_scan_done: boolean;
  /** BOT-BELEG-1: set for a folder of receipts that are already paid ("tenant A
   *  card"). A cleanly read slip is booked as paid and filed by its date. */
  receipts_paid_by: string | null;
  /** `documents`: an inbox whose files are recognised and put into their month
   *  (RENT-FIN-5). `invoices`: a to-pay folder whose files become drafts. */
  purpose: "invoices" | "documents";
  /** A `box:` folder: its files arrive on the server (the bot drops them),
   *  there is nothing in OneDrive to sync. */
  on_box: boolean;
  /** Documents sitting in the mirror right now. Only meaningful while the
   *  first check is still open. */
  pending_count: number;
  last_scan_at: string | null;
  last_error: string | null;
  local_dir: string | null;
  /** "missing" = the sync job has never copied this folder to the server, so
   *  there is nothing to read however full the OneDrive folder is. Distinct
   *  from "empty" on purpose: reporting both as "0 drafts" is what made a
   *  missing timer look like a broken scanner. */
  mirror_state: "missing" | "empty" | "populated";
  created_at: string;
}

export type IntakeFileStatus =
  | "baseline"
  | "pending"
  | "processed"
  | "not_an_invoice"
  | "failed"
  /** Only in a folder for documents: a person has to say what it is. */
  | "unknown";

/** One file the watcher has seen. Every outcome has a row, including the ones
 *  that produced no draft — otherwise "nothing was silently dropped" would be
 *  a claim nobody could check. */
export interface IntakeFile {
  id: number;
  folder_id: number;
  tenant_id: number;
  file_key: string;
  file_name: string;
  size_bytes: number | null;
  status: IntakeFileStatus;
  attempts: number;
  error: string | null;
  incoming_invoice_id: number | null;
  first_seen_at: string;
  processed_at: string | null;
}

export interface IntakeStatus {
  /** False when the server has no mirror directory: the feature is off, which
   *  is a different statement from "no documents arrived". */
  configured: boolean;
  mirror_path: string | null;
  control_file: string | null;
  poll_interval_minutes: number;
  folders: IntakeFolder[];
}

export interface IntakeScanResult {
  folders: number;
  baseline: number;
  created: number;
  failed: number;
  skipped: number;
  not_an_invoice: number;
  /** Held back: a folder's first check found more documents than a to-pay
   *  queue plausibly holds, so nothing was imported for it. */
  awaiting_confirmation: number;
  /** Folders whose mirror directory does not exist — the sync job has never run
   *  for them. Counted separately so "not connected" cannot read as "nothing
   *  arrived". */
  not_mirrored: number;
  /** Did the host actually pull from OneDrive before this scan (FB1)? False
   *  means only the local mirror was read — the on-demand timer is missing, or
   *  it did not answer in time. */
  mirror_refreshed: boolean;
  /** From folders for documents: recognised, and left for a person. */
  filed: number;
  unknown: number;
}

// ---- Expenses (EXP-1) ----

/** An expense IS an incoming invoice with `document_kind: "payment_slip"`,
 *  already settled as paid — this is the shape the Expenses screen reads, with
 *  the labels resolved server-side so the list never has to join a category
 *  list it might not have loaded yet. */
export interface Expense {
  id: number;
  tenant_id: number;
  /** The date on the slip. Decides the month, in the list and in the sheet. */
  spent_on: string;
  amount: string;
  currency: string;
  paid_to: string;
  category: string | null;
  category_label: string;
  paid_with: ExpensePaidWith | null;
  paid_with_label: string | null;
  paid_by_person: string | null;
  uncategorised: boolean;
  /** A photo or PDF is filed, or on its way to the company's folder. */
  has_document: boolean;
  created_at: string | null;
}

export type ExpensePaidWith = "company_card" | "cash" | "private_card";

export interface ExpenseCategoryOption {
  key: string;
  label: string;
  /** Added here because the fixed list was missing it. */
  custom: boolean;
}

export interface ExpenseCategoryTotal {
  key: string | null;
  label: string;
  amount: string;
}

export interface ExpenseMonthTotal {
  month: number;
  amount: string;
}

/** What became of `Expenses_<yyyy>.xlsx` in the company's accounting folder.
 *  Empty when both companies are in view, or filing is not set up. */
export interface ExpenseSheetState {
  /** The filing row, so the screen can retry it. The year's sheet has no
   *  document page of its own, so this is the only handle on it. */
  id: number | null;
  target: string | null;
  status: "queued" | "filed" | "failed" | null;
  error: string | null;
}

export interface ExpenseList {
  expenses: Expense[];
  total: string;
  currencies: string[];
  by_category: ExpenseCategoryTotal[];
  by_month: ExpenseMonthTotal[];
  sheet: ExpenseSheetState;
}

export interface RecordExpenseResult {
  expense: Expense;
  /** Set when the slip or the sheet could not be filed. The expense itself is
   *  recorded either way, which is why this is a note and not an error. */
  filing_note: string | null;
}

// ---- Profit and loss (FIN-PL-1) ----

export interface ProfitLossRow {
  key: string;
  label: string;
  /** Twelve amounts, January first. */
  months: string[];
  total: string;
  lines: number;
}

/** One currency's result. Two currencies are two of these, never a sum. */
export interface ProfitLossCurrency {
  currency: string;
  income: ProfitLossRow[];
  expenses: ProfitLossRow[];
  /** Money that moved and is neither: investments, loans, transfers. */
  excluded: ProfitLossRow[];
  income_months: string[];
  expense_months: string[];
  result_months: string[];
  income_total: string;
  expense_total: string;
  result: string;
  /** Inside the income, for the whole year. */
  vat_in_income: string;
  /** As of today, whatever year is in view. */
  receivable: string;
  payable: string;
}

/** One thing a note is about. With `choices` it is answered right there. */
export interface ProfitLossNoteItem {
  text: string;
  link: string | null;
  source: string | null;
  source_id: number | null;
  choices: { label: string; treatment: string }[];
}

export interface ProfitLossNote {
  code: string;
  text: string;
  level: "info" | "warning";
  link: string | null;
  items: ProfitLossNoteItem[];
}

export interface ProfitLoss {
  tenant_id: number;
  company: string;
  year: number;
  /** "Result", or what it lacks: "Result without stays". */
  result_name: string;
  missing: string[];
  currencies: ProfitLossCurrency[];
  notes: ProfitLossNote[];
  meaning: string;
  treatments: { key: string; label: string }[];
  sheet: ExpenseSheetState;
}

/** One payment behind a number, and the document it opens. */
export interface ProfitLossLine {
  section: "income" | "expense" | "excluded";
  key: string;
  label: string;
  day: string;
  amount: string;
  currency: string;
  party: string;
  reference: string;
  /** "wages" is a month's sum without names, for a reader without Staff. */
  source: "invoice" | "incoming_invoice" | "stay" | "payments" | "sale" | "employee" | "wages";
  source_id: number | null;
  category: string | null;
  treatment: string | null;
  editable: boolean;
}

// ---- Collaboration: channels, posts, resources, board (Session 22) ----

/** A channel is BOTH shapes (D131): `tenant_id === null` means a global channel
 *  spanning both companies, an id means a company channel. That is why every
 *  list is a union rather than a filter. */
export interface Channel {
  id: number;
  tenant_id: number | null;
  tenant_name: string | null;
  name: string;
  description: string | null;
  is_private: boolean;
  context_type: ChannelContextType | null;
  context_ref: number | null;
  created_by_user_id: number | null;
  created_at: string;
  archived_at: string | null;
  is_member: boolean;
  membership_role: "member" | "admin" | null;
  muted: boolean;
  /** Per-user favourite: sorts to the top of THIS user list only. */
  pinned: boolean;
  last_read_at: string | null;
  unread_count: number;
  post_count: number;
  last_post_at: string | null;
}

/** What a channel can be anchored to. Staff records are absent on purpose —
 *  class 4 does not get a second, weaker door (D131). */
export type ChannelContextType =
  | "booking"
  | "property"
  | "project"
  | "invoice"
  | "person"
  | "company"
  | "task";

export interface ChannelMember {
  user_id: number;
  user_name: string | null;
  role: "member" | "admin";
  muted: boolean;
  pinned: boolean;
  last_read_at: string | null;
  joined_at: string;
}

export interface ChannelPost {
  id: number;
  channel_id: number;
  author_user_id: number | null;
  /** "(removed user)" for a purged human author, the assistant's name for an AI
   *  post. Never guess from `author_user_id` being null — both carry null, and
   *  `author_kind` is the discriminator that keeps them apart. */
  author_name: string | null;
  author_kind: "user" | "ai";
  /** Null once deleted. The row still arrives from a poll as a tombstone, so a
   *  client that already rendered the body learns to drop it. */
  body_md: string | null;
  parent_id: number | null;
  created_at: string;
  edited_at: string | null;
  deleted: boolean;
}

export interface PostCreated {
  post: ChannelPost;
  /** The post summons the assistant. The RULE lives in the backend
   *  (`collaboration_ai.mentions_assistant`) — never re-implement it here, or
   *  the client and the Telegram bot would disagree about what a summons is. */
  assistant_requested: boolean;
}

/** `image` (23-X) is never created through POST /resources — it is born in the
 *  screenshot endpoint, which generates the filename. It renders inline on its
 *  post rather than in the pinned-resource panel. */
export type ResourceKind = "note" | "link" | "entity" | "mail" | "kb" | "kb_branch" | "image";

/** How far along the indexer is on a pinned branch (Session 22-C). Null for
 *  every other kind. */
export type IndexState = "pending" | "indexing" | "ready" | "error";

/** A pinnable subtree of the knowledge base (D146). `ref` is what the resource
 *  endpoint expects — the encoding lives in the backend, not in this file. */
export interface KbBranch {
  kind: "folder" | "topic";
  value: string;
  label: string;
  path: string;
  file_count: number;
  tenants: string[];
  curated: boolean;
  /** Nesting level below the company folder; drives the indent in the picker. */
  depth: number;
  ref: string;
}

/** What an `entity` resource may point at. */
export type ResourceEntityType =
  | "booking"
  | "property"
  | "project"
  | "invoice"
  /** The SUPPLIER bill (`/finance/incoming/{id}`), not the one we send.
   *  Missing until the Durchspiel of 2026-08-15 — and it is the document the
   *  whole FB10 scan chain exists to produce. */
  | "incoming_invoice"
  | "person"
  | "company"
  | "task";

/** A pinned resource. `label` is a stored SNAPSHOT of what the thing was called
 *  when it was pinned (D133), not a live lookup: resolving it on read would mean
 *  reading another module's rows for a user who may not hold that module. */
export interface ChannelResource {
  id: number;
  channel_id: number;
  post_id: number | null;
  kind: ResourceKind;
  label: string;
  ref: string | null;
  body: string | null;
  entity_type: string | null;
  entity_id: number | null;
  created_by_user_id: number | null;
  created_at: string;
  /** kind='kb_branch' only. Null everywhere else, so the panel renders one
   *  component for every kind instead of branching on the shape. */
  index_state: IndexState | null;
  index_files_total: number | null;
  index_files_done: number | null;
  index_chunks: number | null;
  index_error: string | null;
  indexed_at: string | null;
}

export interface Project {
  id: number;
  /** Null = belongs to no single company (D138). */
  tenant_id: number | null;
  name: string;
  description: string | null;
  created_by_user_id: number | null;
  created_at: string;
  archived_at: string | null;
  open_task_count: number;
  done_task_count: number;
}

export interface BoardColumn {
  key: BoardStage;
  label: string;
  tasks: Task[];
}

export interface Board {
  columns: BoardColumn[];
  /** How far back the Done column reaches. Shown in the UI so an absent task
   *  reads as "outside the window" rather than "lost". */
  done_window_days: number;
}

/** One line of the Streams widget: a post plus where it was said (22-B
 *  feedback round). Its own endpoint rather than N+1 channel reads. */
export interface ChannelActivity {
  post_id: number;
  channel_id: number;
  channel_name: string;
  channel_is_private: boolean;
  author_name: string | null;
  author_kind: "user" | "ai";
  excerpt: string;
  created_at: string;
  unread: boolean;
}

/** ── Notifications (Session 23-A) ──────────────────────────────────────────
 *  Derived server-side from the state of tasks, bookings, invoices and the
 *  staff inbox — there is no notifications table. `key` is stable across reads
 *  of the same fact, so it doubles as the React key. */
export interface NotificationItem {
  key: string;
  source: NotificationSourceKey;
  title: string;
  detail: string | null;
  /** Where clicking it goes. Every item is actionable. */
  url: string;
  /** When this became true (not when it was read). */
  since: string;
  severity: "info" | "warn";
  tenant_id: number | null;
  tenant_name: string | null;
  unread: boolean;
}

export type NotificationSourceKey =
  | "tasks"
  | "bookings"
  | "finance"
  | "staff_inbox"
  | "suggestions"
  | "newsletter"
  | "updates";

export interface NotificationSource {
  key: NotificationSourceKey;
  label: string;
  module: ModuleKey;
  /** False when the reader lacks the backing module. Deliberately distinct
   *  from an empty `items`: "you may not see this" is not "there is nothing". */
  available: boolean;
  items: NotificationItem[];
  /** How many this source really has. Larger than `items.length` when the
   *  display cap applied — the panel says so instead of truncating silently. */
  total: number;
}

export interface NotificationFeed {
  generated_at: string;
  unread: number;
  seen_at: string | null;
  sources: NotificationSource[];
}

export interface NotificationSourceChoice {
  key: NotificationSourceKey;
  label: string;
  module: ModuleKey;
  allowed: boolean;
  enabled: boolean;
}

export type NotificationDigest = "off" | "weekly_monday";

export interface NotificationSettings {
  sources: NotificationSourceChoice[];
  digest: NotificationDigest;
  digest_choices: NotificationDigest[];
  /** BOT-1b (blueprint E101): "HH:MM" in the installation's time zone, or "off". */
  messenger_reminder: string;
}

// ── Marketing (Session MK-1, sending path MK-2 Teil B) ──────────────────────
// The module holds subscribers, channels, consent — and since MK-2 Teil B the
// campaigns that go out to them, over the newsletter mailbox's own SMTP.

/** `both` is the NORMAL value, not the exception (MK-2 Teil A): the newsletter
 *  goes out bilingually in one mail, and only a stated preference narrows it to
 *  one language. Whether a `both` row never chose or chose both is read off
 *  `language_source` — `unknown` against `manual`.
 *
 *  ⚠️ Widening this union produces ZERO compiler errors on its own. It is
 *  consumed at one place in the whole app, and nothing indexed by it until
 *  `LANGUAGE_LABEL` in MarketingPage.tsx was written to make it exhaustive.
 *  Whoever adds a fourth value should check that record still exists. */
export type SubscriberLanguage = "de" | "en" | "both";
export type SubscriberLanguageSource = "imported" | "detected" | "unknown" | "manual";
/** `bounced` and `unsubscribed` are different facts and stay apart: the Brevo
 *  blocklist export carries a REASON, and only that file does — the contact
 *  export has no status column at all. */
export type SubscriberStatus = "active" | "unsubscribed" | "bounced";

export interface NewsletterSubscriber {
  id: number;
  tenant_id: number;
  email: string;
  first_name: string | null;
  last_name: string | null;
  language: SubscriberLanguage;
  language_source: SubscriberLanguageSource;
  status: SubscriberStatus;
  status_source: string | null;
  status_at: string | null;
  consent_source: string | null;
  consent_at: string | null;
  person_id: number | null;
  person_name: string | null;
  person_is_archived: boolean | null;
  import_batch_id: string | null;
  imported_at: string | null;
  created_at: string;
  updated_at: string;
  notes: string | null;
  /** Every channel of this subscriber's company, each with a yes or no (MK-5).
   *  ALL of them rather than only the ticked ones: "not on the magazine" is an
   *  answer the tile has to be able to show, and a row of ticks with no boxes
   *  cannot say which question was asked. */
  channels: SubscriberChannel[];
}

/** One channel and whether this subscriber is on it (MK-5). */
export interface SubscriberChannel {
  key: string;
  name: string;
  subscribed: boolean;
  /** False for the internal test list, which subscribers are never offered.
   *  The tile marks it so it does not sit among the real lists looking like
   *  something somebody chose. */
  is_public: boolean;
}

/** One mail the ERP read in the newsletter mailbox, or a website sign-up that
 *  arrived elsewhere (NL-WEB-1, `GET /marketing/intake`). */
export type NewsletterIntakeKind = "signup" | "bounce" | "other";
export type NewsletterIntakeStatus = "done" | "test" | "unreadable" | "open" | "dismissed";
export type NewsletterIntakeOutcome =
  | "created"
  | "subscribed"
  | "reactivated"
  | "updated"
  | "unchanged";

export interface NewsletterIntake {
  id: number;
  tenant_id: number;
  mail_id: number | null;
  kind: NewsletterIntakeKind;
  status: NewsletterIntakeStatus;
  outcome: NewsletterIntakeOutcome | null;
  email: string | null;
  name: string | null;
  language: string | null;
  /** tenant B-WEB-1: the company site's `Site` field ("tenant-b.example"); null = guest website. */
  site?: string | null;
  submitted_at: string | null;
  subscriber_id: number | null;
  error: string | null;
  subject: string | null;
  created_at: string;
  /** An unreadable sign-up, an open bounce whose subscriber is still active,
   *  or another mail nobody has looked at. Only these can be dismissed. */
  needs_action: boolean;
}

export interface NewsletterChannel {
  id: number;
  tenant_id: number;
  key: string;
  name: string;
  description: string | null;
  is_active: boolean;
  /** False for the internal test list (NL-WEB-1 sends it along). */
  is_public: boolean;
  subscriber_count: number;
}

export interface MarketingRowNote {
  line_number: number;
  email: string;
  detail: string;
}

/** The dry run and the real run return the SAME shape. That is not a
 *  convenience: it is what lets the screen show a preview that is the run. */
export interface MarketingImportReport {
  dry_run: boolean;
  file_sha256: string;
  blocklist_sha256: string;
  import_batch_id: string | null;
  data_rows: number;
  skipped_blank_rows: number;
  created: number;
  created_blocked: number;
  unchanged: number;
  unsubscribe_applied: number;
  differing_not_changed: number;
  rejected: number;
  duplicate_in_file: number;
  category_total: number;
  rejected_rows: MarketingRowNote[];
  differing_rows: MarketingRowNote[];
  duplicate_rows: MarketingRowNote[];
  language_to_check: MarketingRowNote[];
  blocklist_not_in_file: string[];
  blocklist_warnings: string[];
  language_by_value: Record<string, number>;
  language_by_source: Record<string, number>;
  status_after: Record<string, number>;
  consent_at_set: number;
  consent_source_without_date: number;
  without_first_name: number;
}


// ── Newsletter campaigns (MK-2 Teil B) ──────────────────────────────────────

/** Five, and the two that look optional are not. `cancelled` is the emergency
 *  stop for a run that takes 16-25 minutes; `failed` is a run that delivered
 *  NOTHING, because "no pending rows left" would otherwise call a campaign with
 *  zero deliveries sent.
 *
 *  There is no way back to `draft`: it is the state before the first send and
 *  never again. */
/** `automation`: a standing campaign answering an event, today only the welcome mail (tenant B-WEB-1). */
export type CampaignStatus = "draft" | "sending" | "sent" | "cancelled" | "failed" | "automation";

/** `sending` is committed BEFORE the SMTP handoff and is what makes a crash
 *  survivable: such a row is never picked up again, because a doubtful row a
 *  human looks at beats a silent duplicate to a real person. */
export type CampaignSendStatus = "pending" | "sending" | "sent" | "failed";

export interface NewsletterCampaign {
  id: number;
  tenant_id: number;
  /** The company this campaign belongs to, by name. Its subscribers, its
   *  mailbox and its consent all hang off that one field — so the screen names
   *  it rather than leaving it to be inferred from a recipient count of 0. */
  tenant_display_name: string;
  channel_id: number;
  /** Which list this goes to, named. Denormalised for the same reason
   *  `tenant_display_name` is: with two channels the id alone no longer says
   *  which list a campaign reaches, and a magazine draft that looks identical
   *  to a personal one is only caught by a recipient count nobody can check. */
  channel_key: string;
  channel_name: string;
  /** TWO subjects since MK-5. Which one a recipient sees follows the same rule
   *  as the bodies: their own language decides, and a `both` recipient gets them
   *  joined with " / " — which is exactly the string such a reader saw while
   *  this was one hand-joined field. */
  subject_en: string;
  /** May be empty. The mail then falls back to the English subject rather than
   *  going out with none, and only a campaign with NEITHER is refused at send. */
  subject_de: string;
  body_en: string;
  body_de: string;
  status: CampaignStatus;
  started_at: string | null;
  finished_at: string | null;
  sent_from_account_key: string | null;
  created_at: string;
  updated_at: string;
  /** Who this WOULD reach right now. Only meaningful on a draft; afterwards the
   *  ledger is the truth and `/progress` counts it. */
  recipient_estimate: number;
}

export interface NewsletterCampaignDetail extends NewsletterCampaign {
  /** Rendered by the SERVER through the same function the send uses, and shown
   *  in an iframe with `sandbox=""` — never `dangerouslySetInnerHTML`, because
   *  the mail carries its own `<style>` block whose rules would otherwise leak
   *  into the whole app. */
  preview_html: string;
  preview_account_key: string | null;
}

export interface NewsletterSendingAccount {
  key: string;
  address: string;
  display_name: string;
  /** True for a mailbox kept out of the Mail module — which means it exists to
   *  send campaigns. The list is ordered so these come FIRST, because the
   *  composer seeds its picker from the first entry and the old id order made
   *  the invoice address the default sender of a newsletter. */
  hidden_in_mail_module: boolean;
}

export interface NewsletterCampaignProgress {
  status: CampaignStatus;
  total: number;
  pending: number;
  sending: number;
  sent: number;
  failed: number;
}

/** One tracked destination of a campaign (MK-6).
 *
 *  ⚠️ Both pairs are carried, never just the filtered one. A fetch is not proof
 *  of a click: gateways and preview services request every URL in a mail, so
 *  `fetches` is what happened and `human_*` is what survived the classification.
 *  A wide gap between them is the finding, not noise to be hidden. */
export interface NewsletterLinkClicks {
  url: string;
  fetches: number;
  people: number;
  human_fetches: number;
  human_people: number;
}

export interface NewsletterCampaignClicks {
  fetches: number;
  people: number;
  human_fetches: number;
  human_people: number;
  /** Delivered mails, so the numbers have a denominator on screen. */
  recipients: number;
  links: NewsletterLinkClicks[];
}

export interface NewsletterCampaignSend {
  id: number;
  email: string;
  language_at_send: SubscriberLanguage;
  status: CampaignSendStatus;
  sent_at: string | null;
  error: string | null;
}

/** One addressee a DRAFT would reach if it went out now (MK-3).
 *
 *  Deliberately not the same shape as `NewsletterCampaignSend`: that one is the
 *  ledger — what was actually attempted, with a status and an error. This is a
 *  forecast that changes when somebody unsubscribes. Show only, no de-selecting
 *  (the operator, 2026-08-17): a per-campaign exception list would be a second
 *  definition of "who gets written to" beside the two status axes. */
export interface NewsletterCampaignRecipient {
  id: number;
  email: string;
  first_name: string | null;
  last_name: string | null;
  language: SubscriberLanguage;
}

export interface NewsletterTestSendResult {
  sent_to: string;
  from_address: string;
  from_display_name: string;
}

/** What the PUBLIC unsubscribe page is told. `kind: "test"` is the link a test
 *  send carries — answered 200 with no subscriber behind it, because a 404
 *  there reads as a broken feature. */
export interface UnsubscribeInfo {
  kind: "subscriber" | "test";
  /** Masked (`t****s@example.com`): the link gets forwarded, and a full address
   *  on a page with no login is a disclosure nobody authorised. */
  email_masked: string | null;
  unsubscribed: boolean;
}

/** One channel, as a stranger on the preference page is shown it (MK-4). */
export interface PreferenceChannel {
  id: number;
  key: string;
  name: string;
  description: string | null;
  subscribed: boolean;
}

/** What the PUBLIC preference page is told, and what it sends back.
 *
 *  Same token as the unsubscribe page — it hangs on the ledger row, so this
 *  link exists only inside a mail that was actually sent. `channels` is empty
 *  for `kind: "test"`: that literal is shared by every company's test send, so
 *  there is no company behind it and channels belong to a company. */
export interface NewsletterPreferences {
  kind: "subscriber" | "test";
  email_masked: string | null;
  /** True means "we will not write to this address at all". The page then shows
   *  no form, and the server refuses to write one — see `save_preferences`. */
  unsubscribed: boolean;
  language: SubscriberLanguage;
  channels: PreferenceChannel[];
}

/* ── Content catalogue (Session SO-1) ─────────────────────────────────────── */

/** What a catalogue entry IS.
 *
 *  `idea` is raw material the bot collected through `/idea` and nobody ever
 *  published as such — it feeds a blog draft. Keeping it in the same list as
 *  published work is deliberate: the question "do we have something about the
 *  solar install" is asked once and should not depend on knowing which of two
 *  screens the answer is on.
 *
 *  `newsletter` joined in BLOG-4 and is the blog's twin: the same material,
 *  gathered the same way, edited in the same composer, and then mailed instead
 *  of posted. It leaves through `POST /content/items/{id}/campaign` rather than
 *  through the WordPress push.
 */
/** `interview` (INTERVIEW-1): an article written from a recorded interview. It is
 *  created only at the recording, carries a quote check and an approval, and
 *  never changes type. */
export type ContentKind = "social" | "blog" | "idea" | "newsletter" | "reply" | "interview";
/** ⚠️ `used` and `discarded` describe MATERIAL, not a composed post (BLOG-1).
 *  They only ever appear on `kind: "idea"`, and both mean the same thing to a
 *  reader of the inbox: it is not pending any more. The difference is what
 *  happened — it became an article, or it was judged not worth one. */
export type ContentStatus =
  | "draft"
  | "published"
  | "partial"
  | "failed"
  | "used"
  | "discarded";
/** `magazine` (INTERVIEW-1) is recorded, never planned: the magazine is a Grav
 *  site the operator uploads to by hand. */
/** `wordpress` only on old catalogue rows (before tenant B-WEB-1) that could not be matched to a slug. */
export type ContentChannel = "facebook" | "instagram" | "x" | "website" | "wordpress" | "magazine";

export interface ContentAsset {
  id: number;
  kind: "image" | "video";
  /** Ready to use in `src` — the server hands out the path so the client never
   *  learns the storage layout. */
  url: string;
  mime: string;
  byte_size: number;
  width: number | null;
  height: number | null;
  /** Always null today: the backend image has Pillow but no `ffprobe`, and a
   *  guessed duration in a catalogue is worse than a blank one. */
  duration_s: number | null;
  alt_text: string | null;
  ocr_excerpt: string | null;
  origin: string;
  origin_url: string | null;
  created_at: string;
  /** How many entries use this file. The point of the bucket is reuse, so this
   *  is the difference between a photo worth keeping and one nobody reached for. */
  use_count: number;
}

export interface ContentPublication {
  id: number;
  channel: ContentChannel;
  /** ⚠️ `deleted` is real and load-bearing: SO-0 found eight published posts
   *  that had been removed afterwards with nothing anywhere noticing.
   *  `draft` arrived in SO-1-B: an unpublished WordPress article used to be
   *  filed as `failed`, which answers "did that go out?" with "it broke". */
  /** `planned` arrived in SO-2 Teil A and means "meant for this channel",
   *  nothing more: `external_id`, `permalink` and `published_at` are all null.
   *  It is deliberately not called `draft` — that value is already taken by the
   *  WordPress draft state the importer reads back. */
  status: "published" | "draft" | "failed" | "deleted" | "planned";
  external_id: string | null;
  permalink: string | null;
  text: string;
  published_at: string | null;
  checked_at: string | null;
  error: string | null;
}

export interface ContentItem {
  id: number;
  kind: ContentKind;
  status: ContentStatus;
  /** `import` means the catalogue reconstructed this from the channel itself,
   *  so it carries what the API still knows and not what the bot knew. */
  source: string;
  title: string | null;
  body: string;
  occurred_at: string;
  /** When this is meant to go out. Naive UTC without a zone suffix, like every
   *  timestamp this API returns — read it through `lib/datetime.ts` and never
   *  with a bare `new Date(s)`, which would take it as local time. */
  scheduled_at: string | null;
  /** No foreign key behind it, so this can name a user who no longer exists. */
  scheduled_by_user_id: number | null;
  /** The channels it is PLANNED for — not the same list as the ones it
   *  reached. `publications` holds both kinds and the status tells them apart. */
  planned_channels: ContentChannel[];
  /** Where an idea's content went when it left the inbox (BLOG-1). Set together
   *  with `status: "used"`, null for `discarded` and for everything else. */
  merged_into_item_id: number | null;
  publications: ContentPublication[];
  assets: ContentAsset[];
  /** BLOG-STREAMLINE: the company it belongs to, the German side of an
   *  article, which side is the original, and the author's notes. */
  tenant_id: number;
  title_de: string | null;
  body_de: string;
  source_lang: "en" | "de";
  notes: string;
  /** A sentence to show once after a save (e.g. text moved to the German
   *  tab). Never stored. */
  notice?: string | null;
}

export interface ContentItemList {
  total: number;
  items: ContentItem[];
}

export interface ContentAssetList {
  total: number;
  assets: ContentAsset[];
}

/** One approved hashtag, without the leading `#` — the hash is punctuation the
 *  channels require, not part of the word. */
export interface ContentTag {
  id: number;
  tag: string;
  group_label: string;
  position: number;
}

/** A tag the catalogue shows was actually used, and in how many entries. */
export interface ContentUsedTag {
  tag: string;
  count: number;
  /** Whether it is on the approved list. The interesting ones are the `false`
   *  rows: `#MapofAfrica` went out on 2026-08-22 and is on no list. */
  curated: boolean;
}

export interface ContentTagList {
  tags: ContentTag[];
  used: ContentUsedTag[];
}

/** One saved version of a company's voice specification (BLOG-2). The table is
 *  append-only, so this list only ever grows and the highest version is live. */
export interface ContentVoiceSpecVersion {
  id: number;
  version: number;
  note: string;
  created_at: string;
  created_by_user_id: number | null;
}

/** How this company sounds, as an editable row rather than as code.
 *
 *  ⚠️ `body` is `null` for a company that has never had one — tenant A is
 *  exactly that, on purpose. It is a state, not a gap: nothing in the codebase
 *  holds a default voice to fall back on, so the composer says so and declines
 *  to draft rather than writing in a stranger's register. */
export interface ContentVoiceSpec {
  body: string | null;
  version: number | null;
  note: string;
  created_at: string | null;
  history: ContentVoiceSpecVersion[];
  /** INTERVIEW-1: the blog and the magazine each have their own voice. */
  target: ContentVoiceTarget;
}

/** The answer to one drafting run (BLOG-2, single draft since the
 *  Durchspielrunde on 2026-08-28).
 *
 *  ⚠️ There is no `failures` list any more and no variant array: a single
 *  provider call cannot come back partial, so the route either returns this or
 *  raises. The three-angle shape cost 11 US cents a press and bought a choice
 *  the operator did not want — he does the final pass himself. */
export interface ContentSuggestion {
  /** Which tab the text belongs into (BLOG-STREAMLINE). */
  language: "en" | "de";
  model: string;
  text: string;
  /** Style anchors the token budget could not fit. Named rather than silently
   *  absent — "the draft ignored the corpus" has to be answerable. */
  dropped_anchors: string[];
  /** How many published articles were available as style anchors. Zero is
   *  legitimate and changes what the result is worth, so it is reported. */
  style_anchors_used: number;
  /** WHERE the tone came from, in words — "4 personal, 2 from the site
   *  (knowledge mount)" or "8 published from the catalogue" (BLOG-3
   *  Durchspielrunde). The second is the fallback, and it has to be visible:
   *  a knowledge mount that falls away produces a draft that still appears and
   *  sounds like nobody in particular. */
  style_corpus: string;
  /** Gallery markers the material carried and the draft came back without
   *  (BLOG-3). The instruction asking the model to keep them is a request and
   *  not a control, so this is the measurement — and the composer says so
   *  before "Use this draft" is pressed, which is the last moment anybody can
   *  notice that a set of pictures lost its place. */
  missing_galleries: number[];
}

/** One piece of material an article was folded out of, and its pictures
 *  (BLOG-3).
 *
 *  ⚠️ `assets` is already the INTERSECTION of the source's pictures and the
 *  article's current ones, computed server-side. A picture removed from the
 *  article in the composer is therefore absent here too — the screen and the
 *  push agree because they are told the same thing, not because both do the
 *  same arithmetic. */
export interface ContentGallery {
  /** What the `[gallery:N]` marker in the text names. The id and not the date:
   *  two pieces of material can share a date, and two on production do. */
  item_id: number;
  /** The marker itself, ready to be inserted into the text. Rendered by the
   *  server so the format lives in exactly one place. */
  marker: string;
  /** The source's first line, so a gallery can be named rather than numbered. */
  label: string;
  occurred_at: string;
  assets: ContentAsset[];
}

export interface ContentGalleryList {
  galleries: ContentGallery[];
}

/** The company-site panel of an article (tenant B-WEB-1), `GET/PUT
 *  /content/items/{id}/website`. Replaces the WordPress push. */
export interface ContentWebsitePublication {
  /** "draft" = pull request open, "published" = in the site's feed */
  status: string;
  slug: string | null;
  pr_url: string | null;
  pr_number: number | null;
  live_url: string | null;
  checked_at: string | null;
}

export interface ContentWebsiteState {
  github_configured: boolean;
  site_url: string | null;
  slug: string;
  slug_locked: boolean;
  title_en: string;
  title_de: string;
  body_de: string;
  excerpt_en: string;
  excerpt_de: string;
  cover_asset_id: number | null;
  cover_alt: string;
  marker_mismatch: string[];
  blockers: string[];
  publication: ContentWebsitePublication | null;
  source_lang: "en" | "de";
  /** Attached pictures no marker places: they close the article as a gallery. */
  tail_picture_ids: number[];
  /** Pictures that land on the page without a description. */
  undescribed_ids: number[];
  warnings: string[];
  company_name: string;
  website_company_name: string | null;
  can_move_company: boolean;
}

/** The site build of the article's pull request (BLOG-STREAMLINE). */
export interface ContentWebsiteBuild {
  state: "none" | "pending" | "success" | "failure" | "unknown" | "merged" | "closed";
  url: string | null;
  detail: string;
}

/** BTCPay as Settings shows it (CRED-UI-1). The key never comes back. */
export interface BtcpaySettings {
  url: string;
  store_id: string;
  api_key_set: boolean;
  ca_set: boolean;
  ca_subject: string | null;
  ca_expires_at: string | null;
  configured: boolean;
  armed: boolean;
  problem: string | null;
  from_env: string[];
  undecryptable: string[];
  open_payments: number;
}

export interface SocialSettings {
  facebook_page_id: string;
  facebook_token_set: boolean;
  instagram_account_id: string;
  x_api_key_set: boolean;
  x_api_secret_set: boolean;
  x_access_token_set: boolean;
  x_access_secret_set: boolean;
  x_user_id: string;
  meta_configured: boolean;
  x_configured: boolean;
  from_env: string[];
  undecryptable: string[];
}

/** Settings → Instance → Company website. Secrets come back as set / not set. */
export interface WebsiteSettings {
  base_url: string;
  repo: string;
  github_token_set: boolean;
  ftp_host: string;
  ftp_user: string;
  ftp_password_set: boolean;
  ftp_dir: string;
  media_base_url: string;
  undecryptable: string[];
}

/** What `POST /content/items/{id}/campaign` created (BLOG-4).
 *
 *  A campaign DRAFT, never a send — the parallel to the WordPress push is
 *  exact: that one creates a WordPress draft and leaves publishing to a human,
 *  this one creates a campaign draft and leaves sending to a human. */
export interface ContentCampaignCreated {
  campaign_id: number;
  /** The MATERIAL's company, which decides which mailing list this reaches.
   *  Not necessarily the company the switcher is on. */
  tenant_id: number;
  channel_id: number;
  channel_name: string;
  subject: string;
}

// ── GS-BTC: Bitcoin for a stay ───────────────────────────────────

/** open | awaiting_payment | confirming | paid | nothing_due */
export type BookingPayStage = "open" | "awaiting_payment" | "confirming" | "paid" | "nothing_due";

export interface PublicPayInvoice {
  payment_uri: string | null;
  bolt11: string | null;
  onchain_address: string | null;
  amount_btc: string | null;
  amount_sats: number | null;
  expires_at: string | null;
  /** Computed by the server: the guest's phone clock is not ours. */
  seconds_left: number | null;
  lightning: boolean;
}

/** GET /pay/{token} — the guest's page. The guest's name, never their contact details. */
export interface PublicPay {
  company_name: string;
  guest_name: string | null;
  unit_name: string;
  check_in: string;
  check_out: string;
  currency: string;
  stage: BookingPayStage;
  open_amount: string;
  bitcoin_amount: string;
  discount_amount: string;
  discount_label: string | null;
  lightning: boolean;
  valid_until: string;
  paid_amount: string;
  paid_at: string | null;
  invoice: PublicPayInvoice | null;
  available: boolean;
}

/** GET /pay/invoice/{token} — the customer's page for an outgoing invoice (INV-BTC-1).
 *  What the PDF already shows; no address, e-mail or line items. */
export interface PublicInvoicePay {
  company_name: string;
  invoice_number: string;
  recipient_name: string | null;
  issue_date: string;
  due_date: string;
  currency: string;
  stage: BookingPayStage;
  total_amount: string;
  open_amount: string;
  paid_amount: string;
  paid_at: string | null;
  lightning: boolean;
  invoice: PublicPayInvoice | null;
  available: boolean;
}

export interface BookingBitcoinPayment {
  id: number;
  status: "pending" | "settled" | "failed";
  list_amount: string;
  discount_amount: string;
  amount: string;
  amount_sats: number | null;
  methods: string;
  remote_status: string | null;
  flag: string | null;
  created_at: string;
  settled_at: string | null;
  invoice_url: string | null;
}

/** GET /bookings/{id}/bitcoin — the card on the booking. */
export interface BookingBitcoin {
  problem: string | null;
  currency: string;
  booking_value: string | null;
  amount_prepaid: string | null;
  open_amount: string;
  bitcoin_amount: string;
  discount_amount: string;
  discount_label: string | null;
  lightning: boolean;
  stage: BookingPayStage;
  paid_amount: string;
  link_url: string | null;
  link_valid_until: string;
  link_usable: boolean;
  /** GS-2: the link's days ran out before arrival, unpaid. */
  link_expired: boolean;
  payments: BookingBitcoinPayment[];
}


// ── Meeting recorder (MEET-1) ────────────────────────────────────────────────

export type MeetingStatus =
  | "recorded"
  | "uploading"
  | "transcribing"
  | "analysing"
  | "separating"
  | "done"
  | "failed";

export type MeetingLanguage = "en" | "de" | "mixed";

export interface Meeting {
  id: number;
  public_id: string;
  target_type: "person" | "company";
  target_id: number;
  title: string;
  participants: string;
  status: MeetingStatus;
  failure_reason: string | null;
  started_at: string | null;
  ended_at: string | null;
  duration_seconds: number | null;
  created_at: string;
  finished_at: string | null;
  recorded_by_user_id: number;
  recorded_by_name: string;
  consent_confirmed_at: string;
  consent_by_name: string;
  has_audio: boolean;
  has_minutes: boolean;
  in_progress: boolean;
  /** Feedback B: the spoken language chosen at the start. */
  language: MeetingLanguage;
  /** Sensitive meeting: minutes from the private (TEE) model. */
  private: boolean;
  /** INTERVIEW-1: ticked at the start; never afterwards. */
  is_interview: boolean;
  /** The exact consent sentence shown. Null on recordings from before INTERVIEW-1. */
  consent_text: string | null;
}

export interface MeetingGap {
  at_seconds: number;
  duration_seconds: number;
  kind: string;
}

export interface MeetingDetail extends Meeting {
  transcript: string | null;
  transcript_language: string | null;
  minutes_md: string | null;
  gaps: MeetingGap[];
  segment_count: number | null;
  audio_bytes: number | null;
  audio_deleted_at: string | null;
  audio_delete_after: string | null;
  stt_model: string | null;
  stt_seconds: number | null;
  minutes_model: string | null;
  analysis_seconds: number | null;
  mime_type: string;
  /** MEET-2: "How many people will speak?" at the start; null = automatic. */
  expected_speakers: number | null;
  /** How many voices the separation found; null = no speaker labels. */
  speaker_count: number | null;
  /** Names given afterwards, keyed by speaker number ("1": "a colleague"). */
  speaker_names: Record<string, string>;
  /** Why there are no labels, when the separation did not run. */
  speaker_note: string | null;
  diarization_seconds: number | null;
  /** Every part has its seekable copy, so the player knows its length. */
  playable: boolean;
  stage_started_at: string | null;
  /** Only while this recording is being transcribed right now. */
  estimated_ready_at: string | null;
  // INTERVIEW-1
  off_record: MeetingOffRecord[];
  /** The interview article written from this recording, if any. */
  article_item_id: number | null;
  /** An unpublished article keeps the audio past the usual 30 days. */
  audio_held_for_article: boolean;
}

export interface MeetingUploadStatus {
  status: MeetingStatus;
  received: number[];
  confirmed: boolean;
  total_bytes: number | null;
  manifest_sha256: string | null;
}

export interface MeetingFinalizeOut {
  confirmed: boolean;
  total_bytes: number;
  manifest_sha256: string;
  segment_count: number;
  status: MeetingStatus;
}

// ── INTERVIEW-1 — from a recorded interview to an article ───────────────────

export type ContentVoiceTarget = "blog" | "magazine";
export type InterviewForm = "portrait" | "qa";
export type InterviewTarget = "blog" | "magazine";

/** One stretch of an interview marked "off the record", with who and when. */
export interface MeetingOffRecord {
  id: string;
  start_seconds: number;
  end_seconds: number;
  by_name: string;
  at: string;
}

/** The check's verdict on one quote, recomputed on every read.
 *  `confirmed` = a red quote a person cleared after listening; `off_record` can
 *  never be cleared. */
export type InterviewQuoteStatus =
  | "verified"
  | "confirmed"
  | "not_found"
  | "other_speaker"
  | "off_record"
  | "no_original"
  | "no_transcript";

export interface InterviewQuote {
  article_key: string;
  article_text: string;
  kind: "quoted" | "answer";
  original_text: string;
  checked_text: string;
  status: InterviewQuoteStatus;
  raw_status: InterviewQuoteStatus;
  red: boolean;
  confirmable: boolean;
  at_seconds: number | null;
  detail: string;
  /** The transcript around the match: the check cannot see a quote taken out
   *  of context, a reader of this line can. */
  context: string;
  speaker_names: string[];
  confirmed_kind: "listened" | "not_spoken" | null;
  confirmed_by_name: string | null;
  confirmed_at: string | null;
}

export interface InterviewMagazine {
  slug: string;
  /** No default: only the site knows which folder numbers are taken. */
  folder_number: number | null;
  /** The site's category in both languages (data, not code: NI-1). */
  category_en: string;
  category_de: string;
  /** What category_en becomes as the page's cat_slug. */
  cat_slug: string;
  dek: string;
  meta: string;
  hero_credit: string;
}

export interface Interview {
  item_id: number;
  recording_id: number;
  recording_exists: boolean;
  /** True only if this user may read the recording (Contacts): the player
   *  is offered only then. */
  recording_readable: boolean;
  recording_title: string;
  recording_target_type: "person" | "company" | null;
  recording_target_id: number | null;
  recording_has_audio: boolean;
  audio_delete_after: string | null;
  private: boolean;
  spoken_language: "en" | "de";
  form: InterviewForm;
  target: InterviewTarget;
  /** The configured site of the target; empty when not configured. */
  site: string;
  interviewee_speaker: number;
  interviewee_name: string;
  speakers: { number: number; name: string }[];
  notes: string;
  off_record_count: number;
  generated_at: string | null;
  generated_model: string | null;
  stale: boolean;
  quotes: InterviewQuote[];
  sent_at: string | null;
  sent_by_name: string | null;
  approved_at: string | null;
  approved_by_name: string | null;
  approval_valid: boolean;
  /** Why the reading copy cannot be made yet. Empty = it can. */
  review_blockers: string[];
  /** Why the push or the magazine export cannot happen yet. Empty = it can. */
  publish_blockers: string[];
  magazine: InterviewMagazine;
  publication: {
    channel: string;
    status: string;
    permalink: string | null;
    published_at: string | null;
  } | null;
}

export interface InterviewGenerated {
  interview: Interview;
  model: string;
  quotes_listed: number;
  unreadable_quotes: number;
  had_quote_list: boolean;
  dropped_anchors: string[];
  missing_images: number[];
  style_corpus: string;
}

/** WA-FWD-1 — a WhatsApp Business message, forwarded from the tenant B phone's
 *  notification. `sender_label` is the notification title: a saved contact's
 *  NAME, or the number for an unsaved sender (then `sender_phone` is set too). */
export interface WhatsAppMessage {
  id: number;
  tenant_id: number;
  /** `reply` = our answer, pasted on the card; nothing sends it. */
  message_type: "notification" | "test" | "reply";
  /** For a reply: the incoming message it answers. */
  reply_to_id: number | null;
  sender_label: string;
  sender_phone: string | null;
  body: string;
  had_images: boolean;
  occurred_at: string;
  person_id: number | null;
  match_type: "phone" | "booking_phone" | "name" | "manual" | null;
  linked_by_name: string | null;
}

// GET /search (SUCHE-1). Groups arrive only for modules the caller holds; the
// server decides that per source, the header only renders what came back.
export interface SearchHit {
  kind: string;
  /** A string because a knowledge file is identified by its path. */
  id: string;
  title: string;
  subtitle: string | null;
  tenant_id: number | null;
  url: string;
}

export interface SearchGroup {
  kind: string;
  module: string;
  label: string;
  hits: SearchHit[];
}

export interface SearchResponse {
  q: string;
  groups: SearchGroup[];
}

// GET /instance/updates (UPD-1).
export interface HostUpdatePackage {
  name: string;
  from_version: string;
  to_version: string;
  kind: "security" | "other" | "kernel";
}

export type HostUpdateRunState = "idle" | "requested" | "running" | "done" | "failed" | "not_picked_up";

export interface HostUpdateRun {
  state: HostUpdateRunState;
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
  requested_at: string | null;
  log: string[];
}

export interface HostUpdates {
  configured: boolean;
  generated_at: string | null;
  stale: boolean;
  apt: {
    ok: boolean;
    packages: HostUpdatePackage[];
    security: number;
    other: number;
    kernel: number;
    running_kernel: string | null;
    newest_installed_kernel: string | null;
    reboot_required: boolean;
    reboot_required_by: string[];
  } | null;
  bf2: {
    ok: boolean;
    error: string | null;
    deployed: string | null;
    latest: string | null;
    behind: number | null;
    commits: { sha: string; date: string; subject: string }[];
  } | null;
  runs: Record<"apt" | "bf2", HostUpdateRun>;
  start_refused: string | null;
}

// ── RENT-FIN-1: payments for stays ──────────────────────────────

export type RentalCollection = "platform_collects" | "we_collect" | "own_invoice";
export type RentalPaymentSource =
  | "paybridge_card" | "nb_transfer" | "booking_payout" | "airbnb_payout"
  | "eft" | "bitcoin" | "refund" | "legacy";

export interface RentalPaymentLine {
  id: number;
  source: RentalPaymentSource;
  external_id: string | null;
  paid_on: string;
  state: "announced" | "bank_confirmed";
  origin: "mail" | "sheet" | "manual" | "conversion";
  /** This booking's share (gross) and its fee. */
  amount: string;
  fee: string | null;
  amount_gross: string;
  payment_fee: string | null;
  amount_net: string | null;
  counts_as_paid: boolean;
  shared_with_booking_ids: number[];
  settled_by_payment_id: number | null;
  settled_by_external_id: string | null;
  reverses_payment_id: number | null;
  mail_id: number | null;
  note: string | null;
  bank_confirmed_at: string | null;
  /** The bank line behind the tick. Without one, a person ticked it. */
  bank_line_on: string | null;
  bank_line_amount: string | null;
  editable: boolean;
}

export interface BookingMoney {
  booking_id: number;
  currency: string;
  collection: RentalCollection | null;
  collection_is_default: boolean;
  invoice_id: number | null;
  invoice_number: string | null;
  invoice_paid: string | null;
  value: string | null;
  paid: string;
  open: string | null;
  fees: string;
  net_received: string;
  status: "" | "paid" | "deposit_paid" | "payment_due" | "payout_expected" | "overdue" | "to_clarify" | "cancelled";
  status_text: string;
  due_on: string | null;
  payout_expected_on: string | null;
  link_sent_at: string | null;
  open_reviews: number;
  /** The transfer that can take what is open as bank charges. */
  charges_payment_id: number | null;
  payments: RentalPaymentLine[];
  bitcoin: { id: number; paid_on: string | null; amount: string; invoice_id: string | null }[];
}

/** One line of Rentals → Payments: what needs a person, and what only waits. */
export interface RentalPaymentTodo {
  kind:
    | "overdue" | "payout_late" | "check" | "unreadable_mail" | "unattached_payment" | "inbox_file"
    | "due_soon" | "payout_expected";
  /** Nothing to do yet: the money is not due. */
  waiting: boolean;
  tenant_id: number;
  booking_id: number | null;
  label: string;
  text: string;
  amount: string | null;
  currency: string | null;
  on: string | null;
  /** check: the check-list item id; unreadable_mail: the mail-read id. */
  review_id: number | null;
  /** check: what it is about, e.g. value_differs or bank_in_unknown. */
  check_kind: string | null;
  /** check: what "apply" would write. */
  proposed_value: string | null;
  mail_id: number | null;
  /** unattached_payment: what to assign to a stay. */
  payment_id: number | null;
  /** A balance that may be what the banks kept of this transfer. */
  charges_payment_id: number | null;
  /** inbox_file: a file in the accounting folder's inbox. */
  inbox_file_id: number | null;
}

/** A booking an unmatched payment could belong to. */
export interface RentalStayChoice {
  booking_id: number;
  label: string;
  /** The payment mail names this guest. */
  suggested: boolean;
}

/** RENT-FIN-5: what became of one dropped document. */
export interface RentalDropResult {
  name: string;
  status: "filed" | "known" | "read" | "unreadable" | "unknown" | "refused";
  label: string | null;
  tenant_id: number | null;
  filed_as: string | null;
  done: string[];
  attention: string[];
}

/** RENT-FIN-2: one document the accountants need for the rentals' money. */
export interface RentalDocument {
  id: number;
  tenant_id: number;
  rule: string;
  label: string;
  title: string;
  doc_ref: string | null;
  /** open | filed | done */
  status: string;
  /** What a person sees. */
  state: "to_fetch" | "incomplete" | "filing" | "filed" | "failed" | "done";
  /** One line beside it: where to get it, what is missing, why it failed. */
  detail: string;
  /** What a filed document says, where the ERP has read it. */
  stays: number;
  amount: string | null;
  currency: string | null;
  month: string;
  file_day: string;
  available_from: string;
  due_on: string;
  overdue: boolean;
  where: string;
  hint: string;
  folder: string;
  bookings: { id: number; label: string }[];
  owner_name: string | null;
  filing_status: string | null;
  filing_target: string | null;
  filing_error: string | null;
  mail_id: number | null;
  note: string | null;
  checklist: string[];
  closed_at: string | null;
}

/** RENT-FIN-5: one month's documents, over all companies the user holds. */
export interface RentalDocumentMonth {
  month: string;
  previous: string | null;
  next: string | null;
  docs_done: number;
  docs_total: number;
  /** Payments that reach the bank account, and how many it has confirmed. */
  payments_in: number;
  payments_matched: number;
  documents: RentalDocument[];
}
