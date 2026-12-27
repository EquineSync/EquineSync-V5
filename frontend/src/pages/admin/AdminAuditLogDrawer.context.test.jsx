// FF-43-R004 PR 4: the drawer shows a row's typed context when the server serves one (IDENTITY_FEATURES=audit_context).
import React from "react";
import { render, screen, waitFor, within } from "@testing-library/react";
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (iso) => new Date(iso) }));
import { api } from "../../lib/api";
import AdminAuditLogDrawer from "./AdminAuditLogDrawer";

const ROW = {
  admin_ref: "al_1", ts: "2026-12-27T10:00:00+00:00", action: "account.birthdate_corrected",
  actor_email: "support@example.invalid", actor_user_id: "sa-1", outcome: "success", status_code: 200,
  resource_type: "user", resource: { kind: "user", admin_ref: "kid-1" }, metadata: { old_birthdate: "2019-08-15" },
};
const TYPED = {
  operator: { user_id: "sa-1", role: "admin", platform_role: "support_admin" },
  authority: { kind: "platform_role", ref: "support_admin" },
  reason: { text: "Typed 2019 for 1979" },
  before: { resource_type: "user", fields: ["birthdate", "minor_status"], version: 3,
            resource: { kind: "user", admin_ref: "kid-1" } },
  after: { resource_type: "medication_log", fields: ["voided"] },
  correlation_id: "corr-1",
};

async function open(row) {
  api.get.mockResolvedValueOnce({ data: { row } });
  render(<AdminAuditLogDrawer auditRef="al_1" open onClose={() => {}} />);
  await waitFor(() => expect(screen.getByTestId("admin-audit-log-drawer-summary")).toBeInTheDocument());
}

afterEach(() => api.get.mockReset());

test("a row the server serves no context for shows no context section", async () => {
  await open(ROW);
  expect(screen.queryByTestId("admin-audit-log-drawer-context")).not.toBeInTheDocument();
});

test("a typed context shows who acted, what allowed it, why, the records and the request", async () => {
  await open({ ...ROW, context: TYPED });
  const section = within(screen.getByTestId("admin-audit-log-drawer-context"));
  expect(section.getByText("Context")).toBeInTheDocument();
  expect(section.getByTestId("admin-audit-context-operator")).toHaveTextContent("Operator: sa-1 · admin · support_admin");
  expect(section.getByTestId("admin-audit-context-authority")).toHaveTextContent("Authority: Platform role · support_admin");
  expect(section.getByTestId("admin-audit-context-reason")).toHaveTextContent("Reason: Typed 2019 for 1979");
  expect(section.getByTestId("admin-audit-context-before"))
    .toHaveTextContent("Before: user · kid-1 · Fields: birthdate, minor_status · Version 3");
  expect(section.getByTestId("admin-audit-context-after")).toHaveTextContent("After: medication_log · Fields: voided");
  expect(section.getByTestId("admin-audit-context-correlation")).toHaveTextContent("Correlation id: corr-1");
  expect(section.queryByTestId("admin-audit-context-invalid")).not.toBeInTheDocument();
  expect(section.queryByTestId("admin-audit-context-on-behalf-of")).not.toBeInTheDocument();
});

test("each authority kind reads by its name", async () => {
  const names = {
    barn_role: "Barn role", platform_role: "Platform role", delegation: "Delegation", guardian_link: "Guardian link",
    break_glass: "Emergency access", assist_case: "Assist case", provider_grant: "Provider grant",
    trainer_link: "Trainer link", self: "Own record",
  };
  for (const [kind, name] of Object.entries(names)) {
    api.get.mockResolvedValueOnce({ data: { row: { ...ROW, context: { authority: { kind, ref: "r-1" } } } } });
    const drawer = render(<AdminAuditLogDrawer auditRef="al_1" open onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("admin-audit-context-authority")).toBeInTheDocument());
    expect(screen.getByTestId("admin-audit-context-authority")).toHaveTextContent(`Authority: ${name} · r-1`);
    drawer.unmount();
  }
});

test("someone acted for is named beside the operator", async () => {
  await open({ ...ROW, context: { ...TYPED, operator: { ...TYPED.operator, on_behalf_of: { kind: "user", id: "kid-1" } } } });
  expect(screen.getByTestId("admin-audit-context-on-behalf-of")).toHaveTextContent("On behalf of: user · kid-1");
});

test("a context that could not be recorded says so, with the server's reason", async () => {
  await open({ ...ROW, context: { correlation_id: "corr-1" }, context_invalid: "authority: unknown kind" });
  const section = within(screen.getByTestId("admin-audit-log-drawer-context"));
  expect(section.getByTestId("admin-audit-context-invalid")).toHaveTextContent("Context not recorded: authority: unknown kind");
  expect(section.getByTestId("admin-audit-context-correlation")).toHaveTextContent("Correlation id: corr-1");
  expect(section.queryByTestId("admin-audit-context-authority")).not.toBeInTheDocument();
});
