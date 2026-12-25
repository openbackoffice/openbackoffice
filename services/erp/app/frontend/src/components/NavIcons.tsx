/**
 * Sidebar icons (the operator 2026-07-25: "dashboard ein Whiteboard/Dashboard Icon,
 * Mail eine Mail-Envelope-Icon, Contacts: Eine Contact-card Icon, Finance ein
 * Geld-Icon, Rentals ein Haus-Icon, Staff eine Arbeiter/Mensch-Icon, Settings
 * ein Zahnrad-Icon").
 *
 * Hand-drawn rather than pulled from an icon package: seven glyphs do not
 * justify a dependency, and Session 14 (design refresh) will want to restyle
 * them as a set anyway. One shared stroke weight and a 24-unit box keep them
 * looking like siblings.
 *
 * All of them inherit `currentColor`, so the active/hover colours of the nav
 * item carry through without a second rule.
 */
import type { ModuleKey } from "@/lib/types";

/** Size is the caller's choice (default 16px): the collapsed sidebar renders
 *  the same glyphs ~30% larger because they are the only label left there
 *  (the operator 2026-07-27). Stroke width stays fixed so the weight reads the same
 *  at both sizes. */
export interface IconProps {
  className?: string;
}

function Svg({ children, className = "w-4 h-4" }: { children: React.ReactNode } & IconProps) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`${className} flex-shrink-0`}
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

const DashboardIcon = (p: IconProps) => (
  // A board split into panels — the widget grid this app actually shows.
  <Svg {...p}>
    <rect x="3" y="3" width="18" height="18" rx="2" />
    <path d="M3 9h18M9 9v12" />
  </Svg>
);

const MailIcon = (p: IconProps) => (
  <Svg {...p}>
    <rect x="2.5" y="5" width="19" height="14" rx="2" />
    <path d="m3 7 9 6 9-6" />
  </Svg>
);

const ContactsIcon = (p: IconProps) => (
  // A contact card: portrait on the left, detail lines on the right.
  <Svg {...p}>
    <rect x="2.5" y="4.5" width="19" height="15" rx="2" />
    <circle cx="8.5" cy="10.5" r="2" />
    <path d="M5.5 16c.6-1.5 1.7-2.2 3-2.2s2.4.7 3 2.2M14.5 9.5h4M14.5 13h4" />
  </Svg>
);

const FinanceIcon = (p: IconProps) => (
  // A banknote with a coin in the middle.
  <Svg {...p}>
    <rect x="2.5" y="6" width="19" height="12" rx="2" />
    <circle cx="12" cy="12" r="2.5" />
    <path d="M6 10v4M18 10v4" />
  </Svg>
);

const RentalsIcon = (p: IconProps) => (
  <Svg {...p}>
    <path d="M3.5 10.5 12 4l8.5 6.5" />
    <path d="M5.5 9.8V19a1 1 0 0 0 1 1h11a1 1 0 0 0 1-1V9.8" />
    <path d="M10 20v-5h4v5" />
  </Svg>
);

const HousekeepingIcon = (p: IconProps) => (
  // A broom: handle, binding, bristles.
  <Svg {...p}>
    <path d="M12 3v8" />
    <path d="M8.5 14a3.5 3 0 0 1 7 0" />
    <path d="M8.5 14 7 21h10l-1.5-7z" />
    <path d="M12 17v4" />
  </Svg>
);

const StaffIcon = (p: IconProps) => (
  // A person in a hard hat — the one glyph where "worker" beats "user".
  <Svg {...p}>
    <path d="M7 8a5 5 0 0 1 10 0" />
    <path d="M5.5 8h13M12 3v1.2" />
    <circle cx="12" cy="12.5" r="2.5" />
    <path d="M6.5 21c.8-2.6 2.9-4 5.5-4s4.7 1.4 5.5 4" />
  </Svg>
);

const SettingsIcon = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="3" />
    <path d="M12 2.5v2.2M12 19.3v2.2M21.5 12h-2.2M4.7 12H2.5M18.7 5.3l-1.6 1.6M6.9 17.1l-1.6 1.6M18.7 18.7l-1.6-1.6M6.9 6.9 5.3 5.3" />
  </Svg>
);

// Knowledge base. An open book. It was a permission key without a screen (D63)
// until Session 19 gave it one, so this glyph now leads a sidebar entry as well
// as its row in the module matrix in Settings → Users.
const KnowledgeIcon = (p: IconProps) => (
  <Svg {...p}>
    <path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H10a2 2 0 0 1 2 2v13a2 2 0 0 0-2-2H5.5A1.5 1.5 0 0 1 4 15.5z" />
    <path d="M20 5.5A1.5 1.5 0 0 0 18.5 4H14a2 2 0 0 0-2 2v13a2 2 0 0 1 2-2h4.5a1.5 1.5 0 0 0 1.5-1.5z" />
  </Svg>
);

// POS. A till slip curling out of a printer — the thing the seller actually
// hands over, and distinct from the banknote that stands for Finance (the two
// sat on the same glyph until Session 16 gave POS its own routes).
const PosIcon = (p: IconProps) => (
  <Svg {...p}>
    <rect x="4" y="3" width="16" height="10" rx="2" />
    <path d="M7.5 6.5h9M7.5 9.5h5" />
    <path d="M4 13v6.5l2.7-1.4 2.7 1.4 2.6-1.4 2.7 1.4 2.6-1.4L20 19.5V13" />
  </Svg>
);

const MyPageIcon = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="8" r="3.5" />
    <path d="M5 20c.9-3.4 3.6-5.2 7-5.2s6.1 1.8 7 5.2" />
  </Svg>
);

// Collaboration. Two overlapping speech bubbles: a conversation, not a single
// message — the envelope already stands for Mail, and the two must not read as
// the same thing in a nine-entry sidebar.
const CollaborationIcon = (p: IconProps) => (
  <Svg {...p}>
    <path d="M8.5 15.5H6l-2.5 2.5V7a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v6.5a2 2 0 0 1-2 2z" />
    <path d="M17.5 9.5h1a2 2 0 0 1 2 2V21l-2.5-2.5h-6a2 2 0 0 1-1.7-1" />
  </Svg>
);

// Board. Three columns with cards standing at different heights — the kanban
// shape itself, and deliberately unlike the Dashboard glyph, which is a panel
// grid. They sit next to each other in the sidebar and share a permission key,
// so the glyphs have to carry the difference.
const BoardIcon = (p: IconProps) => (
  <Svg {...p}>
    <rect x="3" y="4" width="18" height="16" rx="2" />
    <path d="M7.5 8v8M12 8v4.5M16.5 8v6" />
  </Svg>
);

// Marketing. A megaphone: the one glyph in this set that says "goes OUT to many
// people" rather than "a place where things are kept". Deliberately not an
// envelope — Mail already owns that shape, and the two modules would be
// indistinguishable at 20px, which is the size that matters.
const MarketingIcon = (p: IconProps) => (
  <Svg {...p}>
    <path d="M3 11v2a1 1 0 0 0 1 1h2l5 4V6L6 10H4a1 1 0 0 0-1 1z" />
    <path d="M15.5 8.5a5 5 0 0 1 0 7" />
    <path d="M18.5 5.5a9 9 0 0 1 0 13" />
  </Svg>
);

export const MODULE_ICONS: Record<
  ModuleKey | "settings" | "me" | "board",
  (props: IconProps) => JSX.Element
> = {
  dashboard: DashboardIcon,
  mail: MailIcon,
  contacts: ContactsIcon,
  knowledge: KnowledgeIcon,
  finance: FinanceIcon,
  rentals: RentalsIcon,
  housekeeping: HousekeepingIcon,
  staff: StaffIcon,
  pos: PosIcon,
  collaboration: CollaborationIcon,
  marketing: MarketingIcon,
  // Not a module key: the board is a second entry on the DASHBOARD key
  // (scope-sync 22-B). See Layout.tsx for why that is the one place this app
  // has two nav entries behind one permission.
  board: BoardIcon,
  settings: SettingsIcon,
  me: MyPageIcon,
};
