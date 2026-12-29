import React, { useEffect, useState } from "react";
import { useAuth } from "../context/AuthContext";
import DelegationCard from "../components/DelegationCard";
import BarnGrantsCard from "../components/BarnGrantsCard";
import ReviewDelegatesCard from "../components/ReviewDelegatesCard";
import TrainingProgramRunnersCard from "../components/TrainingProgramRunnersCard";
import HorseSharingCard from "../components/HorseSharingCard";
import BarnJoinRequestsCard from "../components/BarnJoinRequestsCard";
import GuardianAuthorityPanel from "../components/GuardianAuthorityPanel";
import QuietHoursCard from "../components/QuietHoursCard";
import NotificationDeliveriesCard from "../components/NotificationDeliveriesCard";
import PaperworkRenewalCard from "../components/PaperworkRenewalCard";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { activeBarn, api } from "../lib/api";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";
import { Eye, EyeOff, RotateCcw, Upload } from "lucide-react";
import NotificationPrefsCard from "../components/NotificationPrefsCard";
import MyQuietHoursCard from "../components/MyQuietHoursCard";
import PhoneNotificationsCard from "../components/PhoneNotificationsCard";
import BlockedPeopleCard from "../components/BlockedPeopleCard";
import OwnerUpdateEmailCard from "../components/OwnerUpdateEmailCard";
import LookCard from "../components/LookCard";
import SmsProofCard from "../components/SmsProofCard";
import PushProofCard from "../components/PushProofCard";
import RiderHealthCard from "../components/RiderHealthCard";
import TestimonialConsentsCard from "../components/TestimonialConsentsCard";
import { SETUP_ROUTE } from "../lib/roleLanding";
import { SETUP_READINESS_ROLES, platformDashboardFirst } from "../lib/roleLanding";  // apart from the line above, which a backend test reads
import { canSetBarnClock } from "../lib/barnZones";

const VISIBILITY_POLICY_ROLES = new Set(["admin", "barn_admin", "barn_owner", "barn_manager"]);

export default function Settings() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [resetting, setResetting] = useState(false);
  const [visibilityPolicy, setVisibilityPolicy] = useState(null);
  const [accountContext, setAccountContext] = useState(null);
  const [visibilityLoading, setVisibilityLoading] = useState(false);
  const [visibilitySaving, setVisibilitySaving] = useState(false);
  const activeContext = accountContext?.active_context;
  const activeFacilityRole = activeContext?.account_type === "facility" ? activeContext?.role : null;
  const canBulkImport = ["admin", "barn_owner", "barn_manager"].includes(user?.role);
  // FF-01-R008: the setup card shows where the menu shows Setup (lib/roleNavigation.js): a setup role in this barn, the
  // roles GET /onboarding/readiness and POST /onboarding/reset admit, and not a platform account with no barn chosen,
  // whose menu is the platform one. Settings.test.jsx checks the card and the menu agree for every role.
  const showsSetupCard = SETUP_READINESS_ROLES.includes(String(user?.role || "").toLowerCase()) && !platformDashboardFirst(user);
  const canManageVisibility =
    activeContext?.account_type === "facility" &&
    activeContext?.membership_status === "active" &&
    VISIBILITY_POLICY_ROLES.has(activeFacilityRole);

  useEffect(() => {
    let alive = true;
    api.get("/account/context")
      .then((r) => {
        if (alive) setAccountContext(r.data);
      })
      .catch(() => {
        if (alive) setAccountContext(null);
      });
    return () => { alive = false; };
  }, [user?.id]);

  useEffect(() => {
    if (!canManageVisibility) return;
    let alive = true;
    setVisibilityLoading(true);
    api.get("/pulse/visibility-policy")
      .then((r) => {
        if (alive) setVisibilityPolicy(r.data);
      })
      .catch(() => {
        if (alive) toast.error("Could not load visibility settings");
      })
      .finally(() => {
        if (alive) setVisibilityLoading(false);
      });
    return () => { alive = false; };
  }, [canManageVisibility]);

  const reopenSetup = async () => {
    setResetting(true);
    try {
      await api.post("/onboarding/reset");
      toast.success("Setup re-opened");
      navigate(SETUP_ROUTE);
    } catch { toast.error("Could not reset"); }
    finally { setResetting(false); }
  };

  const saveVisibilityPolicy = async (mode) => {
    setVisibilitySaving(true);
    const body = {
      mode,
      owner_safe_summary_counts: { total_horses: mode === "community" },
    };
    try {
      const r = await api.put("/pulse/visibility-policy", body);
      setVisibilityPolicy(r.data);
      toast.success(mode === "community" ? "Community horse count is visible" : "Horse count is siloed");
    } catch (e) {
      toast.error(e?.response?.data?.detail || "Could not save visibility setting");
    } finally {
      setVisibilitySaving(false);
    }
  };

  const visibilityMode = visibilityPolicy?.mode || "siloed";

  return (
    <div data-testid="settings-page">
      <PageHeader eyebrow="Your Workspace" title="Settings" subtitle="Preferences and authorized facility and team settings." />
      <Card>
        <p className="text-sm text-equine-inkMuted">Looking for your personal details or sign-in security?</p>
        <div className="flex gap-4 flex-wrap mt-3">
          <Link to="/profile" className="underline">My Profile</Link>
          <Link to="/account" className="underline">Account and Security</Link>
        </div>
      </Card>

      <LookCard className="mt-6" />

      <Card className="mt-6" data-testid="settings-your-data">
        <h3 className="font-display text-2xl text-equine-ink">Your Data</h3>
        <div className="flex gap-4 flex-wrap mt-3">
          <Link to="/settings/your-data" className="underline" data-testid="settings-download-data">Download Your Data</Link>
          <Link to="/settings/your-data" className="underline" data-testid="settings-delete-account">Delete Account</Link>
        </div>
      </Card>
      {/* FF-45-R005: the reader's own testimonial consents (and a guardian's for a minor); shows nothing while the switch is off */}
      <TestimonialConsentsCard className="mt-6" />

      {showsSetupCard && (
        <Card className="mt-6">
          <div className="flex items-start justify-between gap-4 flex-wrap">
            <div className="flex-1 min-w-[260px]">
              <div className="label-eyebrow">Guided Setup</div>
              <h3 className="font-display text-2xl text-equine-ink mt-1">Re-Open Barn Setup Wizard</h3>
              <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">
                Restart the 10-step guided onboarding to add another barn, refresh templates, or correct configuration. Existing data (horses, owners, etc.) is preserved.
              </p>
            </div>
            <button onClick={reopenSetup} disabled={resetting} data-testid="reopen-setup" className="btn-secondary inline-flex items-center gap-2 whitespace-nowrap">
              <RotateCcw className="w-4 h-4" /> {resetting ? "Opening…" : "Re-Open Setup"}
            </button>
          </div>
        </Card>
      )}

      {/* G1 WS-E identity: scoped delegation remains with workspace settings. */}
      {["admin", "barn_manager", "trainer", "groom", "working_student"].includes(user?.role) ? <DelegationCard className="mt-6" />
        : <DelegationCard offersOnly className="mt-6" />  /* FF-04-R004 PR 2: anyone else may be offered one (a barn owner is in its "To" list); it reads the list, and shows nothing with the switch off */}
      {["admin", "barn_owner", "barn_manager", "trainer"].includes(user?.role) && <BarnGrantsCard user={user} className="mt-6" />}
      {["admin", "barn_owner"].includes(user?.role) && <ReviewDelegatesCard className="mt-6" />}
      {["admin", "barn_owner", "barn_manager"].includes(user?.role) && <TrainingProgramRunnersCard className="mt-6" />}
      {["admin", "barn_owner", "barn_manager"].includes(user?.role) && user?.workspace !== "private" && <BarnJoinRequestsCard className="mt-6" />}
      {user?.workspace === "private" && (
        <Card className="mt-6" data-testid="barn-access-link-card">
          <div className="label-eyebrow">Your Barn</div>
          <h3 className="font-display text-2xl text-equine-ink mt-1">Create a Barn or Join One</h3>
          <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">Your account is on its own until you create a barn or join one.</p>
          <button type="button" onClick={() => navigate("/barn-access")} className="btn-primary mt-3" data-testid="barn-access-link">Open</button>
        </Card>
      )}
      <HorseSharingCard className="mt-6" />
      {/* G1 WS-E (HLF-114): restricted or disputed guardian authority */}
      {["admin", "barn_manager", "trainer"].includes(user?.role) && <GuardianAuthorityPanel className="mt-6" />}
      {/* G1 WS-E: barn time zone and quiet hours */}
      {canSetBarnClock(user) && <QuietHoursCard className="mt-6" />}
      {/* FF-29-R004 / R011 (B30): what each channel did with the barn's task notices; shows only once its read answers */}
      {canSetBarnClock(user) && <NotificationDeliveriesCard className="mt-6" />}
      {(canSetBarnClock(user) || Boolean(activeBarn?.get?.())) && <PaperworkRenewalCard className="mt-6" />}
      {/* FF-48-R005: shown only while the rider-health switch is on (AI owns this entry, lead 9 Nov 2026). */}
      <RiderHealthCard className="mt-6" />

      {canBulkImport && (
        <Card className="mt-6" data-testid="bulk-import-card">
          <div className="flex items-start justify-between gap-4 flex-wrap">
            <div className="flex-1 min-w-[260px]">
              <div className="label-eyebrow">Records</div>
              <h3 className="font-display text-2xl text-equine-ink mt-1">Bulk Import From CSV</h3>
              <p className="text-equine-inkMuted text-[15px] mt-2 max-w-xl">
                Horses, owners, riders, team invitations, feed templates, medications, inventory and supplies, schedules, training logs and service providers. Every file is previewed row by row; riders under 18 are held for guardian review.
              </p>
            </div>
            <button onClick={() => navigate("/settings/import")} data-testid="open-bulk-import" className="btn-secondary inline-flex items-center gap-2 whitespace-nowrap">
              <Upload className="w-4 h-4" /> Open Bulk Import
            </button>
          </div>
        </Card>
      )}

      <NotificationPrefsCard />
      {/* FF-29-R002: the reader's own quiet hours (dormant until the server offers them) */}
      <MyQuietHoursCard />
      {/* Phone notifications PR 1: what reaches this person's phone (dormant until the server offers it) */}
      <PhoneNotificationsCard />
      {/* FF-28-R008: who may message you, beside your own messaging controls (adults; dormant until offered) */}
      <BlockedPeopleCard />
      {/* FF-29-R009: routine owner-update email cadence (owners; dormant until offered) */}
      {user?.role === "horse_owner" && <OwnerUpdateEmailCard />}

      {canManageVisibility && (
        <Card className="mt-6" data-testid="barn-visibility-policy-card">
          <div className="flex items-start justify-between gap-4 flex-wrap">
            <div className="flex-1 min-w-[260px]">
              <div className="label-eyebrow">Owner-Safe Summary Visibility</div>
              <h3 className="font-display text-2xl text-equine-ink mt-1">Total Horse Count</h3>
              <p className="text-equine-inkMuted text-[15px] mt-2 max-w-2xl">
                Choose whether owner, guardian, and rider views show the barn-wide horse total. This is count-only: no staff notes, alert details, care payloads, billing data, or private horse records are shared.
              </p>
            </div>
            <StatusPill tone={visibilityMode === "community" ? "success" : "neutral"}>
              {visibilityMode === "community" ? "Community Count" : "Siloed"}
            </StatusPill>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3 mt-5">
            <button
              type="button"
              onClick={() => saveVisibilityPolicy("siloed")}
              disabled={visibilityLoading || visibilitySaving || visibilityMode === "siloed"}
              data-testid="visibility-policy-siloed"
              className="btn-secondary text-left p-4 h-auto flex items-start gap-3 disabled:opacity-50"
            >
              <EyeOff className="w-4 h-4 mt-0.5 text-equine-lilac flex-shrink-0" />
              <div>
                <div className="text-sm text-equine-ink">Siloed</div>
                <div className="text-sm text-equine-inkMuted mt-0.5">
                  Owners and riders see only their approved horse context.
                </div>
              </div>
            </button>
            <button
              type="button"
              onClick={() => saveVisibilityPolicy("community")}
              disabled={visibilityLoading || visibilitySaving || visibilityMode === "community"}
              data-testid="visibility-policy-community"
              className="btn-secondary text-left p-4 h-auto flex items-start gap-3 disabled:opacity-50"
            >
              <Eye className="w-4 h-4 mt-0.5 text-equine-sage flex-shrink-0" />
              <div>
                <div className="text-sm text-equine-ink">Community Count</div>
                <div className="text-sm text-equine-inkMuted mt-0.5">
                  Owner-safe views may show the total active horse count only.
                </div>
              </div>
            </button>
          </div>
        </Card>
      )}

      {["super_admin", "platform_admin"].includes(user?.platform_role) && <SmsProofCard />}
      {["super_admin", "platform_admin"].includes(user?.platform_role) && <PushProofCard />}
    </div>
  );
}
