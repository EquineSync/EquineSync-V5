import React from "react";
import { render, screen } from "@testing-library/react";
import AdminMonitoringProof from "./AdminMonitoringProof";

// FF-01-R008 clause 3: the SMS and push proofs moved here from a barn's Settings, so they sit under the Admin Portal's
// own header. They show to the platform roles their routes allow (super_admin and platform_admin), and to no other
// platform role; the Sentry proof above them is unchanged.

let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../components/SmsProofCard", () => ({ __esModule: true, default: () => <div data-testid="sms-proof-card" /> }));
jest.mock("../../components/PushProofCard", () => ({ __esModule: true, default: () => <div data-testid="push-proof-card" /> }));

const show = (platformRole) => {
  mockUser = { id: `u-${platformRole}`, role: "horse_owner", barn_id: "barn-1", platform_role: platformRole };
  return render(<AdminMonitoringProof />);
};

test.each(["super_admin", "platform_admin"])("a %s sees both phone proofs under the portal's Monitoring header", (role) => {
  show(role);
  expect(screen.getByText("Admin Portal · Monitoring")).toBeInTheDocument();
  const proofs = screen.getByTestId("admin-phone-proofs");
  expect(proofs).toContainElement(screen.getByTestId("sms-proof-card"));
  expect(proofs).toContainElement(screen.getByTestId("push-proof-card"));
  expect(screen.getByTestId("monitoring-proof-send")).toBeInTheDocument();   // the Sentry proof is still the page's first part
});

test.each(["support_admin", "billing_admin", "read_only_auditor", undefined])(
  "a platform role the proof routes refuse (%s) sees neither proof, and the Sentry proof stays",
  (role) => {
    show(role);
    expect(screen.queryByTestId("admin-phone-proofs")).toBeNull();
    expect(screen.queryByTestId("sms-proof-card")).toBeNull();
    expect(screen.queryByTestId("push-proof-card")).toBeNull();
    expect(screen.getByTestId("monitoring-proof-send")).toBeInTheDocument();
  },
);

test("a barn admin role is not a platform role, so a barn admin sees neither proof here", () => {
  mockUser = { id: "barn-admin", role: "admin", barn_id: "barn-1" };
  render(<AdminMonitoringProof />);
  expect(screen.queryByTestId("sms-proof-card")).toBeNull();
  expect(screen.queryByTestId("push-proof-card")).toBeNull();
});
