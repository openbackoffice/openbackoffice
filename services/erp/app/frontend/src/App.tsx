import { Routes, Route, Navigate } from "react-router-dom";
import { AuthProvider, useAuth } from "@/contexts/AuthContext";
import { ToastProvider } from "@/components/Toast";
import Layout from "@/components/Layout";
import { MeetingRecorderProvider } from "@/components/meetings/MeetingRecorderProvider";
import LoginPage from "@/pages/LoginPage";
import SetupPage from "@/pages/SetupPage";
import ForgotPasswordPage from "@/pages/ForgotPasswordPage";
import ResetPasswordPage from "@/pages/ResetPasswordPage";
import CockpitPage from "@/pages/CockpitPage";
import NotFoundPage from "@/pages/NotFoundPage";
import ContactsPage from "@/pages/contacts/ContactsPage";
import MeetingProbePage from "@/pages/MeetingProbePage";
import PersonDetailPage from "@/pages/contacts/PersonDetailPage";
import CompanyDetailPage from "@/pages/contacts/CompanyDetailPage";
import FinancePage from "@/pages/finance/FinancePage";
import MailPage from "@/pages/mail/MailPage";
import KnowledgePage from "@/pages/knowledge/KnowledgePage";
import CollaborationPage from "@/pages/collaboration/CollaborationPage";
import BoardPage from "@/pages/board/BoardPage";
import InvoiceDetailPage from "@/pages/finance/InvoiceDetailPage";
import IncomingInvoiceDetailPage from "@/pages/finance/IncomingInvoiceDetailPage";
import RentalsPage from "@/pages/rentals/RentalsPage";
import RentalDetailPage from "@/pages/rentals/RentalDetailPage";
import BookingFormPage from "@/pages/rentals/BookingFormPage";
import BookingDetailPage from "@/pages/rentals/BookingDetailPage";
import BookingCalendarPage from "@/pages/rentals/BookingCalendarPage";
import TemplatesPage from "@/pages/rentals/TemplatesPage";
import GuestTemplatesPage from "@/pages/rentals/GuestTemplatesPage";
import IndemnityReviewPage from "@/pages/rentals/IndemnityReviewPage";
import BookingMailsPage from "@/pages/rentals/BookingMailsPage";
import PaymentReviewPage from "@/pages/rentals/PaymentReviewPage";
import InventoryPrintPage from "@/pages/rentals/InventoryPrintPage";
import SellPage from "@/pages/pos/SellPage";
import PosProductsPage from "@/pages/pos/ProductsPage";
import PosJournalPage from "@/pages/pos/JournalPage";
import MarketingPage from "@/pages/marketing/MarketingPage";
import ContentPage from "@/pages/marketing/ContentPage";
import ComposePage from "@/pages/marketing/ComposePage";
import StaffPage from "@/pages/staff/StaffPage";
import EmployeeDetailPage from "@/pages/staff/EmployeeDetailPage";
import LeaveRequestFormPage from "@/pages/staff/LeaveRequestFormPage";
import AbsencesPage from "@/pages/staff/AbsencesPage";
import InboxPage from "@/pages/staff/InboxPage";
import RemindersPage from "@/pages/staff/RemindersPage";
import ThirteenthChequePage from "@/pages/staff/ThirteenthChequePage";
import KioskPage from "@/pages/staff/KioskPage";
import SelfServicePage from "@/pages/SelfServicePage";
import PublicReceiptPage from "@/pages/PublicReceiptPage";
import PublicPayPage from "@/pages/PublicPayPage";
import PublicInvoicePayPage from "@/pages/PublicInvoicePayPage";
import PublicHousekeepingPage from "@/pages/PublicHousekeepingPage";
import HousekeepingPage from "@/pages/housekeeping/HousekeepingPage";
import HousekeepingWeekPage from "@/pages/housekeeping/HousekeepingWeekPage";
import WeekSheetPage from "@/pages/rentals/WeekSheetPage";
import MonthSheetPage from "@/pages/rentals/MonthSheetPage";
import PublicUnsubscribePage from "@/pages/PublicUnsubscribePage";
import PublicPreferencesPage from "@/pages/PublicPreferencesPage";
import MyPage from "@/pages/MyPage";
import HelpPage from "@/pages/HelpPage";
import RequireModule from "@/components/RequireModule";
import SettingsPage from "@/pages/settings/SettingsPage";
import ProfilePage from "@/pages/settings/ProfilePage";
import TrashPage from "@/pages/settings/TrashPage";
import UsersSettingsPage from "@/pages/settings/UsersSettingsPage";
import CompanySettingsPage from "@/pages/settings/CompanySettingsPage";
import IntegrationsSettingsPage from "@/pages/settings/IntegrationsSettingsPage";
import AiSettingsPage from "@/pages/settings/AiSettingsPage";
import InstanceSettingsPage from "@/pages/settings/InstanceSettingsPage";

function RequireAuth({ children }: { children: JSX.Element }) {
  const { user, loading } = useAuth();
  if (loading) return <div className="min-h-screen flex items-center justify-center text-gray-400 text-sm">Loading…</div>;
  if (!user) return <Navigate to="/login" replace />;
  return children;
}

/**
 * The landing route (Session 12). The dashboard is a module like any other, so
 * a user who does not hold it must not be dropped on a permission card as their
 * first impression: send them to the first place they can actually use.
 */
function Home() {
  const { can, user } = useAuth();
  if (can("dashboard")) return <CockpitPage />;
  if ((user?.employee_ids?.length ?? 0) > 0) return <Navigate to="/me" replace />;
  for (const [module, path] of [
    // `board` has been a key of its own since D137 and was missing here, so a
    // board-only account fell through to the permission card — the same class
    // of gap as the route gate this session corrected (FB6).
    ["board", "/board"],
    ["mail", "/mail"],
    ["contacts", "/contacts"],
    ["knowledge", "/knowledge"],
    ["finance", "/finance"],
    ["rentals", "/rentals"],
    // HK-2: the housekeeping preset holds this and nothing else.
    ["housekeeping", "/housekeeping"],
    ["staff", "/staff"],
    // The pos_operator preset holds this and nothing else — it is the account
    // the whole rights model was triggered by, and until Session 16 it landed
    // on a permission card because there was no POS route to send it to.
    ["pos", "/pos"],
    // MK-1. Listed here for the same reason `board` had to be added after the
    // fact: an account holding ONLY this key would otherwise land on the
    // permission card, which is the exact gap the comment above records.
    ["marketing", "/marketing"],
  ] as const) {
    if (can(module)) return <Navigate to={path} replace />;
  }
  // Nothing assigned at all — the card explains it and points at the profile.
  return <RequireModule module="dashboard" label="Dashboard"><CockpitPage /></RequireModule>;
}

// Short aliases so the route table below stays readable at a glance — the
// alternative is a <RequireModule module="..." label="..."> wrapper on every
// line, which buries the paths.
const C = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="contacts" label="Contacts">{children}</RequireModule>
);
const M = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="mail" label="Mail">{children}</RequireModule>
);
const K = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="knowledge" label="Knowledge">{children}</RequireModule>
);
const F = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="finance" label="Finance">{children}</RequireModule>
);
const R = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="rentals" label="Rentals">{children}</RequireModule>
);
const H = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="housekeeping" label="Housekeeping">{children}</RequireModule>
);
const S = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="staff" label="Staff">{children}</RequireModule>
);
const P = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="pos" label="POS">{children}</RequireModule>
);
const CO = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="collaboration" label="Collaboration">{children}</RequireModule>
);
// The board has its OWN key since D137 (22-B feedback round) — the comment here
// still quoted D135's reasoning, from before the split, and the route still
// demanded `dashboard`. That combination is what the FB6 visibility work
// surfaced: `nav.ts` hangs the Board entry on `board`, so an account holding
// `board` without `dashboard` saw the menu item and landed on the rights card.
//
// What made the separate key honest was the narrow write path that came with it
// (`PUT /tasks/{id}/board`, exactly `stage` and `project_id`); authoring tasks
// stays on `dashboard`, which is why a board-only account moves cards and does
// not get the second door onto everyone's task list that D135 warned about.
const B = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="board" label="Board">{children}</RequireModule>
);
const MK = ({ children }: { children: JSX.Element }) => (
  <RequireModule module="marketing" label="Marketing">{children}</RequireModule>
);

function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      {/* First run (NI-2 b): only while the installation has no account; the
          server enforces that, the page just asks. */}
      <Route path="/setup" element={<SetupPage />} />
      <Route path="/forgot-password" element={<ForgotPasswordPage />} />
      <Route path="/reset-password" element={<ResetPasswordPage />} />
      {/* Public kiosk (QR code in each coffee room) — outside the auth layout */}
      <Route path="/kiosk/:tenantName" element={<KioskPage />} />
      {/* Public self-service magic link (Session 4f) — also outside the auth layout */}
      <Route path="/self/:token" element={<SelfServicePage />} />
      {/* The guest's copy of a till receipt (Session 16-B). Short path on
          purpose: it is what a QR code has to encode, and every character costs
          density — a longer URL means a denser code, which is harder to scan in
          bar light. */}
      <Route path="/r/:token" element={<PublicReceiptPage />} />
      {/* GS-BTC: the guest's Bitcoin pay page for a stay, from the booking
          confirmation. Outside the auth layout and listed in publicRoutes.ts. */}
      <Route path="/pay/:token" element={<PublicPayPage />} />
      {/* INV-BTC-1: the QR under the bank details on an invoice PDF. */}
      <Route path="/pay/invoice/:token" element={<PublicInvoicePayPage />} />
      {/* HK-1: the housekeeping list of one stay, ticked without a login
          from the QR on the week sheet. Listed in publicRoutes.ts too. */}
      <Route path="/hk/:token" element={<PublicHousekeepingPage />} />
      {/* The newsletter unsubscribe link (MK-2 Teil B). Also outside the auth
          layout, and also listed in publicRoutes.ts — without that entry a
          browser with a dead ERP session gets bounced to /login on the way
          here, which is exactly the browser doing the visual check. */}
      <Route path="/unsubscribe/:token" element={<PublicUnsubscribePage />} />
      {/* The newsletter preference page (MK-4). Same token as the line above,
          same reasons for both the auth layout and publicRoutes.ts. */}
      <Route path="/preferences/:token" element={<PublicPreferencesPage />} />
      {/* GS-1: the A4 inventory sheet. Signed in and behind rentals like the
          rest of the module, but outside the app shell: paper has no sidebar. */}
      <Route
        path="/print/inventory/:id"
        element={<RequireAuth><R><InventoryPrintPage /></R></RequireAuth>}
      />
      {/* HK-1: the Monday sheet, same reasons as the inventory sheet. */}
      <Route
        path="/print/rentals-week"
        element={<RequireAuth><R><WeekSheetPage /></R></RequireAuth>}
      />
      {/* HK-2: the same week without contacts and amounts, on its own key. */}
      <Route
        path="/print/housekeeping-week"
        element={<RequireAuth><H><HousekeepingWeekPage /></H></RequireAuth>}
      />
      {/* CAL-DENSE-1: the month plan, one row per unit, for the wall. */}
      <Route
        path="/print/rentals-month"
        element={<RequireAuth><R><MonthSheetPage /></R></RequireAuth>}
      />
      <Route
        path="/"
        element={
          <RequireAuth>
            <Layout />
          </RequireAuth>
        }
      >
        <Route index element={<Home />} />
        {/* Session 12: every module route is wrapped. This is UI courtesy —
            the backend refuses the same requests independently, so a gap here
            costs a confusing screen, never data. */}
        <Route path="me" element={<MyPage />} />
        {/* Help is deliberately ungated (Session 23-A): it describes the system
            rather than showing any of its data, and the page itself already
            leaves out the topics whose module the reader does not hold. */}
        <Route path="help" element={<HelpPage />} />
        <Route path="contacts" element={<C><ContactsPage /></C>} />
        <Route path="contacts/persons/:id" element={<C><PersonDetailPage /></C>} />
        <Route path="contacts/companies/:id" element={<C><CompanyDetailPage /></C>} />
        {/* MEET-1: the phone test for the recorder. Behind Contacts like the
            recorder itself; it records locally and uploads nothing. */}
        <Route path="contacts/recorder-probe" element={<C><MeetingProbePage /></C>} />
        <Route path="mail" element={<M><MailPage /></M>} />
        <Route path="knowledge" element={<K><KnowledgePage /></K>} />
        <Route path="collaboration" element={<CO><CollaborationPage /></CO>} />
        <Route path="board" element={<B><BoardPage /></B>} />
        <Route path="finance" element={<F><FinancePage /></F>} />
        <Route path="finance/invoices/:id" element={<F><InvoiceDetailPage /></F>} />
        <Route path="finance/incoming/:id" element={<F><IncomingInvoiceDetailPage /></F>} />
        {/* Literal rentals routes before rentals/:id — otherwise the id route
            swallows them (same rule as staff/thirteenth-cheque below). */}
        <Route path="rentals" element={<R><RentalsPage /></R>} />
        <Route path="rentals/calendar" element={<R><BookingCalendarPage /></R>} />
        <Route path="rentals/templates" element={<R><TemplatesPage /></R>} />
        <Route path="rentals/guest-templates" element={<R><GuestTemplatesPage /></R>} />
        <Route path="rentals/indemnities" element={<R><IndemnityReviewPage /></R>} />
        <Route path="rentals/booking-mails" element={<R><BookingMailsPage /></R>} />
        <Route path="rentals/payments" element={<R><PaymentReviewPage /></R>} />
        <Route path="rentals/bookings/:id" element={<R><BookingDetailPage /></R>} />
        <Route path="rentals/:id" element={<R><RentalDetailPage /></R>} />
        <Route path="rentals/:id/bookings/new" element={<R><BookingFormPage /></R>} />
        <Route path="housekeeping" element={<H><HousekeepingPage /></H>} />
        {/* Literal POS routes before none — /pos has no :id route, so order is
            free here, but the list stays grouped like the others. */}
        <Route path="pos" element={<P><SellPage /></P>} />
        <Route path="pos/products" element={<P><PosProductsPage /></P>} />
        <Route path="pos/journal" element={<P><PosJournalPage /></P>} />
        <Route path="marketing" element={<MK><MarketingPage /></MK>} />
        {/* SO-1, and a SECTION of Marketing rather than a module of its own
            (the operator’s feedback round: "Content soll ein Punkt innerhalb von
            marketing werden"). Same gate, because it is the same permission —
            the catalogue hangs on the `marketing` key and the rights model has
            no way to grant the two apart. Reached through `MarketingNav`. */}
        <Route path="marketing/content" element={<MK><ContentPage /></MK>} />
        {/* SO-2 Teil A. A route of its own rather than a third tab on the page
            above, and the deciding reason is the back button: a `Segmented` tab
            is component state, so "open a draft, press back" would leave the
            module entirely instead of returning to the filtered draft list.
            Same gate again — it is the same permission. */}
        <Route path="marketing/content/compose" element={<MK><ComposePage /></MK>} />
        {/* XE-1/XE-2: X search — settings, topics and the tweets it found. */}
        <Route path="staff" element={<S><StaffPage /></S>} />
        <Route path="staff/absences" element={<S><AbsencesPage /></S>} />
        {/* Approvals were merged into the inbox (feedback 2026-07-19) — old
            links/bookmarks (and the 4f notification mails) redirect. */}
        <Route path="staff/approvals" element={<Navigate to="/staff/inbox" replace />} />
        <Route path="staff/inbox" element={<S><InboxPage /></S>} />
        {/* Before staff/:id — otherwise the id route swallows it. */}
        <Route path="staff/reminders" element={<S><RemindersPage /></S>} />
        <Route path="staff/thirteenth-cheque" element={<S><ThirteenthChequePage /></S>} />
        <Route path="staff/:id" element={<S><EmployeeDetailPage /></S>} />
        <Route path="staff/:id/leave-request" element={<S><LeaveRequestFormPage /></S>} />
        <Route path="settings" element={<SettingsPage />}>
          <Route index element={<Navigate to="profile" replace />} />
          <Route path="profile" element={<ProfilePage />} />
          <Route path="trash" element={<TrashPage />} />
          <Route path="users" element={<UsersSettingsPage />} />
          <Route path="company" element={<CompanySettingsPage />} />
          <Route path="integrations" element={<IntegrationsSettingsPage />} />
          <Route path="ai" element={<AiSettingsPage />} />
          <Route path="instance" element={<InstanceSettingsPage />} />
          {/* An unknown settings tab lands on the first one rather than on the
              not-found page: the reader is demonstrably in Settings, and the
              tabs are right there. */}
          <Route path="*" element={<Navigate to="/settings/profile" replace />} />
        </Route>
        {/* Anything else, still inside the layout so the sidebar, the bell and
            the `?` survive being lost (23-D). Before this an unknown address
            rendered nothing at all. */}
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}

export default function App() {
  return (
    <AuthProvider>
      <ToastProvider>
        {/* MEET-1: above the routes, so a recording survives every navigation. */}
        <MeetingRecorderProvider>
          <AppRoutes />
        </MeetingRecorderProvider>
      </ToastProvider>
    </AuthProvider>
  );
}
