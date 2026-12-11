// FF-26-R004, the provider's side: templates and applied visit prep (routes/provider_visit_prep.py).
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { toast } from "sonner";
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
const PEOPLE_H1 = [
  { user_id: "o1", name: "Olive Owner", role: "horse_owner", relation: "owner" },
  { user_id: "g1", name: "Gail Guardian", role: "horse_owner", relation: "guardian_of_owner" },
  { user_id: "m1", name: "Mo Manager", role: "barn_manager", relation: "barn_staff" },
];
// With no words of its own, a status carries the body the server (or the gateway in front of it) sends with it.
const BODY = { 401: { detail: "Session ended" }, 403: { detail: "Service provider account required" }, 404: { detail: "Not found" },
  500: "Internal Server Error", 502: "<html><body><h1>502 Bad Gateway</h1></body></html>" };
const refused = (status, detail) => Object.assign(new Error(`status ${status}`), { response: { status, data: detail === undefined ? BODY[status] : { detail } } });
// The people answer names the horse it is for (routes/provider_messaging.py recipients).
const scoped = (config, recipients) => ({ data: { horse: { ...HORSES.find((h) => h.id === config?.params?.horse_id), barn_id: "b1" }, recipients } });
const settle = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });

function serve({ templates = [template()], lists = [applied()], people = PEOPLE_H1 } = {}) {
  api.get.mockImplementation((url, config) => {
    if (url === TEMPLATES) return Promise.resolve({ data: { items: templates, kinds: ["task", "readiness", "reminder"] } });
    if (url === LISTS) return Promise.resolve({ data: { items: lists } });
    if (url === PEOPLE) return typeof people === "function" ? people(config) : Promise.resolve(scoped(config, people));
    return Promise.reject(refused(404));
  });
}
const peopleReads = () => api.get.mock.calls.filter(([url]) => url === PEOPLE);
const show = (props = {}) => render(<ProviderVisitPrepCard granted messagingGranted horses={HORSES} {...props} />);

beforeEach(() => { jest.clearAllMocks(); });

describe("where the plan or the switch leaves it off, nothing new shows", () => {
  test("without the client notes capability nothing is asked for", async () => {
    serve();
    const { container } = show({ granted: false });
    await settle();
    expect(api.get).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });

  test.each([
    ["a 404 (the switch is off)", () => Promise.reject(refused(404))],
    ["a refusal", () => Promise.reject(refused(403))],
    ["a server error", () => Promise.reject(refused(500))],
    ["a lost connection", () => Promise.reject(new Error("Network Error"))],
    ["an answer that is not a list", () => Promise.resolve({ data: {} })],
  ])("%s on the first read shows nothing", async (_, answer) => {
    api.get.mockImplementation(answer);
    const { container } = show();
    await waitFor(() => expect(api.get).toHaveBeenCalledWith(TEMPLATES, {}));
    await settle();
    expect(container).toBeEmptyDOMElement();
  });
});

test("the card says who sees a list and that nothing is notified; applied lists say where each item stands", async () => {
  serve();
  show();
  const card = await screen.findByTestId("provider-visit-prep");
  expect(card).toHaveTextContent("a list shows on the horse for its owner, an active leasee (who only reads it), its trainer and barn staff with health access");
  expect(card).toHaveTextContent("your questions are answered by the horse's owner or trainer or the barn's admin and managers, never by a minor.");
  expect(card).toHaveTextContent("Nobody is notified, and it never changes the barn's care tasks.");
  const row = within(card).getByTestId("provider-visit-prep-list-pvpl1");
  expect(row).toHaveTextContent("Comet · for");
  expect(within(row).getByTestId("provider-visit-prep-item-pvpl1-i1")).toHaveTextContent("Bring him in · Task · Not needed, recorded");
  expect(within(row).getByTestId("provider-visit-prep-item-pvpl1-i2")).toHaveTextContent("Any lameness? · Question · Not answered yet");
  expect(within(row).getByTestId("provider-visit-prep-item-pvpl1-i3")).toHaveTextContent("No bute the day before · Reminder");
  expect(peopleReads()).toHaveLength(0);
});

test("with no templates the card offers only a new one", async () => {
  serve({ templates: [], lists: [] });
  show();
  expect(await screen.findByTestId("provider-visit-prep-no-templates")).toHaveTextContent("Save a template to apply it to a horse.");
  expect(screen.getByTestId("provider-visit-prep-none")).toHaveTextContent("No visit prep applied yet.");
  expect(screen.queryByTestId("provider-visit-prep-apply-form")).toBeNull();
});

test("a template is saved with its items and can then be applied", async () => {
  serve({ templates: [], lists: [] });
  api.post.mockResolvedValueOnce({ data: template({ id: "pvpt9", name: "Dentist", items: [
    { key: "i1", label: "Halter on", kind: "task" }, { key: "i2", label: "Sedation planned?", kind: "readiness" }] }) });
  show();
  const form = await screen.findByTestId("provider-visit-prep-template-form");
  const save = within(form).getByTestId("provider-visit-prep-template-save");
  expect(save).toBeDisabled();
  fireEvent.change(within(form).getByLabelText("Template name"), { target: { value: " Dentist " } });
  fireEvent.change(within(form).getByLabelText("Item 1"), { target: { value: " Halter on " } });
  fireEvent.click(within(form).getByRole("button", { name: "Add an item" }));
  expect(within(form).getAllByRole("button", { name: /^Remove item \d+$/ }).map((button) => button.getAttribute("aria-label")))
    .toEqual(["Remove item 1", "Remove item 2"]);   // each says which item it removes
  expect(save).toBeDisabled();   // every item needs words
  fireEvent.change(within(form).getByLabelText("Item 2"), { target: { value: "Sedation planned?" } });
  fireEvent.change(within(within(form).getByTestId("provider-visit-prep-template-item-1")).getByLabelText("Kind of item"), { target: { value: "readiness" } });
  fireEvent.click(save);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(TEMPLATES,
    { name: "Dentist", items: [{ label: "Halter on", kind: "task" }, { label: "Sedation planned?", kind: "readiness" }] }, {}));
  expect(await screen.findByRole("option", { name: "Dentist" })).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith("Template saved.");
  expect(within(form).getByLabelText("Template name")).toHaveValue("");
});

test("a template with tasks is applied with a person for each task, chosen from those messaging lists, guardians left out", async () => {
  serve({ lists: [] });
  api.post.mockResolvedValueOnce({ data: applied({ id: "pvpl9", tasks: [{ ...applied().tasks[0], outcome: null, recorded_by: null, recorded_at: null }] }) });
  show();
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  const add = within(form).getByTestId("provider-visit-prep-apply");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
  expect(peopleReads()).toHaveLength(0);   // no horse yet
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(PEOPLE, { params: { horse_id: "h1" } }));
  const who = await within(form).findByTestId("provider-visit-prep-assign-i1");
  expect(within(who).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose a person", "Olive Owner (owner)", "Mo Manager (barn staff)"]);
  fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-14" } });
  expect(add).toBeDisabled();   // the task has nobody yet
  fireEvent.change(who, { target: { value: "o1" } });
  expect(add).toBeEnabled();
  fireEvent.click(add);
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(LISTS,
    { template_id: "pvpt1", horse_id: "h1", day: "2026-12-14", assignments: { i1: "o1" } }, {}));
  expect(await screen.findByTestId("provider-visit-prep-list-pvpl9")).toBeInTheDocument();
  expect(toast.success).toHaveBeenCalledWith("Visit prep added for Comet.");
  expect(peopleReads()).toHaveLength(1);
});

// With the minor-sender rule off (the default; one switch for the whole deployment) the people answer lists a minor owner like anyone else, with
// nothing to say they are a minor (core/provider_messaging.recipients_for_horse), and the server refuses a task
// assigned to one (core/provider_visit_prep.py).
test("with the minor-sender rule off a minor owner is listed; assigning them a task is refused in the server's words and nothing is lost or saved", async () => {
  serve({ lists: [], people: [
    { user_id: "o7", name: "Robin Rider", role: "horse_owner", relation: "owner" },
    { user_id: "m1", name: "Mo Manager", role: "barn_manager", relation: "barn_staff" },
  ] });
  api.post.mockRejectedValueOnce(refused(422, "Visit prep tasks are not assigned to a minor."));
  show();
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  const who = await within(form).findByTestId("provider-visit-prep-assign-i1");
  expect(within(who).getAllByRole("option").map((o) => o.textContent)).toEqual(["Choose a person", "Robin Rider (owner)", "Mo Manager (barn staff)"]);
  fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-14" } });
  fireEvent.change(who, { target: { value: "o7" } });
  fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
  expect((await within(form).findByTestId("provider-visit-prep-apply-error")).textContent).toBe("Visit prep tasks are not assigned to a minor.");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(LISTS, { template_id: "pvpt1", horse_id: "h1", day: "2026-12-14", assignments: { i1: "o7" } }, {});
  expect(within(form).getByLabelText("Template")).toHaveValue("pvpt1");   // what was chosen stays
  expect(within(form).getByLabelText("Horse")).toHaveValue("h1");
  expect(within(form).getByLabelText("Day of the visit")).toHaveValue("2026-12-14");
  expect(within(form).getByTestId("provider-visit-prep-assign-i1")).toHaveValue("o7");
  expect(screen.getByTestId("provider-visit-prep-none")).toHaveTextContent("No visit prep applied yet.");   // nothing was added
  expect(toast.success).not.toHaveBeenCalled();
  fireEvent.change(within(form).getByTestId("provider-visit-prep-assign-i1"), { target: { value: "m1" } });   // another person can be chosen
  expect(within(form).getByTestId("provider-visit-prep-apply")).toBeEnabled();
});

test("without the messaging capability a template with tasks cannot be applied, and nobody is looked up", async () => {
  serve();
  show({ messagingGranted: false });
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-14" } });
  expect(within(form).getByTestId("provider-visit-prep-no-messaging")).toHaveTextContent("your plan does not include now, so it cannot be applied here.");
  expect(within(form).getByTestId("provider-visit-prep-apply")).toBeDisabled();
  await settle();
  expect(peopleReads()).toHaveLength(0);
});

test("a template with no tasks is applied without looking anybody up", async () => {
  const quiet = template({ id: "pvpt2", name: "Questions only", items: [{ key: "i1", label: "Any lameness?", kind: "readiness" }] });
  serve({ templates: [quiet], lists: [] });
  api.post.mockResolvedValueOnce({ data: applied({ id: "pvpl8", template_name: "Questions only", horse_id: "h2", horse_name: "Dart", day: "2026-12-15",
    tasks: [], readiness: [{ key: "i1", label: "Any lameness?", answer: null, note: null, recorded_by: null, recorded_at: null, history: [] }], reminders: [] }) });
  show({ messagingGranted: false });
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt2" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h2" } });
  fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-15" } });
  fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
  await waitFor(() => expect(api.post).toHaveBeenCalledWith(LISTS, { template_id: "pvpt2", horse_id: "h2", day: "2026-12-15", assignments: {} }, {}));
  expect(peopleReads()).toHaveLength(0);
});

test("when the people cannot be read the form says so and can ask again", async () => {
  let fail = true;
  serve({ people: (config) => (fail ? Promise.reject(refused(502)) : Promise.resolve(scoped(config, PEOPLE_H1))) });
  show();
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  const failed = await within(form).findByTestId("provider-visit-prep-people-failed");
  fail = false;
  fireEvent.click(within(failed).getByRole("button", { name: "Try again" }));
  expect(await within(form).findByTestId("provider-visit-prep-assign-i1")).toBeInTheDocument();
  expect(peopleReads()).toHaveLength(2);
});

test("a horse nobody can be assigned on says so", async () => {
  serve({ people: [{ user_id: "g1", name: "Gail Guardian", role: "horse_owner", relation: "guardian_of_owner" }] });
  show();
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  expect(await within(form).findByTestId("provider-visit-prep-nobody"))
    .toHaveTextContent("Nobody connected to this horse can be assigned a task, so this template cannot be applied to it.");
});

describe("what a server error says about whether the save landed", () => {
  const SAID = "An error came back, so this may have been saved. Check whether it was before saving again.";
  const templateReads = () => api.get.mock.calls.filter(([url]) => url === TEMPLATES).length;

  test("a template save that gets the server's own 500 says it may have been saved, keeps what was typed, and reads the card again", async () => {
    serve({ templates: [], lists: [] });
    api.post.mockRejectedValueOnce(refused(500));
    show();
    const form = await screen.findByTestId("provider-visit-prep-template-form");
    fireEvent.change(within(form).getByLabelText("Template name"), { target: { value: "Dentist" } });
    fireEvent.change(within(form).getByLabelText("Item 1"), { target: { value: "Halter on" } });
    const before = templateReads();
    fireEvent.click(within(form).getByTestId("provider-visit-prep-template-save"));
    await waitFor(() => expect(within(form).getByTestId("provider-visit-prep-template-error").textContent).toBe(SAID));
    await waitFor(() => expect(templateReads()).toBe(before + 1));
    expect(within(form).getByLabelText("Template name")).toHaveValue("Dentist");
    expect(toast.success).not.toHaveBeenCalled();
  });

  test("an apply that gets a gateway's page says it may have been saved, and reads the card again", async () => {
    serve({ templates: [template({ items: [{ key: "i1", label: "Any lameness?", kind: "readiness" }] })], lists: [] });
    api.post.mockRejectedValueOnce(refused(502));
    show();
    const form = await screen.findByTestId("provider-visit-prep-apply-form");
    fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
    fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
    fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-01" } });
    const before = templateReads();
    fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
    await waitFor(() => expect(within(form).getByTestId("provider-visit-prep-apply-error").textContent).toBe(SAID));
    await waitFor(() => expect(templateReads()).toBe(before + 1));
    expect(toast.success).not.toHaveBeenCalled();
  });

  // The apply route answers 503 with these words when the barns of the horses the provider is granted cannot be read
  // (core/provider_access.provider_grants, reached through recipients_for_horse), which is before anything is written.
  test("an apply that gets a 503 saying provider access is unavailable shows those words, and the card is not read again", async () => {
    const words = "Provider access is temporarily unavailable";
    serve({ templates: [template({ items: [{ key: "i1", label: "Any lameness?", kind: "readiness" }] })], lists: [] });
    api.post.mockRejectedValueOnce(refused(503, words));
    show();
    const form = await screen.findByTestId("provider-visit-prep-apply-form");
    fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
    fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
    fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-01" } });
    const before = templateReads();
    fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
    await waitFor(() => expect(within(form).getByTestId("provider-visit-prep-apply-error").textContent).toBe(words));
    await settle();
    expect(templateReads()).toBe(before);
  });
});

test("a refused apply shows the server's words; one with no answer reads the card again", async () => {
  serve({ templates: [template({ items: [{ key: "i1", label: "Any lameness?", kind: "readiness" }] })], lists: [] });
  api.post.mockRejectedValueOnce(refused(404, "Template not found")).mockRejectedValueOnce(new Error("Network Error"));
  show();
  const form = await screen.findByTestId("provider-visit-prep-apply-form");
  fireEvent.change(within(form).getByLabelText("Template"), { target: { value: "pvpt1" } });
  fireEvent.change(within(form).getByLabelText("Horse"), { target: { value: "h1" } });
  fireEvent.change(within(form).getByLabelText("Day of the visit"), { target: { value: "2026-12-01" } });
  fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
  expect(await within(form).findByTestId("provider-visit-prep-apply-error")).toHaveTextContent("Template not found");
  const reads = api.get.mock.calls.filter(([url]) => url === TEMPLATES).length;
  fireEvent.click(within(form).getByTestId("provider-visit-prep-apply"));
  await waitFor(() => expect(within(form).getByTestId("provider-visit-prep-apply-error").textContent)
    .toBe("No answer came back, so this may have been saved. Check whether it was before saving again."));
  await waitFor(() => expect(api.get.mock.calls.filter(([url]) => url === TEMPLATES)).toHaveLength(reads + 1));
});
