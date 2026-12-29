import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Settings from "./Settings";
import AdminSettings from "./admin/AdminSettings";
import { api } from "../lib/api";

// The tenant reset and the seed route are removed (POST /admin/tenant-reset and POST /seed answer 404), so no screen
// offers the one or reports the other.

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn(), logout: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
jest.mock("../components/DelegationCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/BarnGrantsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/ReviewDelegatesCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/TrainingProgramRunnersCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/HorseSharingCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/BarnJoinRequestsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/GuardianAuthorityPanel", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/QuietHoursCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/NotificationDeliveriesCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/PaperworkRenewalCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/NotificationPrefsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/MyQuietHoursCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/BlockedPeopleCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/RiderHealthCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/TestimonialConsentsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/PushProofCard", () => ({ __esModule: true, default: () => <div data-testid="push-proof-card" /> }));
jest.mock("../components/PhoneNotificationsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/SmsProofCard", () => ({ __esModule: true, default: () => <div data-testid="sms-proof-card" /> }));

beforeEach(() => {
  api.get.mockReset().mockResolvedValue({ data: {} });
  api.post.mockReset();
});

test("a super admin's Settings shows no reset card and neither reset button", async () => {
  mockUser = { id: "sa", barn_id: "barn", role: "admin", platform_role: "super_admin" };
  await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
  // FF-01-R008 clause 3: the platform proofs moved to the Admin Portal's Monitoring Proof page, so a barn's Settings
  // shows neither, even to a super admin.
  expect(screen.queryByTestId("sms-proof-card")).toBeNull();
  expect(screen.queryByTestId("push-proof-card")).toBeNull();
  expect(screen.getByTestId("settings-page")).toBeInTheDocument();
  expect(screen.queryByTestId("tenant-reset-onboarding")).toBeNull();
  expect(screen.queryByTestId("tenant-reset-all")).toBeNull();
  expect(screen.queryByText(/tenant-level reset|reset onboarding for all|wipe all setup/i)).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("the Admin Portal's Settings reports startup seeding and no seed route", async () => {
  mockUser = { id: "sa", role: "admin", platform_role: "super_admin" };
  api.get.mockResolvedValue({ data: {
    environment: "development", is_production: false, public_app_url_configured: true, health_probe: "/api/health",
    feature_flags: { enforce_email_verification: true, login_lockout_enabled: true, rate_limit_enabled: true, auto_seed_enabled: false },
    scheduler: { enabled: true }, billing: { stripe_configured: false, billing_mode: "test" }, email: { resend_configured: false },
    cors: { policy: "explicit", count: 1 },
    auth_policy: { login_max_attempts: 5, login_lockout_minutes: 15, login_attempt_window_minutes: 15, email_verify_ttl_hours: 24, password_reset_ttl_hours: 1 },
  } });
  await act(async () => { render(<MemoryRouter><AdminSettings /></MemoryRouter>); });
  expect(screen.getByTestId("flag-auto-seed")).toBeInTheDocument();
  expect(screen.queryByTestId("flag-seed-route")).toBeNull();
  expect(screen.queryByText(/seed route/i)).toBeNull();
});
