import MyBills from "./pages/MyBills";
import BillingResponsibilities from "./pages/BillingResponsibilities";
import TrainerBillingAgreements from "./pages/TrainerBillingAgreements";
import { InputRecoveryProvider } from "./context/InputRecoveryContext";
import { isNativeShell } from "./lib/nativeShell";
import LaunchMoment from "./components/LaunchMoment";
import React, { useEffect, useRef, useState } from "react";
import "./App.css";
import "./index.css";
import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "./context/AuthContext";
import { Toaster } from "sonner";
import { TOAST_TEXT } from "./lib/toastText";
import { ROLE_GROUPS, canAccessRole, OWNER_HORSE_LIST_ROLES, OWNER_HORSE_ROLES, CARE_WORKFLOW_ROLES } from "./lib/permissions";

import AppShell from "./components/AppShell";
import { AssistantPage } from "./components/assistant";
import Login from "./pages/Login";
import LoginVerify from "./pages/LoginVerify";
import LoginRedirect from "./components/LoginRedirect";
import Landing from "./pages/Landing";
import RolePage from "./pages/RolePage";
import OurStory from "./pages/OurStory";
import PressPage from "./pages/PressPage";
import { HowItWorksPage, JoinPage, PricingPage } from "./pages/SitePages";
import Signup from "./pages/Signup";
import LegalPage from "./pages/LegalPage";
import AgreeTerms from "./pages/AgreeTerms";
import Enrollment from "./pages/Enrollment";
import Forbidden from "./pages/Forbidden";
import Horses from "./pages/Horses";
import OwnerHorses from "./pages/OwnerHorses";
import HorseProfile from "./pages/HorseProfile";
import HorseProfileEdit from "./pages/HorseProfileEdit";
import OwnerCareLedger from "./pages/OwnerCareLedger";
import HorseTransfers from "./pages/HorseTransfers";
import GrantedLedgerView from "./pages/GrantedLedgerView";
import Riders from "./pages/Riders";
import Owners from "./pages/Owners";
import Lessons from "./pages/Lessons";
import GoogleCalendarReturn from "./pages/GoogleCalendarReturn";
import { CALLBACK_PATH } from "./lib/googleCalendarReturn";
import Training from "./pages/Training";
import Health from "./pages/Health";
import Medications from "./pages/Medications";
import Feed from "./pages/Feed";
import Billing from "./pages/Billing";
import BillingDrafts from "./pages/BillingDrafts";
import MessagingEntry from "./pages/MessagingEntry";
import MessageDrafts from "./pages/MessageDrafts";
import MessagesUnread from "./pages/MessagesUnread";
import { BroadcastReceived, BroadcastsReceived, BroadcastThread } from "./pages/Broadcasts";
import BroadcastSender from "./pages/BroadcastSender";
import OwnerPortal from "./pages/OwnerPortal";
import LessonPackages from "./pages/LessonPackages";
import OwnerDocuments from "./pages/OwnerDocuments";
import Incidents from "./pages/Incidents";
import Inventory from "./pages/Inventory";
import Settings from "./pages/Settings";
import YourData from "./pages/YourData";
import BlockedPeople from "./pages/BlockedPeople";
import ScreensAtNight from "./pages/ScreensAtNight";
import RiderHealth from "./pages/RiderHealth";
import MyProfile from "./pages/MyProfile";
import Account from "./pages/Account";
import PrivateDrafts from "./pages/PrivateDrafts";
import { PrivateClosureExportDownload } from "./components/PrivateCustodyControls";
import BulkImport from "./pages/BulkImport";
import Onboarding from "./pages/Onboarding";
import AcceptInvite from "./pages/AcceptInvite";
import ResetPassword from "./pages/ResetPassword";
import VerifyEmail from "./pages/VerifyEmail";
import DocusignCallback from "./pages/DocusignCallback";
import MonitoringProof from "./pages/MonitoringProof";
import Reports from "./pages/Reports";
import ReviewQueue from "./pages/ReviewQueue";
import Today from "./pages/Today";
import Care from "./pages/Care";
import CareNotices from "./pages/CareNotices";
import { BARN_LEAD_ROLES } from "./lib/barnLeads";
import CommunityHelp from "./pages/CommunityHelp";
import MyWork from "./pages/MyWork";
import MyRequests from "./pages/MyRequests";
import OwnerInvitation from "./pages/OwnerInvitation";
import Rehab from "./pages/Rehab";
import Turnout from "./pages/Turnout";
import StallMap from "./pages/StallMap";
import BarnLocations from "./pages/BarnLocations";
import ArenaSchedule from "./pages/ArenaSchedule";
import Waitlist from "./pages/Waitlist";
import ServiceOpenings, { SERVICE_OPENINGS_ROLES } from "./pages/ServiceOpenings";
import PastureSchedule from "./pages/PastureSchedule";
import TurnoutRequests from "./pages/TurnoutRequests";
import TrainerConnections from "./pages/TrainerConnections";
import Equipment from "./pages/Equipment";
import HealthReminders from "./pages/HealthReminders";
import HealthDocuments from "./pages/HealthDocuments";
import HealthCareLogs from "./pages/HealthCareLogs";
import WeightTrends from "./pages/WeightTrends";
import Payments from "./pages/Payments";
import RecurringBilling from "./pages/RecurringBilling";
import Expenses from "./pages/Expenses";
import FinancialDashboard from "./pages/FinancialDashboard";
import FormsSignatures from "./pages/FormsSignatures";
import EmergencyContacts from "./pages/EmergencyContacts";
import EmergencyWorkflows from "./pages/EmergencyWorkflows";
import TrainingPlans from "./pages/TrainingPlans";
import Competitions from "./pages/Competitions";
import RideGps from "./pages/RideGps";
import PerformanceAnalytics from "./pages/PerformanceAnalytics";
import StaffScheduling from "./pages/StaffScheduling";
import HandoffReports from "./pages/HandoffReports";
import TimeClock from "./pages/TimeClock";
import AiAutomation from "./pages/AiAutomation";
import Integrations from "./pages/Integrations";
import MobileReadiness from "./pages/MobileReadiness";
import AuditLog from "./pages/AuditLog";
import SubscriptionBilling from "./pages/SubscriptionBilling";
import MyLessons from "./pages/MyLessons";
import MyAssessments from "./pages/MyAssessments";
import RiderAssessments from "./pages/RiderAssessments";
import RiderPractice from "./pages/RiderPractice";
import RiderProfiles from "./pages/RiderProfiles";
import RiderProfileLinks from "./pages/RiderProfileLinks";
import { PROFILE_READERS, PROFILE_DIRECTORY_ROLES } from "./lib/riderProfiles";
import SubscriptionSuccess from "./pages/SubscriptionSuccess";
import TrainerPackagePurchase from "./pages/TrainerPackagePurchase";
import InvoicePaymentReturn from "./pages/InvoicePaymentReturn";
import Support from "./pages/Support";
import RoleHome from "./pages/RoleHome";
import RoleIntake from "./pages/RoleIntake";
import { resolvePostLoginPath, SETUP_ROUTE } from "./lib/roleLanding";
import { activeBarn, api } from "./lib/api";
import { EVENTS, track, trackPage } from "./lib/analytics";
import { NavigationOriginTracker, originIdentity } from "./lib/navigationOrigin";
import DashboardResolver from "./features/dashboards/DashboardResolver";
import FacilityDashboard from "./features/dashboards/FacilityDashboard";
import ManagerDashboard from "./features/dashboards/ManagerDashboard";
import StaffDashboard from "./features/dashboards/StaffDashboard";
import TrainerDashboard from "./features/dashboards/TrainerDashboard";
import OwnerDashboard from "./features/dashboards/OwnerDashboard";
import EmergencyCareClause from "./pages/EmergencyCareClause";
import GuardianDashboard from "./features/dashboards/GuardianDashboard";
import RiderDashboard from "./features/dashboards/RiderDashboard";
import ServiceProviderDashboard from "./features/dashboards/ServiceProviderDashboard";
import ProviderInvoices from "./pages/ProviderInvoices";
import ProviderVisits from "./pages/ProviderVisits";
import ProviderHorses from "./pages/ProviderHorses";
import ServicePlanList from "./features/servicePlans/ServicePlanList";
import ServicePlanDetail from "./features/servicePlans/ServicePlanDetail";
import ServicePlanOffer from "./features/servicePlans/ServicePlanOffer";
import ProviderRecommendations from "./pages/ProviderRecommendations";
import ProviderDirectory from "./features/directory/ProviderDirectory";

// Admin Portal (Admin-1)
import AdminLayout from "./pages/admin/AdminLayout";
import { BirthdateGate } from "./components/BirthdateRequiredStep";
import AdminDashboard from "./pages/admin/AdminDashboard";
import AdminPlaceholder from "./pages/admin/AdminPlaceholder";
import AdminUsers from "./pages/admin/AdminUsers";
import AdminPlatformRoles from "./pages/admin/AdminPlatformRoles";
import AdminEmergencyAccess from "./pages/admin/AdminEmergencyAccess";
import AdminApprovals from "./pages/admin/AdminApprovals";
import AdminCredentials from "./pages/admin/AdminCredentials";
import AdminFacilities from "./pages/admin/AdminFacilities";
import AdminHorses from "./pages/admin/AdminHorses";
import AdminSubscriptions from "./pages/admin/AdminSubscriptions";
import AdminBilling from "./pages/admin/AdminBilling";
import AdminAuditLogs from "./pages/admin/AdminAuditLogs";
import AdminSupport from "./pages/admin/AdminSupport";
import AdminAssist from "./pages/admin/AdminAssist";
import AdminFeatures from "./pages/admin/AdminFeatures";
import AdminAlerts from "./pages/admin/AdminAlerts";
// Admin-7B
import AdminReports from "./pages/admin/AdminReports";
import AdminIntegrations from "./pages/admin/AdminIntegrations";
import AdminSettings from "./pages/admin/AdminSettings";
import AdminLogin from "./pages/admin/AdminLogin";
import AdminLoginVerify from "./pages/admin/AdminLoginVerify";
import AdminMonitoringProof from "./pages/admin/AdminMonitoringProof";
import AdminTestimonialConsents from "./pages/admin/AdminTestimonialConsents";
import BarnAccess from "./pages/BarnAccess";
import HorseMoves from "./pages/HorseMoves";
import { HorseStaysList, HorseStayDetail } from "./pages/HorseStays";
import { GroupVisitsList, GroupVisitDetail, OwnerGroupVisit } from "./pages/CareGroupVisits";
import { GROUP_VISIT_MANAGEMENT_ROLES, GROUP_VISIT_OWNER_SIDE_ROLES } from "./lib/groupVisitsCapability";
import { InstructionReviewsPage, InstructionReviewStatus } from "./pages/CareInstructionReviews";
import { INSTRUCTION_REVIEW_LEAD_ROLES, INSTRUCTION_REVIEW_STAFF_ROLES } from "./lib/instructionReviews";
import { STAFF_ROLES as CARE_HELP_STAFF_ROLES } from "./lib/careHelp";
import CareNeedHelp from "./pages/CareNeedHelp";
import InboxGmail, { InboxGmailCallback } from "./pages/InboxGmail";
import NativeGmailReturn from "./components/NativeGmailReturn";
import TrainingEventDutiesResults from "./pages/TrainingEventDutiesResults";
import EventEstimateReviews from "./components/EventEstimateReview";
import TrainingEventTravel from "./pages/TrainingEventTravel";
import { TrainingEventsList, TrainingEventDetail } from "./pages/TrainingEvents";
import { TRAINING_EVENT_ROLES, opensTrainingEvents, useTrainingEventCapabilities } from "./lib/trainingEventsCapability";
import { MaintenanceHome, MaintenanceIssueDetail, MAINTENANCE_ROLES } from "./pages/Maintenance";
import AddPeople from "./pages/AddPeople";
import PurchaseOrders from "./pages/PurchaseOrders";
import PaymentGate from "./components/PaymentGate";
import TermsGate from "./components/TermsGate";

const Protected = ({ children }) => {
  const { user, loading } = useAuth();
  if (loading) return <div className="min-h-screen flex items-center justify-center text-equine-inkMuted">Loading…</div>;
  if (!user) return <LoginRedirect />;
  return <BirthdateGate><TermsGate>{children}</TermsGate></BirthdateGate>;
};

const RoleProtected = ({ roles, children }) => {
  const { user } = useAuth();
  if (!canAccessRole(user, roles)) return <Forbidden />;
  return children;
};

const SetupProtected = ({ children }) => {
  const { user } = useAuth();
  const [state, setState] = useState({ loading: true, readiness: null, error: null });

  useEffect(() => {
    let alive = true;
    if (!user) {
      setState({ loading: false, readiness: null, error: null });
      return () => { alive = false; };
    }
    setState({ loading: true, readiness: null, error: null });
    api.get("/onboarding/readiness")
      .then((response) => {
        if (alive) setState({ loading: false, readiness: response.data, error: null });
      })
      .catch((error) => {
        if (alive) setState({ loading: false, readiness: null, error });
      });
    return () => { alive = false; };
  }, [user]);

  if (!user) return <LoginRedirect />;
  if (user.birthdate_required) return <BirthdateGate>{null}</BirthdateGate>;   // founder, 9 Nov 2026
  if (state.loading) {
    return (
      <div className="min-h-[40vh] flex items-center justify-center text-equine-inkMuted">
        Checking setup readiness…
      </div>
    );
  }
  if (state.error?.response?.status === 403) {
    return <Navigate to={resolvePostLoginPath(user)} replace />;
  }
  if (state.error) {
    return (
      <div data-testid="setup-readiness-error" className="max-w-3xl mx-auto rounded-2xl border border-equine-clay/30 bg-equine-clay/10 p-5 text-equine-ivory">
        Setup readiness could not load. Please refresh and try again.
      </div>
    );
  }
  return React.isValidElement(children)
    ? React.cloneElement(children, { setupReadiness: state.readiness })
    : children;
};

// FF-01-R002: where each in-app page was opened from, for the app-wide Back.
const OriginTracker = () => {
  const { user, loading } = useAuth();
  return <NavigationOriginTracker identity={originIdentity({ user, loading, barnId: activeBarn.get() })} />;
};

// Route templates only (record ids become ":id"; query strings are dropped).
// Waits for the session read so a reload sends one page view with its role.
const AnalyticsRouteTracker = () => {
  const { pathname } = useLocation();
  const { user, loading } = useAuth();
  const roleRef = useRef(null);
  roleRef.current = user?.role || null;
  useEffect(() => {
    if (loading) return;
    const role = roleRef.current;
    const route = trackPage(pathname);
    if (route.startsWith("/role-home/")) track(EVENTS.ROLE_LANDING_VIEWED, { route, role_type: role });
    else if (route === "/dashboard" || route.startsWith("/dashboard/") || route === "/admin/portal/dashboard") {
      track(EVENTS.DASHBOARD_VIEWED, { dashboard: route, role_type: role });
    } else if (route.startsWith("/owner/horses/")) track(EVENTS.HORSE_LEDGER_VIEWED, { route, role_type: role });
  }, [pathname, loading]);
  return null;
};

const permit = (element, roles) => <RoleProtected roles={roles}>{element}</RoleProtected>;
// FF-12 arrivals: the server decides each person's projection.
const HORSE_STAY_ROLES = ["admin", "barn_owner", "barn_manager", "groom", "working_student", "trainer", "horse_owner", "parent"];
// FF-10 group provider visits: management organises; the owner side signs its own horses up. The server decides.
const GROUP_VISIT_OWNER_ROLES = [...GROUP_VISIT_OWNER_SIDE_ROLES, ...GROUP_VISIT_MANAGEMENT_ROLES];
// FF-17 training events: staff manage; owners and guardians see their own riders' entries. A login whose role opens none
// of these pages has them while it is a rider's guardian for events, as the server says.
const TrainingEventPage = ({ children }) => {
  const { user } = useAuth();
  const [attempt, setAttempt] = useState(0);
  const byRole = canAccessRole(user, TRAINING_EVENT_ROLES);
  const answer = useTrainingEventCapabilities(!byRole, attempt);
  if (byRole || opensTrainingEvents(user, answer)) return children;
  if (answer === null) return <p role="status">Loading…</p>;
  if (!answer.failed) return <Forbidden />;
  return <div role="alert">Events could not be loaded.{" "}
    <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try Again</button></div>;
};

const ROLE_DASHBOARD_ROLES = {
  facility: ["admin", "barn_owner"],
  manager: ["barn_manager"],
  staff: ["groom", "working_student"],
  trainer: ["trainer"],
  owner: ["horse_owner"],
  guardian: ["parent"],
  rider: ["rider"],
  serviceProvider: ["service_provider", "veterinarian", "farrier"],
};

const BN17D_DIRECT_ROUTE_ROLES = {
  barnOperations: ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"],
  horseDirectory: ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"],
  facilityDirectory: ["admin", "barn_owner"],
  // The roles the server lets manage owner records (core/barn_scope.BARN_MANAGEMENT_ROLES; routes/care.py, the owner
  // invitations): the lead, 15 Nov 2026, so a barn manager has the screen for what the server already lets them do.
  ownerDirectory: ["admin", "barn_owner", "barn_manager"],
  trainingWorkflow: ["admin", "barn_owner", "barn_manager", "trainer"],
  careWorkflow: CARE_WORKFLOW_ROLES,
  inventoryWorkflow: ["admin", "barn_owner", "barn_manager"],
  aiDraftWorkflow: ["admin", "barn_owner", "barn_manager", "trainer", "horse_owner", "groom", "working_student"],
  operationalMessaging: ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"],
  checkoutReturn: [
    "admin",
    "barn_owner",
    "barn_manager",
    "trainer",
    "groom",
    "working_student",
    "horse_owner",
    "parent",
    "rider",
    "service_provider",
    "veterinarian",
    "farrier",
  ],
  accountSettings: [
    "admin",
    "barn_owner",
    "barn_manager",
    "trainer",
    "groom",
    "working_student",
    "horse_owner",
    "parent",
    "rider",
    "service_provider",
    "veterinarian",
    "farrier",
  ],
};

function App() {
  return (
    <div className="App">
      <LaunchMoment />
      <BrowserRouter>
        <AuthProvider>
          <InputRecoveryProvider>
          <Toaster position="top-right" theme="dark" toastOptions={TOAST_TEXT} />
          <AnalyticsRouteTracker />
          <OriginTracker />
          <NativeGmailReturn />
          <Routes>
            <Route path="/" element={isNativeShell() ? <Navigate to="/login" replace /> : <Landing />} />
            {/* The public role pages are marketing, like the landing page, so the native shell opens sign-in instead. */}
            <Route path="/for/:role" element={isNativeShell() ? <Navigate to="/login" replace /> : <RolePage />} />
            <Route path="/how-it-works" element={isNativeShell() ? <Navigate to="/login" replace /> : <HowItWorksPage />} />
            <Route path="/our-story" element={isNativeShell() ? <Navigate to="/login" replace /> : <OurStory />} />
            <Route path="/press" element={isNativeShell() ? <Navigate to="/login" replace /> : <PressPage />} />
            <Route path="/pricing" element={isNativeShell() ? <Navigate to="/login" replace /> : <PricingPage />} />
            <Route path="/join" element={isNativeShell() ? <Navigate to="/login" replace /> : <JoinPage />} />
            <Route path="/enroll" element={<Enrollment />} />
            <Route path="/signup" element={<Signup />} />
            <Route path="/signup/success" element={<Navigate to="/billing/success" replace />} />
            <Route path={CALLBACK_PATH} element={<GoogleCalendarReturn />} />
            <Route path="/login" element={<Login />} />
            {/* The sign-in code step (second factor) on its own page; Login hands the challenge over in router state. */}
            <Route path="/login/verify" element={<LoginVerify />} />
            <Route path="/terms" element={<LegalPage doc="terms" />} />
            <Route path="/privacy" element={<LegalPage doc="privacy" />} />
            {/* #1587 PR 5a (IDENTITY_FEATURES=terms_prompt): where a signed-in person agrees to the current versions. Like
                every signed-in page it sits behind the payment gate; the reminder that links here is in the shell. */}
            <Route path="/agree" element={<Protected><PaymentGate><AgreeTerms /></PaymentGate></Protected>} />
            <Route path="/accept-invite" element={<AcceptInvite />} />
            <Route path="/recover-private-export" element={<PrivateClosureExportDownload />} />
            <Route path="/reset-password" element={<ResetPassword />} />
            <Route path="/verify-email" element={<VerifyEmail />} />
            <Route path="/docusign/callback" element={<DocusignCallback />} />
            <Route path="/monitoring-proof" element={<MonitoringProof />} />
            {/* FF-45-R005: the guardian's bell notice (core/testimonial_consents.py) links here; the consents are on Settings. */}
            <Route path="/me/testimonial-consents" element={<Navigate to="/settings#testimonial-consents" replace />} />

            {/* Admin Portal (Admin-1) — own shell + platform_role gate.
                Namespace is /admin/portal/* (NOT /admin/*) so it never
                shadows the legacy barn-admin pages at /admin/billing
                (Phase 15.E) and /admin/review-queue (Phase 13). The
                regression test
                backend/tests/test_admin_portal_admin1.py::test_no_app_js_admin_path_collision
                enforces this invariant. */}
            <Route path="/admin/portal" element={<AdminLayout />}>
              <Route index element={<Navigate to="/admin/portal/dashboard" replace />} />
              <Route path="dashboard" element={<AdminDashboard />} />
              <Route path="users" element={<AdminUsers />} />
              <Route path="platform-roles" element={<AdminPlatformRoles />} />
              <Route path="emergency-access" element={<AdminEmergencyAccess />} />
              <Route path="approvals" element={<AdminApprovals />} />
              <Route path="credentials" element={<AdminCredentials />} />
              <Route path="facilities" element={<AdminFacilities />} />
              <Route path="horses" element={<AdminHorses />} />
              <Route path="subscriptions" element={<AdminSubscriptions />} />
              <Route path="billing" element={<AdminBilling />} />
              <Route path="permissions" element={<AdminPlaceholder section="Permissions" description="Read-only role × capability matrix from the backend." />} />
              <Route path="support" element={<AdminSupport />} />
              <Route path="alerts" element={<AdminAlerts />} />
              <Route path="reports" element={<AdminReports />} />
              <Route path="integrations" element={<AdminIntegrations />} />
              <Route path="settings" element={<AdminSettings />} />
              <Route path="audit-logs" element={<AdminAuditLogs />} />
              <Route path="assist" element={<AdminAssist />} />
              <Route path="features" element={<AdminFeatures />} />
              <Route path="monitoring-proof" element={<AdminMonitoringProof />} />
              {/* FF-45-R005: reached from Reports once the list answers (404 while PROVIDER_FEATURES omits testimonial_consents). */}
              <Route path="testimonial-consents" element={<AdminTestimonialConsents />} />
            </Route>
            {/* Admin-7B — dedicated admin login route. Uses existing
                /api/auth/login under the hood; no separate admin auth
                backend, no admin password store. Sits OUTSIDE
                AdminLayout so the gate redirect can land here without
                a loop. */}
            <Route path="/admin/portal/login" element={<AdminLogin />} />
            {/* Its code step, also outside AdminLayout. */}
            <Route path="/admin/portal/login/verify" element={<AdminLoginVerify />} />

            <Route element={<Protected><PaymentGate><AppShell /></PaymentGate></Protected>}>
              <Route path="/dashboard" element={<DashboardResolver />} />
              <Route path="/dashboard/facility" element={permit(<FacilityDashboard />, ROLE_DASHBOARD_ROLES.facility)} />
              <Route path="/dashboard/manager" element={permit(<ManagerDashboard />, ROLE_DASHBOARD_ROLES.manager)} />
              <Route path="/dashboard/staff" element={permit(<StaffDashboard />, ROLE_DASHBOARD_ROLES.staff)} />
              <Route path="/dashboard/trainer" element={permit(<TrainerDashboard />, ROLE_DASHBOARD_ROLES.trainer)} />
              <Route path="/dashboard/owner" element={permit(<OwnerDashboard />, ROLE_DASHBOARD_ROLES.owner)} />
              <Route path="/dashboard/guardian" element={permit(<GuardianDashboard />, ROLE_DASHBOARD_ROLES.guardian)} />
              <Route path="/dashboard/rider" element={permit(<RiderDashboard />, ROLE_DASHBOARD_ROLES.rider)} />
              <Route path="/dashboard/service-provider" element={permit(<ServiceProviderDashboard />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/invoices" element={permit(<ProviderInvoices />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/visits" element={permit(<ProviderVisits />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/visit-requests" element={permit(<ProviderVisits />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/horses" element={permit(<ProviderHorses />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/recommendations" element={permit(<ProviderRecommendations />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              {/* FF-46-R006: recurring service plans. The server's notices link to the two lists; a plan's owner side is any
                  adult owner of the horse whatever their role, so the owner pages are not role-gated (the server scopes them). */}
              <Route path="/service-provider/service-plans" element={permit(<ServicePlanList side="provider" />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/service-plans/new" element={permit(<ServicePlanOffer />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/service-provider/service-plans/:planId" element={permit(<ServicePlanDetail side="provider" />, ROLE_DASHBOARD_ROLES.serviceProvider)} />
              <Route path="/me/service-plans" element={<ServicePlanList side="owner" />} />
              <Route path="/me/service-plans/:planId" element={<ServicePlanDetail side="owner" />} />
              {/* FF-27-R004/R005: the provider directory. GET /directory/providers takes any signed-in person, so the
                  route is not role-gated; the page shows nothing until that route answers (404 while it is switched off). */}
              <Route path="/directory" element={<ProviderDirectory />} />
              <Route path="/role-intake/:profile" element={<RoleIntake />} />
              <Route path="/role-home/:profile" element={<RoleHome />} />
              <Route path="/intake/facility-founder" element={<Navigate to="/role-intake/barn-owner" replace />} />
              <Route path="/intake/manager" element={<Navigate to="/role-intake/manager" replace />} />
              <Route path="/intake/staff" element={<Navigate to="/role-intake/staff" replace />} />
              <Route path="/intake/trainer" element={<Navigate to="/role-intake/trainer" replace />} />
              <Route path="/intake/owner" element={<Navigate to="/role-intake/owner" replace />} />
              <Route path="/intake/guardian" element={<Navigate to="/role-intake/guardian" replace />} />
              <Route path="/intake/rider" element={<Navigate to="/role-intake/rider" replace />} />
              <Route path="/today" element={permit(<Today />, BN17D_DIRECT_ROUTE_ROLES.barnOperations)} />
              {/* FF-09-R009: the Care home (care views by horse, location or person). */}
              <Route path="/care" element={permit(<Care />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              {/* FF-21-R007: the barn's care notice set-up, read-only, for the leads the server answers. */}
              <Route path="/care/notices" element={permit(<CareNotices />, BARN_LEAD_ROLES)} />
              <Route path="/my-work" element={permit(<MyWork />, ROLE_GROUPS.staff)} />
              {/* Founder 14b: the receipts of identity changes this person asked for (identity_authority). Any signed-in
                  person: someone who asked as a trainer keeps a limited receipt after their role changes, and the server
                  shows each person only their own. */}
              <Route path="/my-requests" element={<MyRequests />} />
              {/* Founder 14b: an owner accepts a barn's invitation; the server checks the invitation and the email. */}
              <Route path="/owner-invitation" element={<OwnerInvitation />} />
              <Route path="/community-help" element={permit(<CommunityHelp />, ROLE_GROUPS.communityHelp)} />
              <Route path="/barn-board" element={<Navigate to="/today" replace />} />
              <Route path="/setup/facility" element={<SetupProtected><Onboarding /></SetupProtected>} />
              <Route path="/onboarding" element={<Navigate to={SETUP_ROUTE} replace />} />
              <Route path="/horses" element={permit(<Horses />, BN17D_DIRECT_ROUTE_ROLES.horseDirectory)} />
              <Route path="/horses/:id" element={permit(<HorseProfile />, BN17D_DIRECT_ROUTE_ROLES.horseDirectory)} />
              {/* FF-06-R010 (a): the roles PATCH /horses/{id} lets save (core/horse_profile_writes.require_profile_edit:
                  barn management and trainers by role, the owner side as owner, co-owner or a minor owner's guardian). */}
              <Route path="/horses/:id/edit" element={permit(<HorseProfileEdit />, ["admin", "barn_owner", "barn_manager", "trainer", "horse_owner", "parent", "rider"])} />
              <Route path="/my-horses" element={permit(<OwnerHorses />, OWNER_HORSE_LIST_ROLES)} />
              <Route path="/my-horses/care" element={permit(<OwnerHorses care />, OWNER_HORSE_ROLES)} />
              {/* A guardian's link can sit on anyone's account: the page shows each person only what's theirs. */}
              <Route path="/horse-transfers" element={permit(<HorseTransfers />, ["horse_owner", "rider", "parent", "admin", "barn_manager", "barn_owner", "trainer", "groom", "working_student", "service_provider", "veterinarian", "farrier"])} />
              <Route path="/my-horses/training" element={permit(<OwnerHorses purpose="training" />, OWNER_HORSE_ROLES)} />
              <Route path="/my-horses/training/:horseId" element={permit(<OwnerCareLedger purpose="training" />, OWNER_HORSE_ROLES)} />
              <Route path="/my-horses/health" element={permit(<OwnerHorses purpose="health" />, OWNER_HORSE_ROLES)} />
              <Route path="/my-horses/health/:horseId" element={permit(<OwnerCareLedger purpose="health" />, OWNER_HORSE_ROLES)} />
              <Route path="/my-horses/requests" element={permit(<OwnerHorses purpose="requests" />, OWNER_HORSE_ROLES)} />
              <Route path="/my-horses/requests/:horseId" element={permit(<OwnerCareLedger purpose="requests" />, OWNER_HORSE_ROLES)} />
              {/* FF-01-R006: the owner's horse page and a shared ledger sit in the shell, as the /my-horses pages do, so whoever
                  opens one has the app's header and their own role's menu around it. */}
              <Route path="/owner/horses/:horseId" element={permit(<OwnerCareLedger />, ["horse_owner", "parent", "rider", "admin", "barn_manager"])} />
              {/* FF-07-R009: whoever holds a ledger share, or previews one; the server decides what each sees. */}
              <Route path="/horses/:horseId/ledger-view" element={permit(<GrantedLedgerView />, ["horse_owner", "rider", "parent", "admin", "barn_manager", "barn_owner", "trainer", "groom", "working_student", "service_provider", "veterinarian", "farrier"])} />
              <Route path="/my-lessons" element={permit(<MyLessons />, ["parent", "rider", "horse_owner"])} />
              {/* FF-16-R008: the server decides who reads which assessment view; staff who are family read as family. */}
              <Route path="/my-assessments/:riderId" element={permit(<MyAssessments />, BN17D_DIRECT_ROUTE_ROLES.checkoutReturn)} />
              <Route path="/rider-assessments" element={permit(<RiderAssessments />, BN17D_DIRECT_ROUTE_ROLES.trainingWorkflow)} />
              <Route path="/rider-profile-links" element={permit(<RiderProfileLinks />, PROFILE_DIRECTORY_ROLES)} />
              <Route path="/rider-profiles" element={permit(<RiderProfiles />, PROFILE_DIRECTORY_ROLES)} />
              <Route path="/rider-profiles/:riderId" element={permit(<RiderProfiles />, PROFILE_READERS)} />
              <Route path="/rider-practice" element={permit(<RiderPractice />, ["admin", "barn_manager", "trainer"])} />
              <Route path="/riders" element={permit(<Riders />, BN17D_DIRECT_ROUTE_ROLES.facilityDirectory)} />
              <Route path="/owners" element={permit(<Owners />, BN17D_DIRECT_ROUTE_ROLES.ownerDirectory)} />
              <Route path="/lessons" element={permit(<Lessons />, BN17D_DIRECT_ROUTE_ROLES.trainingWorkflow)} />
              <Route path="/training" element={permit(<Training />, BN17D_DIRECT_ROUTE_ROLES.trainingWorkflow)} />
              <Route path="/health" element={permit(<Health />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              <Route path="/stall-rest" element={permit(<Rehab />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              <Route path="/rehab" element={<Navigate to="/stall-rest" replace />} />
              <Route path="/medications" element={permit(<Medications />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              <Route path="/turnout" element={permit(<Turnout />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              <Route path="/stall-map" element={permit(<StallMap />, ROLE_GROUPS.stallMap)} />
              <Route path="/barn-locations" element={permit(<BarnLocations />, ROLE_GROUPS.locationBoard)} />
              <Route path="/arena-schedule" element={permit(<ArenaSchedule />, ROLE_GROUPS.arenaSchedule)} />
              <Route path="/waitlist" element={permit(<Waitlist />, ROLE_GROUPS.operations)} />
              <Route path="/operations/service-openings" element={permit(<ServiceOpenings />, SERVICE_OPENINGS_ROLES)} />
              <Route path="/pasture-schedule" element={permit(<PastureSchedule />, ROLE_GROUPS.operations)} />
              {/* C72: turnout requests; the server decides what each person sees and decides. */}
              <Route path="/turnout-requests" element={permit(<TurnoutRequests />, ROLE_GROUPS.turnoutRequests)} />
              {/* C72 slice c: a trainer's clients; the server decides who sees what. */}
              <Route path="/trainer-connections" element={permit(<TrainerConnections />, ROLE_GROUPS.trainerConnections)} />
              <Route path="/feed" element={permit(<Feed />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              <Route path="/inventory" element={permit(<Inventory />, BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow)} />
              <Route path="/supply-inventory" element={<Navigate to="/inventory" replace />} />
              {/* FF-24-R003: a trainer or groom named as a purchaser; the page and server decide who holds it. */}
              <Route path="/purchase-orders" element={permit(<PurchaseOrders />, ["trainer", "groom"])} />
              <Route path="/equipment" element={permit(<Equipment />, ROLE_GROUPS.equipment)} />
              <Route path="/health-reminders" element={permit(<HealthReminders />, ROLE_GROUPS.care)} />
              <Route path="/health-documents" element={permit(<HealthDocuments />, ROLE_GROUPS.care)} />
              <Route path="/health-care-logs" element={permit(<HealthCareLogs />, ROLE_GROUPS.care)} />
              <Route path="/weight-trends" element={permit(<WeightTrends />, ROLE_GROUPS.care)} />
              <Route path="/estimate-reviews" element={<EventEstimateReviews />} />
              <Route path="/my-bills" element={<MyBills />} />
              <Route path="/billing/trainer-agreements" element={<TrainerBillingAgreements />} />
              <Route path="/billing/responsibilities" element={permit(<BillingResponsibilities />, ["admin", "barn_owner", "barn_manager"])} />
              <Route path="/billing" element={permit(<Billing />, ROLE_GROUPS.financial)} />
              <Route path="/billing/drafts" element={<BillingDrafts />} />
              {/* F-27-3: Stripe returns Express onboarding to these addresses; each
                  lands on the page that hosts that surface's payouts panel. */}
              <Route path="/billing/connect/complete" element={<Navigate to="/billing" replace />} />
              <Route path="/billing/connect/refresh" element={<Navigate to="/billing" replace />} />
              <Route path="/trainer/connect/complete" element={<Navigate to="/dashboard/trainer" replace />} />
              <Route path="/trainer/connect/refresh" element={<Navigate to="/dashboard/trainer" replace />} />
              <Route path="/service-provider/connect/complete" element={<Navigate to="/dashboard/service-provider" replace />} />
              <Route path="/service-provider/connect/refresh" element={<Navigate to="/dashboard/service-provider" replace />} />
              <Route path="/billing/subscription" element={permit(<SubscriptionBilling />, ROLE_GROUPS.subscriptionBilling)} />
              <Route path="/billing/success" element={permit(<SubscriptionSuccess />, BN17D_DIRECT_ROUTE_ROLES.checkoutReturn)} />
              <Route path="/billing/trainer-packages/:purchaseId" element={permit(<TrainerPackagePurchase />, BN17D_DIRECT_ROUTE_ROLES.checkoutReturn)} />
              {/* Personal receipt access is authenticated here and authorized per record by the billing APIs. */}
              <Route path="/billing/invoices/:invoiceId" element={<InvoicePaymentReturn kind="barn" />} />
              <Route path="/billing/provider-invoices/:invoiceId" element={<InvoicePaymentReturn kind="provider" />} />
              <Route path="/review-queue" element={permit(<ReviewQueue />, [...ROLE_GROUPS.communication, "barn_owner"])} />
              <Route path="/admin/review-queue" element={<Navigate to="/admin/portal/approvals" replace />} />
              <Route path="/admin/billing" element={<Navigate to="/admin/portal/billing" replace />} />
              <Route path="/payments" element={permit(<Payments />, ROLE_GROUPS.financial)} />
              <Route path="/recurring-billing" element={permit(<RecurringBilling />, ROLE_GROUPS.financial)} />
              <Route path="/expenses" element={permit(<Expenses />, ROLE_GROUPS.financial)} />
              <Route path="/financial-dashboard" element={permit(<FinancialDashboard />, ROLE_GROUPS.financial)} />
              <Route path="/incidents" element={permit(<Incidents />, BN17D_DIRECT_ROUTE_ROLES.careWorkflow)} />
              <Route path="/shows" element={permit(<Competitions />, ROLE_GROUPS.training)} />
              <Route path="/documents" element={permit(<HealthDocuments />, ROLE_GROUPS.care)} />
              {/* FF-20: the maintenance home when FACILITY_FEATURES=maintenance, else the Equipment page as before. */}
              <Route path="/maintenance" element={permit(<MaintenanceHome />, MAINTENANCE_ROLES)} />
              <Route path="/maintenance/issues/:issueId" element={permit(<MaintenanceIssueDetail />, MAINTENANCE_ROLES)} />
              <Route path="/staff" element={permit(<StaffScheduling />, ROLE_GROUPS.admin)} />
              <Route path="/staff-tasks" element={<Navigate to="/today" replace />} />
              <Route path="/handoff-reports" element={permit(<HandoffReports />, ROLE_GROUPS.admin)} />
              <Route path="/time-clock" element={permit(<TimeClock />, ROLE_GROUPS.admin)} />
              <Route path="/messaging" element={<MessagingEntry />} />
              {/* FF-28-R001 PR 1: Messages' Drafts view, dormant (COMMS_FEATURES=messages_navigation); off, it goes to /messaging. */}
              <Route path="/messaging/drafts" element={<MessageDrafts />} />
              {/* FF-28-R001 Unread: the inbox read as Unread, where offered (with opened_state on too); otherwise it goes to /messaging. */}
              <Route path="/messaging/unread" element={<MessagesUnread />} />
              {/* FF-28-R006, R007: the backend decides who may read; bell notices link here. */}
              <Route path="/broadcasts" element={<BroadcastSender />} />
              <Route path="/broadcasts/received" element={<BroadcastsReceived />} />
              <Route path="/broadcasts/received/:broadcastId" element={<BroadcastReceived />} />
              <Route path="/broadcast-threads/:threadId" element={<BroadcastThread />} />
              <Route path="/group-messaging" element={<Navigate to="/messaging" replace />} />
              <Route path="/owner-updates" element={<Navigate to="/review-queue" replace />} />
              {/* Handover notices sent before they linked to the horse's page (FF-46-R009). */}
              <Route path="/providers/succession-requests" element={<Navigate to="/my-horses" replace />} />
              <Route path="/providers/dormant" element={<Navigate to="/my-horses" replace />} />
              <Route path="/forms-signatures" element={permit(<FormsSignatures />, ROLE_GROUPS.documents)} />
              <Route path="/emergency-contacts" element={permit(<EmergencyContacts />, ROLE_GROUPS.communication)} />
              <Route path="/emergency-workflows" element={permit(<EmergencyWorkflows />, ROLE_GROUPS.communication)} />
              <Route path="/training-plans" element={permit(<TrainingPlans />, ROLE_GROUPS.training)} />
              <Route path="/competitions" element={permit(<Competitions />, ROLE_GROUPS.training)} />
              <Route path="/ride-gps" element={permit(<RideGps />, ROLE_GROUPS.training)} />
              <Route path="/performance-analytics" element={permit(<PerformanceAnalytics />, ROLE_GROUPS.training)} />
              <Route path="/ai-automation" element={permit(<AiAutomation />, BN17D_DIRECT_ROUTE_ROLES.aiDraftWorkflow)} />
              {/* The in-app AI assistant's chat (step 1d): the server decides who may use it, so the page shows what the
                  availability read answers, for any role. */}
              <Route path="/assistant" element={<AssistantPage />} />
              <Route path="/integrations" element={permit(<Integrations />, ROLE_GROUPS.integrations)} />
              <Route path="/mobile-readiness" element={permit(<MobileReadiness />, ROLE_GROUPS.integrations)} />
              <Route path="/advanced-reports" element={<Navigate to="/reports" replace />} />
              <Route path="/audit-log" element={permit(<AuditLog />, ROLE_GROUPS.admin)} />
              <Route path="/reports" element={permit(<Reports />, ROLE_GROUPS.admin)} />
              <Route path="/owner-portal" element={permit(<OwnerPortal />, ROLE_GROUPS.ownerPortal)} />
              <Route path="/lesson-packages" element={permit(<LessonPackages />, ROLE_GROUPS.lessonPackageBuyers)} />
              <Route path="/owner-documents" element={permit(<OwnerDocuments />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/profile" element={permit(<MyProfile />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/account" element={permit(<Account />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/account/private-drafts" element={permit(<PrivateDrafts />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              {/* #1597: a barn's owner or manager, or a trainer, fills in the emergency care clause their clients approve */}
              <Route path="/emergency-care-clause" element={permit(<EmergencyCareClause />, ["admin", "barn_owner", "barn_manager", "trainer"])} />
              <Route path="/settings" element={permit(<Settings />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/settings/your-data" element={permit(<YourData />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/settings/blocked-people" element={permit(<BlockedPeople />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/settings/screens-at-night" element={permit(<ScreensAtNight />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/rider-health" element={permit(<RiderHealth />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />
              <Route path="/settings/import" element={permit(<BulkImport />, BN17D_DIRECT_ROUTE_ROLES.inventoryWorkflow)} />
              <Route path="/settings/inbox/gmail" element={permit(<InboxGmail />, BN17D_DIRECT_ROUTE_ROLES.aiDraftWorkflow)} />
              {/* Not role-gated: the page must always mount to clear the sign-in code from the address; the API checks the role. */}
              <Route path="/settings/inbox/gmail/callback" element={<InboxGmailCallback />} />
              <Route path="/support" element={<Support />} />
              <Route path="/barn-access" element={<BarnAccess />} />
              <Route path="/horse-moves" element={permit(<HorseMoves />, ["admin", "barn_owner", "barn_manager", "trainer", "horse_owner", "parent"])} />
              <Route path="/horse-stays" element={permit(<HorseStaysList />, HORSE_STAY_ROLES)} />
              <Route path="/horse-stays/:stayId" element={permit(<HorseStayDetail />, HORSE_STAY_ROLES)} />
              <Route path="/care/group-visits" element={permit(<GroupVisitsList />, GROUP_VISIT_MANAGEMENT_ROLES)} />
              <Route path="/care/group-visits/:gid" element={permit(<GroupVisitDetail />, GROUP_VISIT_MANAGEMENT_ROLES)} />
              <Route path="/owner/group-visits" element={permit(<GroupVisitsList />, GROUP_VISIT_OWNER_ROLES)} />
              <Route path="/owner/group-visits/:gid" element={permit(<OwnerGroupVisit />, GROUP_VISIT_OWNER_ROLES)} />
              <Route path="/care/instruction-reviews" element={permit(<InstructionReviewsPage />, INSTRUCTION_REVIEW_STAFF_ROLES)} />
              <Route path="/care/help" element={permit(<CareNeedHelp />, CARE_HELP_STAFF_ROLES)} />
              <Route path="/care/instruction-reviews/horses/:horseId" element={permit(<InstructionReviewStatus />, INSTRUCTION_REVIEW_LEAD_ROLES)} />
              <Route path="/training-events/:eventId/duties" element={<TrainingEventPage><TrainingEventDutiesResults section="duties" /></TrainingEventPage>} />
              <Route path="/training-events/:eventId/results" element={<TrainingEventPage><TrainingEventDutiesResults section="results" /></TrainingEventPage>} />
              <Route path="/training-events" element={<TrainingEventPage><TrainingEventsList /></TrainingEventPage>} />
              <Route path="/training-events/:eventId" element={<TrainingEventPage><TrainingEventDetail /></TrainingEventPage>} />
              <Route path="/training-events/:eventId/transport" element={<TrainingEventPage><TrainingEventTravel section="transport" /></TrainingEventPage>} />
              <Route path="/training-events/:eventId/costs" element={<TrainingEventPage><TrainingEventTravel section="costs" /></TrainingEventPage>} />
              <Route path="/training-events/:eventId/itinerary" element={<TrainingEventPage><TrainingEventTravel section="itinerary" /></TrainingEventPage>} />
              <Route path="/add-people" element={permit(<AddPeople />, ["admin", "barn_owner", "barn_manager", "trainer"])} />
            </Route>
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </InputRecoveryProvider>
        </AuthProvider>
      </BrowserRouter>
    </div>
  );
}

export default App;
