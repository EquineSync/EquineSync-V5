// FF-26-R004, the provider's side (routes/provider_visit_prep.py), two edges the other file leaves open:
// - a save with no answer reads the card again; if that read is refused (the session ended: 401; the plan no longer
//   covers it: the coded 403 of core/provider_entitlements.py; the switch went off: 404), the card is taken away, as a
//   refused first read leaves it away, and the old lists are not kept;
// - with messaging granted, a template with no tasks needs nobody assigned, so the horse's people are not read.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import ProviderVisitPrepCard from "./ProviderVisitPrepCard";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn() } }));
const mockContext = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));

const TEMPLATES = "/service-provider/visit-prep/templates";
const LISTS = "/service-provider/visit-prep";
const PEOPLE = "/service-provider/messages/recipients";
const HORSES = [{ id: "h1", name: "Comet" }, { id: "h2", name: "Dart" }];
const template = (over = {}) => ({ id: "pvpt1", provider_user_id: "p1", name: "Farrier visit", archived: false, created_at: "2026-12-01T09:00:00+00:00", items: [
  { key: "i1", label: "Bring him in", kind: "task" },
  { key: "i2", label: "Any lameness?", kind: "readiness" },
  { key: "i3", label: "No bute the day before", kind: "reminder" },
], ...over });
const applied = (over = {}) => ({ id: "pvpl1", template_name: "Farrier visit", horse_id: "h1", horse_name: "Comet", barn_id: "b1", day: "2026-12-14",
  status: "open", created_at: "2026-12-10T09:00:00+00:00", label: "Visit prep", professional: { user_id: "p1", name: "Dr Avery" },
  tasks: [{ key: "i1", label: "Bring him in", assignee_user_id: "o1", outcome: "not_needed", note: null, recorded_by: "o1", recorded_at: "2026-12-14T07:00:00+00:00", history: [] }],
  readiness: [{ key: "i2", label: "Any lameness?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }],
  reminders: [{ key: "i3", label: "No bute the day before" }], ...over });
const PEOPLE_H2 = [{ user_id: "o2", name: "Owen Owner", role: "horse_owner", relation: "owner" }];
const PLAN_REFUSAL = { code: "premium_required", capability: "client_notes", state: "locked", plan_code: "service_provider_free",
  message: "This is a Service Provider Premium capability." };
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: { detail } } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
const readsOf = (path) => api.get.mock.calls.filter(([url]) => url === path).length;
const show = () => render(<ProviderVisitPrepCard granted messagingGranted horses={HORSES} />);

beforeEach(() => { jest.clearAllMocks(); });

test.each([
  ["the session ended (401)", refused(401, "Session ended")],
  ["the plan no longer covers it (403)", refused(403, PLAN_REFUSAL)],
  ["the switch is off (404)", refused(404, "Not found")],
])("a template save with no answer reads the card again; when %s, the card is taken away", async (_, refusal) => {
  const answers = {
    [TEMPLATES]: [() => Promise.resolve({ data: { items: [template()], kinds: ["task", "readiness", "reminder"] } }), () => Promise.reject(refusal)],
    [LISTS]: [() => Promise.resolve({ data: { items: [applied()] } }), () => Promise.reject(refusal)],
  };
  api.get.mockImplementation((url) => (answers[url] ? answers[url].shift()() : Promise.reject(refused(404, "Not found"))));
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  show();
  const form = await screen.findByTestId("provider-visit-prep-template-form");
  fireEvent.change(within(form).getByLabelText("Template name"), { target: { value: "Dentist" } });
  fireEvent.change(within(form).getByLabelText("Item 1"), { target: { value: "Halter on" } });
  fireEvent.click(within(form).getByTestId("provider-visit-prep-template-save"));
  await waitFor(() => expect(readsOf(TEMPLATES)).toBe(2));
  await settle();
  expect(screen.queryByTestId("provider-visit-prep")).toBeNull();
  expect(screen.queryByText("No bute the day before")).toBeNull();
});

test("with messaging granted, a template with no tasks is applied without reading the horse's people", async () => {
  const quiet = template({ id: "pvpt2", name: "Questions only", items: [{ key: "i1", label: "Any lameness?", kind: "readiness" }] });
  api.get.mockImplementation((url) => {
    if (url === TEMPLATES) return Promise.resolve({ data: { items: [quiet], kinds: ["task", "readiness", "reminder"] } });
    if (url === LISTS) return Promise.resolve({ data: { items: [] } });
    if (url === PEOPLE) return Promise.resolve({ data: { horse: { id: "h2", name: "Dart", barn_id: "b1" }, recipients: PEOPLE_H2 } });
    return Promise.reject(refused(404, "Not found"));
  });
  api.post.mockResolvedValueOnce({ data: applied({ id: "pvpl8", template_name: "Questions only", horse_id: "h2", horse_name: "Dart",
    day: "2026-12-15", tasks: [], readiness: [{ key: "i1", label: "Any lameness?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }],
    reminders: [] }) });
  show();
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt2" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h2" } });
  fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-15" } });
  fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(LISTS, { template_id: "pvpt2", horse_id: "h2", day: "2026-12-15", assignments: {} }, {}));
  await settle();
  expect(readsOf(PEOPLE)).toBe(0);
});
