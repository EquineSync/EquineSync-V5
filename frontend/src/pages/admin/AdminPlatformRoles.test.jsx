// FD-2026-09-20-28 PA-04 / PA-AT-05: the holders page lists email, role,
// set-at and set-by; a non-super_admin sees the refusal, not the list.
import React from "react";
import { act, render, screen } from "@testing-library/react";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() } }));

import { api } from "../../lib/api";
import AdminPlatformRoles from "./AdminPlatformRoles";

beforeEach(() => {
  api.get.mockReset();
});

test("lists the holders with set-at and set-by", async () => {
  api.get.mockResolvedValue({ data: {
    count: 1, assignment_path: "scripts/bootstrap_platform_admin.py", roles: ["super_admin"],
    items: [{ user_id: "u1", email: "founder@equine-sync.com", full_name: "Rian", platform_role: "super_admin", set_at: "2026-09-18T07:00:00Z", set_by: "(cli)" }],
  } });
  render(<AdminPlatformRoles />);
  const row = await screen.findByTestId("platform-role-u1");
  expect(row).toHaveTextContent("founder@equine-sync.com");
  expect(row).toHaveTextContent("super_admin");
  expect(row).toHaveTextContent("(cli)");
  expect(screen.getByTestId("admin-platform-roles-count")).toHaveTextContent("1 holder");
  expect(api.get).toHaveBeenCalledWith("/admin/portal/platform-roles");
});

test("a refused reader sees the reason and no list", async () => {
  let refuseRead;
  const pendingRead = new Promise((_, reject) => { refuseRead = reject; });
  api.get.mockReturnValueOnce(pendingRead);

  render(<AdminPlatformRoles />);
  expect(api.get.mock.calls).toEqual([["/admin/portal/platform-roles"]]);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.queryByTestId("admin-platform-roles-count")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();

  await act(async () => {
    refuseRead({ response: { status: 403 } });
  });

  expect(screen.queryByRole("alert")?.textContent).toBe("Your platform role does not have access to this list.");
  expect(screen.queryByTestId("admin-platform-roles-count")).toBeNull();
  expect(screen.queryByRole("table")).toBeNull();
});
