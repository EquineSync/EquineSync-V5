import React from "react";
import { render, screen, act } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
jest.mock("../../lib/api", () => ({ api: { get: jest.fn() }, parseDate: (iso) => new Date(iso) }));
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "review", platform_role: "super_admin" }, loading: false }) }));
jest.mock("./AdminSidebar", () => () => <nav />);
jest.mock("./AdminTopbar", () => () => <header />);
import { api } from "../../lib/api";
import AdminLayout, { AuditDegradedBanner } from "./AdminLayout";
afterEach(() => { jest.useRealTimers(); jest.clearAllMocks(); });
test("reproduction: first health read failure renders no unknown or degraded indication", async () => {
 api.get.mockRejectedValue(new Error("synthetic health failure"));
 render(<MemoryRouter><AdminLayout /></MemoryRouter>);
 await act(async () => {});
 expect(api.get).toHaveBeenCalledWith("/admin/portal/health");
 expect(screen.queryByRole("alert")).toBeNull();
 expect(screen.queryByText(/audit/i)).toBeNull();
});
test("reproduction: failed refresh retains an unqualified stale failure count", async () => {
 jest.useFakeTimers();
 api.get.mockResolvedValueOnce({data:{audit:{degraded:true,failures_in_window:3,window_seconds:600,scope:"process"}}}).mockRejectedValue(new Error("synthetic health failure"));
 render(<MemoryRouter><AdminLayout /></MemoryRouter>);
 await act(async () => {});
 expect(screen.getByTestId("admin-audit-degraded-count")).toHaveTextContent("3");
 await act(async () => { jest.advanceTimersByTime(60000); });
 expect(api.get).toHaveBeenCalledTimes(2);
 expect(screen.getByRole("alert")).toHaveTextContent("3 audit writes failed in the last 10 min");
 expect(screen.queryByText(/stale|unavailable|unknown|process/i)).toBeNull();
});
test("reproduction: historical failure payload claims blanket action refusal", () => {
 render(<AuditDegradedBanner audit={{degraded:true,failures_in_window:1,window_seconds:600,scope:"process"}}/>);
 expect(screen.getByRole("alert")).toHaveTextContent("Assist reads and money, messaging and critical actions are refused until audit recovers");
});
