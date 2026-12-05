import React, { useSyncExternalStore } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { Card, PageHeader } from "../components/Primitives";
import SessionsCard from "../components/SessionsCard";
import GoogleAccountAction from "../components/GoogleAccountAction";
import MfaCard from "../components/MfaCard";
import ReferralCard from "../components/ReferralCard";
import GoogleCalendarSync from "../components/GoogleCalendarSync";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { canAccessSubscriptionBilling, isPlatformAdmin } from "../lib/permissions";
import { isMinorAccount, riderAgeUnknown } from "../lib/billingAccess";
import { activeBarn, subscribeAuthorityChanges } from "../lib/api";

function CalendarConnectionCleanup() {
  const scope = useOperationalContext();
  return <GoogleCalendarSync scope={scope} cleanupOnly />;
}

export default function Account() {
  const { user } = useAuth();
  const barn = useSyncExternalStore(subscribeAuthorityChanges,
    () => activeBarn.get() || user?.barn_id || user?.primary_barn_id);
  return (
    <div data-testid="account-page">
      <PageHeader eyebrow="Your account" title="Account" subtitle="Manage your sign-in and security." />
      <Card>
        <h2 className="font-display text-2xl">Sign-in details</h2>
        <p className="mt-2 break-words">{user?.email || "Email not provided"}</p>
        <p className="mt-2 text-sm text-equine-inkMuted">View your identity and role details in <Link to="/profile" className="underline">My Profile</Link>.</p>
      </Card>
      <Card className="mt-6">
        <h2 className="font-display text-2xl">Private drafts</h2>
        <p className="mt-2 text-sm text-equine-inkMuted">Export saved input or recover a recently discarded draft.</p>
        <Link to="/account/private-drafts" className="btn-secondary inline-flex mt-4">Review private drafts</Link>
      </Card>
      {user?.id && <GoogleAccountAction key={user.id} accountId={user.id} />}
      <SessionsCard />
      <MfaCard className="mt-6" platformRole={isPlatformAdmin(user)} />
      <ReferralCard />
      <CalendarConnectionCleanup key={JSON.stringify([user?.id, barn, user?.role, user?.platform_role])} />
      {!isMinorAccount(user) && !riderAgeUnknown(user) && <Card className="mt-6" data-testid="account-subscription">
        <h2 className="font-display text-2xl">EquineSync subscription</h2>
        {canAccessSubscriptionBilling(user) ? <>
          <p className="mt-2 text-sm text-equine-inkMuted">View your current plan and available subscription management options.</p>
          <Link to="/billing/subscription" className="btn-primary inline-flex mt-4">Manage EquineSync subscription</Link>
        </> : <p className="mt-2 text-sm text-equine-inkMuted">Subscription management is not available for your current role. <Link to="/support" className="underline">Contact support</Link> for help with your account.</p>}
      </Card>}
    </div>
  );
}
