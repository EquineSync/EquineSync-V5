// FF-46-R003 C3: an inquiry records its contact, the dates wanted, the horse or rider and the needs, and the waiting
// queue shows them. The answers are the routes' own, recorded by backend/tests/test_service_opening_screen_contract.py,
// which also keeps the request bodies the route took; the form must build exactly those.
import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";
import routes from "./__fixtures__/service_opening_routes.json";

const { responses, sent } = routes;
const opening = responses.list.items[0];
const detailUrl = "/service-openings/" + opening.id;
const scope = { _expectedUser: "so-manager", _expectedBarn: "so-barn" };
const refused = (status) => Object.assign(new Error("refused"), { response: { status, data: { detail: "No." } } });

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
  fireEvent.click(await screen.findByRole("button", { name: "Record inquiry" }));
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
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledWith(detailUrl + "/interests", sent.full, scope);
  expect(await screen.findByText("Inquiry recorded.")).toBeInTheDocument();
});

test("a name alone sends the name and the normal priority, as an older copy of the form did", async () => {
  serve();
  api.post.mockResolvedValue({ data: responses.interest_name_only });
  await openForm();
  type("Contact name", "  " + sent.name_only.contact_name + "  ");
  type("Needs (optional)", "   ");
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));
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
  fireEvent.click(screen.getByRole("button", { name: "Record inquiry" }));
  expect(screen.queryByLabelText("Horse (optional)")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Rider (optional)")).not.toBeInTheDocument();
  expect(screen.getByLabelText("Contact name")).toBeInTheDocument();
});

test("an end before the start is stopped on the screen, and nothing is sent", async () => {
  serve();
  await openForm();
  type("Contact name", sent.name_only.contact_name);
  type("Wanted from (optional)", "2030-08-01");
  type("Wanted until (optional)", "2030-05-01");
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));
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
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));
  expect(await screen.findByText("Check the inquiry and try again.")).toBeInTheDocument();
  expect(screen.getByLabelText("Needs (optional)")).toHaveValue(sent.full.needs);
  expect(screen.getByRole("button", { name: "Save inquiry" })).toBeEnabled();
});
