// FF-27-R003/R005/R011 wiring: the directory's platform review is a section of the credentials page
// (/admin/portal/credentials), shown only once GET /admin/provider-directory/queue answers, whatever the
// credentials switch says.
import React from "react";
import { render, screen } from "@testing-library/react";
import AdminCredentials from "./AdminCredentials";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (d) => `date:${d}` }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "admin-1", platform_role: "platform_admin" } }) }));

const off = { response: { status: 404, data: { detail: "Not found" } } };
let credentials;
let directory;
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url) => {
    if (url === "/admin/provider-directory/queue") return directory();
    if (url === "/admin/provider-credentials") return credentials();
    return Promise.reject(off);
  });
});
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

test("the section stays away while the directory is switched off", async () => {
  credentials = () => Promise.resolve({ data: { items: [], count: 0 } });
  directory = () => Promise.reject(off);
  render(<AdminCredentials />);
  await screen.findByTestId("admin-credentials-empty");
  await settle();
  expect(screen.queryByTestId("admin-directory")).toBeNull();
});

test("the section shows once the queue answers, even while credential review is off", async () => {
  credentials = () => Promise.reject({ response: { status: 404 } });
  directory = () => Promise.resolve({ data: { items: [] } });
  render(<AdminCredentials />);
  expect(await screen.findByTestId("admin-directory-empty")).toHaveTextContent("No version is waiting for review.");
  expect(screen.getByTestId("admin-credentials-off")).toBeInTheDocument();
  expect(screen.getByTestId("admin-credentials")).toContainElement(screen.getByTestId("admin-directory"));
});
