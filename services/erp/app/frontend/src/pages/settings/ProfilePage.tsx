import { useEffect, useRef, useState, FormEvent } from "react";
import Avatar from "@/components/Avatar";
import { Link } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@/contexts/AuthContext";
import { api } from "@/lib/api";
import type { Person } from "@/lib/types";
import { PASSWORD_RULES, passwordMeetsRules } from "@/lib/passwordRules";
import Icon from "@/components/Icon";
import { useTenants } from "@/components/TenantBadge";
import BlockedSendersCard from "@/components/settings/BlockedSendersCard";
import CalendarsSection from "@/components/settings/CalendarsSection";
import MailAccountsSection from "@/components/settings/MailAccountsSection";
import { Button, Card, Input, Segmented, Select, TOUCH_TARGET, cx } from "@/components/ui";
import NotificationSection from "@/components/settings/NotificationSection";
import TwoFactorSection from "@/components/settings/TwoFactorSection";
import MessengerSection from "@/components/settings/MessengerSection";
import {
  APPEARANCE_DEFAULTS,
  TEXT_SCALES,
  TEXT_SCALE_LABELS,
  applyAppearance,
} from "@/lib/useAppearance";
import type { TextScale, Theme } from "@/lib/useAppearance";

export default function ProfilePage() {
  const { user, logout, refreshUser, switchTenant, can } = useAuth();
  const qc = useQueryClient();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [avatarUploading, setAvatarUploading] = useState(false);
  const [avatarError, setAvatarError] = useState<string | null>(null);
  const [appearanceError, setAppearanceError] = useState<string | null>(null);

  // Default company: the sidebar tenant switcher moved here (decision 2026-07-13,
  // Optimierungsrunde Finance/Invoicing). It feeds tenant-scoped views that don't
  // have their own selector yet (Tasks, Cockpit) and the Finance defaults.
  // Session 12: only offer companies this user may actually work in. The
  // backend refuses the others with 403 anyway (the active company must always
  // be a permitted one), so showing them would only produce a dead option.
  const allTenants = useTenants();
  const tenants = allTenants.filter(
    (t) => user?.allowed_tenant_ids?.includes(t.id) ?? true
  );
  // Staged selection: the dropdown updates local state only, an explicit Save
  // button commits it (the operator’s protocol note — a bare auto-saving dropdown gave
  // no confirmation the change stuck).
  const [pendingTenantId, setPendingTenantId] = useState<number | null>(user?.default_tenant_id ?? null);
  const [tenantSwitching, setTenantSwitching] = useState(false);
  const [tenantSaved, setTenantSaved] = useState(false);

  useEffect(() => {
    if (user) setPendingTenantId(user.default_tenant_id);
  }, [user?.default_tenant_id]);

  // Idle logout (FB10 Teil 2b), staged for the same reason: 0 means off.
  const [pendingLogout, setPendingLogout] = useState(user?.auto_logout_minutes ?? 0);
  const [logoutSaving, setLogoutSaving] = useState(false);
  const [autoLogoutError, setAutoLogoutError] = useState<string | null>(null);

  useEffect(() => {
    if (user) setPendingLogout(user.auto_logout_minutes ?? 0);
  }, [user?.auto_logout_minutes]);

  // Contact details (D52, 2026-07-25). Job title and phone also feed the mail
  // signature (Session 8); the rest is written to the CRM person behind this
  // login, so the team can look each other up like any other contact.
  const [jobTitle, setJobTitle] = useState(user?.job_title ?? "");
  const [phone, setPhone] = useState(user?.phone ?? "");
  const [sigSaving, setSigSaving] = useState(false);
  const [sigSaved, setSigSaved] = useState(false);
  const [sigError, setSigError] = useState<string | null>(null);

  // The person row is the source of truth for everything below; it exists only
  // after the first save, hence the `enabled` guard.
  const { data: me } = useQuery<Person>({
    queryKey: ["person", String(user?.person_id)],
    queryFn: () => api.get(`/persons/${user!.person_id}`).then((r) => r.data),
    enabled: Boolean(user?.person_id),
  });

  const [contact, setContact] = useState({
    phone_secondary: "",
    secondary_email: "",
    birthday: "",
    address: "",
    show_birthday_in_calendar: false,
  });
  const [loadedPersonId, setLoadedPersonId] = useState<number | null>(null);
  useEffect(() => {
    // Seed once per person, never on every render: re-seeding would wipe what
    // the user is typing each time the query refetches in the background.
    if (!me || loadedPersonId === me.id) return;
    setContact({
      phone_secondary: me.phone_secondary ?? "",
      secondary_email: me.secondary_email ?? "",
      birthday: me.birthday ?? "",
      address: me.address ?? "",
      show_birthday_in_calendar: me.show_birthday_in_calendar,
    });
    setLoadedPersonId(me.id);
  }, [me, loadedPersonId]);

  const contactDirty =
    jobTitle !== (user?.job_title ?? "") ||
    phone !== (user?.phone ?? "") ||
    contact.phone_secondary !== (me?.phone_secondary ?? "") ||
    contact.secondary_email !== (me?.secondary_email ?? "") ||
    contact.birthday !== (me?.birthday ?? "") ||
    contact.address !== (me?.address ?? "") ||
    contact.show_birthday_in_calendar !== (me?.show_birthday_in_calendar ?? false);
  const sigDirty = contactDirty;

  const [showPasswordForm, setShowPasswordForm] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [pwSaving, setPwSaving] = useState(false);
  const [pwMessage, setPwMessage] = useState<{ type: "error" | "success"; text: string } | null>(null);

  if (!user) return null;

  async function handleAvatarChange(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setAvatarError(null);
    setAvatarUploading(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      await api.post("/users/me/avatar", formData);
      await refreshUser();
    } catch {
      setAvatarError("Could not upload that image. Use a JPEG, PNG or WebP under 3 MB.");
    } finally {
      setAvatarUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = "";
    }
  }

  async function handleSignatureSave() {
    setSigSaving(true);
    setSigError(null);
    setSigSaved(false);
    try {
      await api.patch("/users/me/profile", {
        job_title: jobTitle,
        phone,
        phone_secondary: contact.phone_secondary,
        secondary_email: contact.secondary_email,
        // An empty date input sends "", which the API would reject as a date —
        // null is how you clear it.
        birthday: contact.birthday || null,
        show_birthday_in_calendar: contact.show_birthday_in_calendar,
        address: contact.address,
      });
      await refreshUser();
      // The CRM card just changed, and the first save creates it.
      qc.invalidateQueries({ queryKey: ["person"] });
      qc.invalidateQueries({ queryKey: ["persons"] });
      qc.invalidateQueries({ queryKey: ["calendar"] });
      setSigSaved(true);
    } catch {
      setSigError("Could not save, try again.");
    } finally {
      setSigSaving(false);
    }
  }

  async function handlePasswordSubmit(e: FormEvent) {
    e.preventDefault();
    setPwMessage(null);

    if (!currentPassword) {
      setPwMessage({ type: "error", text: "Current password is required." });
      return;
    }
    if (!passwordMeetsRules(newPassword)) {
      setPwMessage({ type: "error", text: "New password doesn't meet the requirements below." });
      return;
    }
    if (newPassword !== confirmPassword) {
      setPwMessage({ type: "error", text: "Passwords do not match." });
      return;
    }

    setPwSaving(true);
    try {
      await api.put("/users/me/password", {
        current_password: currentPassword,
        new_password: newPassword,
      });
      setPwMessage({ type: "success", text: "Password changed successfully." });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setShowPasswordForm(false);
    } catch (err: any) {
      setPwMessage({
        type: "error",
        text: err?.response?.data?.detail ?? "Failed to change password.",
      });
    } finally {
      setPwSaving(false);
    }
  }

  /**
   * Appearance saves on click, with no Save button and no confirmation.
   *
   * The screen IS the confirmation — you press "Light" and the app is light.
   * That is the one difference from the company selector directly above, which
   * the operator asked to be staged behind a Save button precisely because switching
   * it showed you nothing. A theme shows you everything. `applyAppearance` first, so
   * the repaint is instant on a slow LAN; `refreshUser` then writes it to the
   * account, and a failure re-applies whatever the account still says rather
   * than leaving the screen and the database disagreeing.
   */
  /* The idle logout rides on the same endpoint as theme and text size — it is a
   * per-account preference, not a security policy somebody else sets. 0 on the
   * wire means "off"; the column stores NULL, because null already means "this
   * request does not touch the field" in that payload. */
  async function saveAutoLogout() {
    setLogoutSaving(true);
    setAutoLogoutError(null);
    try {
      await api.patch("/users/me/appearance", { auto_logout_minutes: pendingLogout });
      await refreshUser();
    } catch {
      setAutoLogoutError("Could not save that. Your last saved setting is still active.");
      setPendingLogout(user?.auto_logout_minutes ?? 0);
    } finally {
      setLogoutSaving(false);
    }
  }

  async function saveAppearance(patch: { theme?: Theme; text_scale?: TextScale }) {
    const next = {
      theme: patch.theme ?? user!.theme ?? APPEARANCE_DEFAULTS.theme,
      text_scale: patch.text_scale ?? user!.text_scale ?? APPEARANCE_DEFAULTS.text_scale,
    };
    applyAppearance(next.theme, next.text_scale);
    try {
      await api.patch("/users/me/appearance", patch);
      await refreshUser();
    } catch {
      applyAppearance(
        user!.theme ?? APPEARANCE_DEFAULTS.theme,
        user!.text_scale ?? APPEARANCE_DEFAULTS.text_scale,
      );
      setAppearanceError("Could not save that. Your last saved setting is back.");
    }
  }

  return (
    /* Two columns on a wide screen (D128). Who you are on the left, what you
       send from on the right — the grouping is what makes the split worth
       having; dealing the cards out alternately would just be a narrower single
       column. The breakpoint is a rem measure rather than a `2xl:` media query,
       because a media query cannot see the text scale and at 150% two columns
       would still apply at a width where neither fits its own form (14-D).
       24rem is measured, not guessed: at the default 125% scale 1rem is 20px,
       so a 28rem minimum would need more content width than a 1440px window
       has beside the sidebar, and the second column would never appear. */
    <div className="max-w-6xl space-y-4">
      {/* D128's two columns, made survivable on a phone (23-B). The bare
          `minmax(24rem,1fr)` sets a track floor of 384px at the 125% default,
          and a 375px screen has 335 available — so the track never shrank to
          fit and every settings page scrolled sideways. `min(24rem,100%)` says
          the same thing with the one exception that matters: the floor gives
          way when the container itself is smaller than it.
          The 24rem was measured in the first place (D128 chose it over 28rem so
          the second column would appear at all on the operator’s 1440 screen); this
          keeps that number and only stops it from lying below its own width. */}
      <div className="grid grid-cols-[repeat(auto-fit,minmax(min(24rem,100%),1fr))] gap-4 items-start">
        <div className="space-y-4 min-w-0">
          {/* Profile card */}
          <Card className="p-4 md:p-6">
            <div className="flex items-center gap-4">
              <div className="relative group">
                <Avatar name={user.name} url={user.avatar_url} className="h-16 w-16 text-xl" />
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={avatarUploading}
                  className="absolute inset-0 rounded-full bg-black/50 text-white text-xs font-medium opacity-0 group-hover:opacity-100 transition-opacity flex items-center justify-center"
                >
                  {avatarUploading ? "…" : "Change"}
                </button>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/jpeg,image/png,image/webp"
                  className="hidden"
                  onChange={handleAvatarChange}
                />
              </div>
              <div>
                <h2 className="text-xl font-semibold text-gray-900">{user.name}</h2>
                <p className="text-sm text-gray-500 capitalize">{user.role}</p>
                {/* The picture's own "Change" appears under the mouse. Without
                    one there was nothing to say it can be changed (MOB-MAIL). */}
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={avatarUploading}
                  className={cx("[@media(hover:hover)]:hidden text-sm text-accent-600", TOUCH_TARGET)}
                >
                  {avatarUploading ? "Uploading…" : "Change picture"}
                </button>
              </div>
            </div>
            {avatarError && (
              <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2 mt-3">{avatarError}</p>
            )}

            <dl className="mt-6 space-y-3">
              <div className="flex items-center justify-between gap-3 flex-wrap py-2 border-t border-border">
                <dt className="text-xs text-gray-500">Email</dt>
                <dd className="text-sm text-gray-900">{user.email}</dd>
              </div>
              <div className="flex items-center justify-between gap-3 flex-wrap py-2 border-t border-border">
                <dt className="text-xs text-gray-500">Role</dt>
                <dd className="text-sm text-gray-900 capitalize">{user.role}</dd>
              </div>
              <div className="flex items-center justify-between gap-3 flex-wrap py-2 border-t border-border">
                <dt className="text-xs text-gray-500">
                  Default company
                  <span className="block text-xs text-gray-400 mt-0.5">Used where a view has no company selector of its own</span>
                </dt>
                <dd className="flex items-center gap-2">
                  <Select
                    dense
                    value={pendingTenantId ?? ""}
                    disabled={tenantSwitching || tenants.length === 0}
                    onChange={(e) => {
                      setPendingTenantId(Number(e.target.value));
                      setTenantSaved(false);
                    }}
                  >
                    {tenants.map((t) => (
                      <option key={t.id} value={t.id}>{t.display_name}</option>
                    ))}
                  </Select>
                  {pendingTenantId !== null && pendingTenantId !== user.default_tenant_id ? (
                    <Button
                      variant="primary"
                      size="sm"
                      disabled={tenantSwitching}
                      onClick={async () => {
                        setTenantSwitching(true);
                        setTenantSaved(false);
                        try {
                          await switchTenant(pendingTenantId);
                          setTenantSaved(true);
                        } finally {
                          setTenantSwitching(false);
                        }
                      }}
                    >
                      {tenantSwitching ? "Saving…" : "Save"}
                    </Button>
                  ) : (
                    tenantSaved && <span className="text-xs text-emerald-600"><Icon name="check" inline /> Saved</span>
                  )}
                </dd>
              </div>
            </dl>
            <p className="text-xs text-gray-400 mt-3">
              To change your name, email, or role, contact an administrator.
            </p>
          </Card>

          {/* Appearance (14-D). Placed second, above the contact details: it is the
              setting a new user is most likely to be looking for, and the one a
              user who cannot read the screen needs FIRST. */}
          <Card className="p-4 md:p-6">
            <h3 className="text-base font-medium text-gray-900 mb-1">Appearance</h3>
            <p className="text-xs text-gray-400 mb-4">
              Saved to your account, so it follows you to any browser you sign in from. It changes
              nothing for anyone else on the team.
            </p>

            <dl className="space-y-3">
              <div className="flex items-center justify-between gap-4 flex-wrap py-2 border-t border-border">
                <dt className="text-xs text-gray-500">
                  Theme
                  <span className="block text-xs text-gray-400 mt-0.5">
                    Light is easier in a bright room, dark in a dim one
                  </span>
                </dt>
                <dd className="min-w-0">
                  <Segmented<Theme>
                    ariaLabel="Theme"
                    value={user.theme ?? APPEARANCE_DEFAULTS.theme}
                    onChange={(theme) => saveAppearance({ theme })}
                    options={[
                      { value: "dark", label: "Dark" },
                      { value: "light", label: "Light" },
                    ]}
                  />
                </dd>
              </div>

              <div className="flex items-center justify-between gap-4 flex-wrap py-2 border-t border-border">
                <dt className="text-xs text-gray-500">
                  Text size
                  <span className="block text-xs text-gray-400 mt-0.5">
                    Scales the whole interface, not just the letters
                  </span>
                  {/* D159. Without this sentence the control reads as broken on
                      a phone: you tap all four sizes and nothing moves. Said
                      here rather than by hiding the control, because the
                      setting is real — it is the DESKTOP it applies to, and
                      that is what somebody sitting on a phone needs told. */}
                  <span className="block text-xs text-gray-400 mt-0.5">
                    Applies on larger screens; on a phone the interface always uses the
                    optimised size.
                  </span>
                </dt>
                <dd className="min-w-0">
                  <Segmented<string>
                    ariaLabel="Text size"
                    value={String(user.text_scale ?? APPEARANCE_DEFAULTS.text_scale)}
                    onChange={(v) => saveAppearance({ text_scale: Number(v) as TextScale })}
                    options={TEXT_SCALES.map((s) => ({ value: String(s), label: TEXT_SCALE_LABELS[s] }))}
                  />
                </dd>
              </div>
            </dl>

            {appearanceError && (
              <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2 mt-3">{appearanceError}</p>
            )}
          </Card>

          {/* Notifications (23-A). Directly under Appearance: both answer "how
              does this app behave for ME", both are stored on the account
              rather than in a browser, and both are settings somebody looks for
              on their first day. */}
          <NotificationSection />
        </div>
        <div className="space-y-4 min-w-0">
          {/* Contact details (D52) + mail signature (Session 8).
              Moved to the right-hand column in the 23-A walkthrough round
              (the operator: "links muss ich weit scrollen, rechts hat es nur my
              mailbox und security"). It belongs here by D128's own grouping
              too — the job title and phone below are literally what goes out in
              the signature of every mail, which is what this column is for. */}
          <Card className="p-4 md:p-6">
            <h3 className="text-base font-medium text-gray-900 mb-1">Your details</h3>
            <p className="text-xs text-gray-400 mb-4">
              These go into the shared contact list, so the rest of the team can look you up the same way
              they look up anyone else. Job title and phone also appear in the signature of every mail you
              send. Nothing from your personnel file (salary, bank details, ID) is shown here or there.
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1">Job title</label>
                <Input
                  type="text"
                  value={jobTitle}
                  onChange={(e) => { setJobTitle(e.target.value); setSigSaved(false); }}
                  placeholder="e.g. Guest Relations"/>
              </div>
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1">Phone</label>
                <Input
                  type="text"
                  value={phone}
                  onChange={(e) => { setPhone(e.target.value); setSigSaved(false); }}
                  placeholder="e.g. +27 82 123 4567"/>
              </div>
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1">Second phone</label>
                <Input
                  type="text"
                  value={contact.phone_secondary}
                  onChange={(e) => { setContact((c) => ({ ...c, phone_secondary: e.target.value })); setSigSaved(false); }}/>
              </div>
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1">Second email</label>
                <Input
                  type="email"
                  value={contact.secondary_email}
                  onChange={(e) => { setContact((c) => ({ ...c, secondary_email: e.target.value })); setSigSaved(false); }}/>
              </div>
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1">Birthday</label>
                <Input
                  type="date"
                  value={contact.birthday}
                  onChange={(e) => { setContact((c) => ({ ...c, birthday: e.target.value })); setSigSaved(false); }}/>
                <label className={cx("flex items-center gap-1.5 text-xs text-gray-500 mt-1.5 cursor-pointer select-none", TOUCH_TARGET)}>
                  <input
                    type="checkbox"
                    checked={contact.show_birthday_in_calendar}
                    onChange={(e) => { setContact((c) => ({ ...c, show_birthday_in_calendar: e.target.checked })); setSigSaved(false); }}
                  />
                  Show in the shared calendar
                </label>
              </div>
              <div>
                <label className="block text-xs font-medium text-gray-500 mb-1">Address</label>
                <Input
                  type="text"
                  value={contact.address}
                  onChange={(e) => { setContact((c) => ({ ...c, address: e.target.value })); setSigSaved(false); }}/>
              </div>
            </div>
            {user.person_id && (
              <p className="text-xs text-gray-400 mt-3">
                <Link to={`/contacts/persons/${user.person_id}`} className="text-accent-500 hover:underline">
                  Open your contact card
                </Link>{" "}
                to add notes, tags or company affiliations.
              </p>
            )}
            {/* Live preview of what the server will append */}
            <div className="mt-3 border border-dashed border-border rounded-lg px-3 py-2 text-xs text-gray-500 leading-relaxed">
              <p className="text-xs font-medium uppercase tracking-wider text-gray-500 mb-0.5">Preview</p>
              <p className="font-medium text-gray-800">{user.name}</p>
              {jobTitle.trim() && <p>{jobTitle.trim()}</p>}
              <p>
                Company · mailbox address
                {phone.trim() && <> · {phone.trim()}</>}
              </p>
            </div>
            {sigError && <p className="text-xs text-red-600 bg-red-50 rounded px-3 py-2 mt-3">{sigError}</p>}
            <div className="flex items-center justify-end gap-2 mt-3">
              {sigSaved && !sigDirty && <span className="text-xs text-emerald-600"><Icon name="check" inline /> Saved</span>}
              {sigDirty && (
                <Button variant="primary" onClick={handleSignatureSave} disabled={sigSaving}>
                  {sigSaving ? "Saving…" : "Save details"}
                </Button>
              )}
            </div>
          </Card>

          {/* Personal mailbox (Session 18). This column is where the operator asked
              for anything mail-related. Only with write access to Mail: the
              server refuses the rest, so offering it would be a dead end. */}
          {can("mail", "manage") && (
            <Card className="p-4 md:p-6">
              <MailAccountsSection scope="personal" tenants={tenants} />
            </Card>
          )}

          <BlockedSendersCard />

          {can("dashboard") && (
            <Card className="p-4 md:p-6">
              <CalendarsSection scope="personal" />
            </Card>
          )}

          {/* Change password */}
          <Card className="p-4 md:p-6">
            <div className="flex items-center justify-between mb-2">
              <h3 className="text-base font-medium text-gray-900">Security</h3>
              {!showPasswordForm && (
                <button
                  onClick={() => setShowPasswordForm(true)}
                  /* 16px tall before SEC-2FA, i.e. under the 24px WCAG 2.5.8
                     floor as well as our own 44px one. It survived 23-B because
                     nothing sat next to it; the two-factor row below is the same
                     shape, and two adjacent links failing the same way is worth
                     one class each. `-my-3` keeps the header row its old height. */
                  className="inline-flex items-center min-h-[44px] -my-3 px-1 text-xs text-accent-500 hover:underline font-medium"
                >
                  Change password
                </button>
              )}
            </div>

            {showPasswordForm && (
              <form onSubmit={handlePasswordSubmit} className="space-y-3 pt-2">
                <div>
                  <label className="block text-xs font-medium text-gray-500 mb-1">Current password</label>
                  <Input
                    type="password"
                    autoComplete="current-password"
                    value={currentPassword}
                    onChange={(e) => setCurrentPassword(e.target.value)}/>
                </div>
                <div>
                  <label className="block text-xs font-medium text-gray-500 mb-1">New password</label>
                  <Input
                    type="password"
                    autoComplete="new-password"
                    value={newPassword}
                    onChange={(e) => setNewPassword(e.target.value)}/>
                  {newPassword && (
                    <div className="mt-1.5 space-y-0.5">
                      {PASSWORD_RULES.map((r) => (
                        <p key={r.label} className={`text-xs ${r.test(newPassword) ? "text-emerald-600" : "text-gray-400"}`}>
                          <Icon name="check" inline className={r.test(newPassword) ? "" : "opacity-25"} label={r.test(newPassword) ? "Met" : "Not met yet"} /> {r.label}
                        </p>
                      ))}
                    </div>
                  )}
                </div>
                <div>
                  <label className="block text-xs font-medium text-gray-500 mb-1">Confirm new password</label>
                  <Input
                    type="password"
                    autoComplete="new-password"
                    value={confirmPassword}
                    onChange={(e) => setConfirmPassword(e.target.value)}/>
                </div>

                {pwMessage && (
                  <p className={`text-xs rounded px-3 py-2 ${pwMessage.type === "success" ? "text-emerald-700 bg-emerald-50" : "text-red-600 bg-red-50"}`}>
                    {pwMessage.text}
                  </p>
                )}

                {/* Form footer: confirm on the right, like every other form. */}
                <div className="flex items-center justify-end gap-2 pt-1">
                  <Button
                    variant="ghost"
                    onClick={() => {
                      setShowPasswordForm(false);
                      setPwMessage(null);
                      setCurrentPassword("");
                      setNewPassword("");
                      setConfirmPassword("");
                    }}
                  >
                    Cancel
                  </Button>
                  <Button type="submit" variant="primary" disabled={pwSaving}>
                    {pwSaving ? "Saving…" : "Update password"}
                  </Button>
                </div>
              </form>
            )}

            {/* Second factor (SEC-2FA). Under the password rather than in a card
                of its own: both answer "how do I prove I am me", and the operator’s
                Security block is where he already looks for that. */}
            <TwoFactorSection />

            {/* Messenger pairing (BOT-1a): a credential of this person, so it
                sits with the password and the second factor. */}
            <MessengerSection />

            {/* Sign out when idle (FB10 Teil 2b). Staged behind a Save like the
                company selector above, not instant like the theme: its effect
                is invisible until it happens, so there is nothing for the
                screen to confirm. */}
            <div className="pt-4 border-t border-border space-y-2">
              <h4 className="text-sm font-medium text-gray-900">Sign out when idle</h4>
              <p className="text-sm text-gray-500">
                Ends this session on this device after a stretch of no typing,
                clicking or scrolling. Off by default. It signs you out the
                normal way, so anything you have typed and not saved is
                discarded, the same as pressing Log out.
              </p>
              <div className="flex items-center gap-2 flex-wrap">
                <Select
                  aria-label="Sign out after"
                  className="w-40"
                  value={String(pendingLogout)}
                  onChange={(e) => setPendingLogout(Number(e.target.value))}
                >
                  <option value="0">Never</option>
                  <option value="15">After 15 minutes</option>
                  <option value="30">After 30 minutes</option>
                  <option value="60">After 60 minutes</option>
                </Select>
                {pendingLogout !== (user.auto_logout_minutes ?? 0) && (
                  <Button size="sm" onClick={saveAutoLogout} disabled={logoutSaving}>
                    {logoutSaving ? "Saving…" : "Save"}
                  </Button>
                )}
              </div>
              {autoLogoutError && <p className="text-sm text-red-600">{autoLogoutError}</p>}
            </div>
          </Card>

        </div>
      </div>

      <div className="flex justify-end">
        <Button variant="danger-ghost" size="sm" onClick={logout}>
          Log out
        </Button>
      </div>
    </div>
  );
}
