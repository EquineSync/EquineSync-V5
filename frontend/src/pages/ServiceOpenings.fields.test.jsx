// FF-46-R003 C3: an inquiry records its contact, the dates wanted, the horse or rider and the needs, and the waiting
// queue shows them. The answers are the routes' own, recorded by backend/tests/test_service_opening_screen_contract.py,
// which also keeps the request bodies the route took; the form must build exactly those.
import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";
import routes from "./__fixtures__/service_opening_routes.json";

const { responses, sent } = routes;
const opening = responses.list.items[0];
const detailUrl = "/service-openings/" + opening.id;
const scope = { _expectedUser: "so-manager", _expectedBarn: "so-barn" };
const refused = (status, detail = "No.") => Object.assign(new Error("refused"), { response: { status, data: { detail } } });
const [fullRow, nameOnlyRow] = responses.detail.queue;
const queueNames = () => within(screen.getByLabelText("Inquiries for " + opening.label)).getAllByRole("listitem")
  .map((item) => item.firstChild.textContent);

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn() },
}));

function serve({ detail = responses.detail_empty, horses = { data: responses.horses }, riders = { data: responses.riders } } = {}) {
  api.get.mockImplementation((url) => {
    if (url === "/service-openings") return Promise.resolve({ data: responses.list });
    if (url === detailUrl) return Promise.resolve({ data: detail });
    if (url === "/horses") return horses instanceof Error ? Promise.reject(horses) : Promise.resolve(horses);
    if (url === "/riders") return riders instanceof Error ? Promise.reject(riders) : Promise.resolve(riders);
    return Promise.reject(new Error("Unexpected read " + url));
  });
}

beforeEach(() => {
  mockUser = { id: "so-manager", role: "barn_manager", barn_id: "so-barn" };
  api.get.mockReset();
  api.post.mockReset();
});

async function openForm() {
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "View inquiries for " + opening.label }));
  fireEvent.click(await screen.findByRole("button", { name: "Record Inquiry" }));
}

const type = (label, value) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

test("the form sends every field as the route took it", async () => {
  serve();
  api.post.mockResolvedValue({ data: responses.interest });
  await openForm();
  type("Contact name", sent.full.contact_name);
  type("Contact email (optional)", sent.full.contact_email);
  type("Horse (optional)", sent.full.horse_id);
  type("Rider (optional)", sent.full.rider_id);
  type("Wanted from (optional)", sent.full.desired_start);
  type("Wanted until (optional)", sent.full.desired_end);
  type("Needs (optional)", sent.full.needs);
  type("Priority", sent.full.priority);
  fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith(detailUrl + "/interests", sent.full, scope);
  expect(await screen.findByText("Inquiry recorded.")).toBeInTheDocument();
});

test("a name alone sends the name and the normal priority, and no empty field", async () => {
  serve();
  api.post.mockResolvedValue({ data: responses.interest_name_only });
  await openForm();
  type("Contact name", "  " + sent.name_only.contact_name + "  ");
  type("Needs (optional)", "   ");
  fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0][1]).toEqual(sent.name_only);
});

test("the queue shows each inquiry's contact, horse, rider, dates, priority and needs", async () => {
  serve({ detail: responses.detail });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "View inquiries for " + opening.label }));
  expect(await screen.findByText(sent.full.contact_name)).toBeInTheDocument();
  expect(screen.getByText(
    "inquiry@example.invalid · Horse: Bella · Rider: Synthetic Rider · Wanted May 1, 2030 to Aug 1, 2030 · High priority",
  )).toBeInTheDocument();
  expect(screen.getByText("Needs: " + sent.full.needs)).toBeInTheDocument();
  const nameOnly = screen.getByText(sent.name_only.contact_name).closest("li");
  expect(nameOnly.textContent).toBe(sent.name_only.contact_name);
});

test("without the horse and rider lists there is no picker and no name, and the queue still loads", async () => {
  serve({ detail: responses.detail, horses: refused(403), riders: refused(403) });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "View inquiries for " + opening.label }));
  expect(await screen.findByText(sent.full.contact_name)).toBeInTheDocument();
  expect(screen.getByText("inquiry@example.invalid · Wanted May 1, 2030 to Aug 1, 2030 · High priority")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Record Inquiry" }));
  expect(screen.queryByLabelText("Horse (optional)")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Rider (optional)")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Contact name")).toBeInTheDocument();
});

test("the dates take only the server's years, and the end can't be set before the start", async () => {
  serve();
  await openForm();
  const start = screen.getByLabelText("Wanted from (optional)");
  const end = screen.getByLabelText("Wanted until (optional)");
  for (const input of [start, end]) {
    expect(input).toHaveAttribute("min", "2000-01-01");
    expect(input).toHaveAttribute("max", "2099-12-31");
  }
  type("Wanted from (optional)", "2030-05-01");
  expect(end).toHaveAttribute("min", "2030-05-01");
  expect(end).toHaveAttribute("max", "2099-12-31");
});

test("an end before the start is stopped on the screen, and nothing is sent", async () => {
  serve();
  await openForm();
  type("Contact name", sent.name_only.contact_name);
  type("Wanted from (optional)", "2030-08-01");
  type("Wanted until (optional)", "2030-05-01");
  fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
  expect(await screen.findByText("The end date can't be before the start date.")).toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
  expect(screen.getByLabelText("Contact name")).toHaveValue(sent.name_only.contact_name);
});

test("a refusal (422) keeps the form as it was and asks to check the inquiry", async () => {
  serve();
  api.post.mockRejectedValue(refused(responses.bad_dates.status));
  await openForm();
  type("Contact name", sent.name_only.contact_name);
  type("Needs (optional)", sent.full.needs);
  fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
  expect(await screen.findByText("Check the inquiry and try again.")).toBeInTheDocument();
  expect(screen.getByLabelText("Needs (optional)")).toHaveValue(sent.full.needs);
  expect(screen.getByRole("button", { name: "Save Inquiry" })).toBeEnabled();
});

test("a saved inquiry takes its place in the queue's order: a high priority goes above a normal one recorded before it",
  async () => {
    // The queue holds the normal inquiry; the high one is saved after it. The server's answer is the recorded one,
    // given a time after the waiting row's, as a save made now would have.
    serve({ detail: { ...responses.detail, queue: [nameOnlyRow] } });
    const later = new Date(Date.parse(nameOnlyRow.created_at) + 60000).toISOString();
    api.post.mockResolvedValue({ data: { ...responses.interest, created_at: later } });
    await openForm();
    type("Contact name", sent.full.contact_name);
    type("Priority", sent.full.priority);
    fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
    expect(await screen.findByText("Inquiry recorded.")).toBeInTheDocument();
    expect(queueNames()).toEqual([sent.full.contact_name, sent.name_only.contact_name]);
  });

test("a saved normal inquiry goes after the waiting high and normal ones, not at the top", async () => {
  // The queue holds a high and a normal inquiry; a normal one saved now is recorded after both. Its id sorts before
  // theirs, so only its later time puts it last, as the server's order (priority, then time, then id) does.
  serve({ detail: responses.detail });
  const later = new Date(Date.parse(nameOnlyRow.created_at) + 60000).toISOString();
  const saved = { ...responses.interest_name_only, id: "sint_000000000000000000000000", contact_name: "Synthetic Later Inquiry",
    created_at: later };
  expect(saved.id < nameOnlyRow.id && saved.id < fullRow.id).toBe(true);
  api.post.mockResolvedValue({ data: saved });
  await openForm();
  type("Contact name", saved.contact_name);
  fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
  expect(await screen.findByText("Inquiry recorded.")).toBeInTheDocument();
  expect(queueNames()).toEqual([sent.full.contact_name, sent.name_only.contact_name, saved.contact_name]);
});

test("an inquiry with only an end date reads Wanted until that day", async () => {
  serve({ detail: { ...responses.detail, queue: [{ ...fullRow, desired_start: null }] } });
  render(<MemoryRouter><ServiceOpenings /></MemoryRouter>);
  fireEvent.click(await screen.findByRole("button", { name: "View inquiries for " + opening.label }));
  expect(await screen.findByText(
    "inquiry@example.invalid · Horse: Bella · Rider: Synthetic Rider · Wanted until Aug 1, 2030 · High priority",
  )).toBeInTheDocument();
});

// The barn has one horse and four riders: with the one horse gone its picker goes; the rider picker stays, without it.
test.each([
  ["missing_horse", "Horse (optional)", sent.full.horse_id, false,
    "That horse is no longer in this barn and has been taken off the inquiry."],
  ["missing_rider", "Rider (optional)", sent.full.rider_id, true,
    "That rider is no longer in this barn and has been taken off the inquiry."],
])("a save refused as %s keeps the form, takes that one off the inquiry and its picker, and says so",
  async (answer, label, picked, pickerStays, words) => {
    serve();
    api.post.mockRejectedValueOnce(refused(responses[answer].status, responses[answer].detail))
      .mockResolvedValueOnce({ data: responses.interest_name_only });
    await openForm();
    type("Contact name", sent.name_only.contact_name);
    type(label, picked);
    type("Needs (optional)", sent.full.needs);
    fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
    expect(await screen.findByText(words)).toBeInTheDocument();
    expect(screen.getByLabelText("Needs (optional)")).toHaveValue(sent.full.needs);
    expect(screen.getByRole("button", { name: "Save Inquiry" })).toBeEnabled();
    if (pickerStays) {
      const picker = screen.getByLabelText(label);
      expect(picker).toHaveValue("");
      expect([...picker.options].map((option) => option.value)).not.toContain(picked);
      expect(picker.options.length).toBeGreaterThan(1);
    } else {
      expect(screen.queryByLabelText(label)).not.toBeInTheDocument();
    }
    expect(screen.queryByText("This opening is unavailable.")).not.toBeInTheDocument();
    // Saving again sends the inquiry without it, and with everything else as typed.
    fireEvent.click(screen.getByRole("button", { name: "Save Inquiry" }));
    expect(await screen.findByText("Inquiry recorded.")).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledTimes(2);
    expect(api.post.mock.calls[1][1]).toEqual({ ...sent.name_only, needs: sent.full.needs });
  });
