import React from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import ContextualAssistantAvailability from "./ContextualAssistantAvailability";
import { ASSISTANT_AVAILABILITY, contextualAssistant } from "../lib/assistantAvailability";
import { PLATFORM_ROLES } from "../lib/permissions";

const actor = { id: "actor", barn_id: "barn-a", role: "barn_manager" };
const wrap = props => <MemoryRouter><ContextualAssistantAvailability {...props} /></MemoryRouter>;

test.each(PLATFORM_ROLES)("%s gets only unavailable Founder disclosure and an existing reports path", platform_role => {
  render(wrap({ lane: "founder_executive", user: { ...actor, platform_role } }));
  expect(screen.queryByRole("link")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Founder Executive assistant availability" }));
  expect(screen.getByText("Unavailable")).toBeInTheDocument();
  expect(screen.getByText(/cannot search across accounts or take actions/)).toBeInTheDocument();
  expect(screen.getByRole("link")).toHaveAttribute("href", "/admin/portal/reports");
});

test.each(["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"])("horse disclosure uses only the loaded horse's existing route for %s", role => {
  render(wrap({ lane: "horse_intelligence", user: { ...actor, role }, horseId: "horse-a" }));
  fireEvent.click(screen.getByRole("button"));
  expect(screen.getByText("Unavailable")).toBeInTheDocument();
  expect(screen.getByText(/cannot retrieve additional records, give a clinical assessment, or take actions/)).toBeInTheDocument();
  expect(screen.getByRole("link")).toHaveAttribute("href", "/horses/horse-a?tab=care");
});

test.each(["admin", "barn_owner", "barn_manager", "trainer", "horse_owner", "parent", "rider", "service_provider"])("barn role %s is not platform authority", role => {
  render(wrap({ lane: "founder_executive", user: { ...actor, role } }));
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

test.each(["horse_owner", "parent", "rider", "service_provider", "veterinarian", "farrier", "unknown"])("unrelated horse-route role %s gets no disclosure or manual link", role => {
  render(wrap({ lane: "horse_intelligence", user: { ...actor, role }, horseId: "horse-a" }));
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.queryByRole("link")).toBeNull();
});

test("missing actor, missing horse and unknown registry keys fail closed", () => {
  for (const lane of ["missing", "__proto__", "constructor"]) expect(contextualAssistant({ lane, user: actor, horseId: "h" })).toBeNull();
  expect(contextualAssistant({ lane: "horse_intelligence", user: actor })).toBeNull();
  expect(contextualAssistant({ lane: "horse_intelligence", user: actor, horseId: " " })).toBeNull();
  expect(contextualAssistant({ lane: "horse_intelligence", user: null, horseId: "h" })).toBeNull();
  expect(contextualAssistant({ lane: "founder_executive", user: { platform_role: "super_admin" } })).toBeNull();
});

test("unrelated AI capability flags do not activate historical assistants", () => {
  for (const lane of Object.keys(ASSISTANT_AVAILABILITY)) {
    const result = contextualAssistant({ lane, user: { ...actor, platform_role: "super_admin", capabilities: { ai: true, ai_billing_drafts: true } }, horseId: "h" });
    expect(result).toEqual(expect.objectContaining({ available: false, retrieval: false, autonomousActions: false, reason: "not_implemented" }));
  }
});

test.each(["id", "barn_id", "role", "platform_role", "horseId"])("an opened disclosure is not carried across a %s change", field => {
  const props = { lane: "horse_intelligence", user: actor, horseId: "horse-a" };
  const view = render(wrap(props)); fireEvent.click(screen.getByRole("button"));
  const next = field === "horseId" ? { ...props, horseId: "horse-b" } : { ...props, user: { ...actor, [field]: field === "role" ? "trainer" : "new-value" } };
  view.rerender(wrap(next));
  expect(screen.getByRole("button")).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("link")).toBeNull();
  fireEvent.click(screen.getByRole("button"));
  expect(screen.getByRole("link")).toHaveAttribute("href", `/horses/${next.horseId}?tab=care`);
});

test("revocation removes a previously opened platform disclosure immediately", () => {
  const view = render(wrap({ lane: "founder_executive", user: { ...actor, platform_role: "super_admin" } }));
  fireEvent.click(screen.getByRole("button"));
  view.rerender(wrap({ lane: "founder_executive", user: actor }));
  expect(screen.queryByRole("button")).toBeNull(); expect(screen.queryByRole("link")).toBeNull();
});

test("manual navigation reaches the existing reports route; availability action sends no request", () => {
  const request = jest.spyOn(XMLHttpRequest.prototype, "open").mockImplementation(() => { throw new Error("Unexpected request"); });
  render(<MemoryRouter initialEntries={["/admin/portal/dashboard"]}><Routes>
    <Route path="/admin/portal/dashboard" element={<ContextualAssistantAvailability lane="founder_executive" user={{ ...actor, platform_role: "super_admin" }} />} />
    <Route path="/admin/portal/reports" element={<h1>Existing reports</h1>} />
  </Routes></MemoryRouter>);
  fireEvent.click(screen.getByRole("button")); fireEvent.click(screen.getByRole("link"));
  expect(screen.getByRole("heading", { name: "Existing reports" })).toBeInTheDocument();
  expect(request).not.toHaveBeenCalled(); request.mockRestore();
});
