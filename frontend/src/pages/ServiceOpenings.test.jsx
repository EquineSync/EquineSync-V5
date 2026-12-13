import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";

let mockUser;
let mockActiveBarn;
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: mockUser }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  activeBarn: { get: () => mockActiveBarn },
  api: { get: jest.fn(), post: jest.fn() },
}));

function openingsPage() {
  return (
    <MemoryRouter initialEntries={["/operations/service-openings"]}>
      <Routes>
        <Route path="/operations/service-openings" element={<ServiceOpenings />} />
      </Routes>
    </MemoryRouter>
  );
}

function renderOpenings(role, permissions = {}) {
  mockUser = { id: "staff-1", role, barn_id: "barn-1", ...permissions };
  return render(openingsPage());
}

beforeEach(() => {
  mockActiveBarn = null;
  api.get.mockReset();
  api.post.mockReset();
});

test.each([
  ["barn_owner", "board", ["Board", "Training", "Lesson", "Rehab", "Other"]],
  ["trainer", "training", ["Training", "Lesson"]],
])("%s can read openings and choose the services in scope", async (role, service, choices) => {
  api.get.mockResolvedValue({
    data: {
      items: [{
        id: "sopen_1", service, label: "December opening", capacity: 2,
        starts_on: null, status: "open", places_held: 0, places_free: 2,
        queue: [], others: [],
      }],
    },
  });

  renderOpenings(role);

  expect(await screen.findByText("December opening")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith(
    "/service-openings",
    expect.objectContaining({ _expectedUser: "staff-1", _expectedBarn: "barn-1" }),
  );

  fireEvent.click(screen.getByRole("button", { name: "New opening" }));
  const select = screen.getByRole("combobox", { name: "Service" });
  const options = within(select).getAllByRole("option").filter(option => option.value);
  expect(options.map(option => option.textContent)).toEqual(choices);
  expect(api.post).not.toHaveBeenCalled();
});

test("a groom with operations write cannot load or create service openings", async () => {
  renderOpenings("groom", { delegated_capabilities: ["operations:write"] });

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "You do not have access to service openings.",
  );
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByRole("button", { name: "New opening" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a manager sees an unavailable state when the openings switch is off", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });

  renderOpenings("barn_manager");

  expect(await screen.findByText("Service openings are unavailable.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "New opening" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("a late openings response from the previous barn is ignored", async () => {
  let resolvePreviousBarn;
  const previousBarnResponse = new Promise((resolve) => {
    resolvePreviousBarn = resolve;
  });
  api.get.mockImplementation((_url, { _expectedBarn }) => {
    if (_expectedBarn === "barn-1") return previousBarnResponse;
    if (_expectedBarn === "barn-2") return Promise.resolve({
      data: {
        items: [{
          id: "sopen_b2", barn_id: "barn-2", service: "board", label: "Current barn opening",
          capacity: 2, starts_on: null, status: "open", places_held: 0, places_free: 2,
          queue: [], others: [],
        }],
      },
    });
    throw new Error("Unexpected barn scope");
  });

  const { rerender } = renderOpenings("barn_manager");
  await waitFor(() => expect(api.get).toHaveBeenCalledWith(
    "/service-openings",
    expect.objectContaining({ _expectedUser: "staff-1", _expectedBarn: "barn-1" }),
  ));

  mockActiveBarn = "barn-2";
  rerender(openingsPage());
  expect(await screen.findByText("Current barn opening")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith(
    "/service-openings",
    expect.objectContaining({ _expectedUser: "staff-1", _expectedBarn: "barn-2" }),
  );

  await act(async () => {
    resolvePreviousBarn({
      data: {
        items: [{
          id: "sopen_b1", barn_id: "barn-1", service: "board", label: "Previous barn opening",
          capacity: 1, starts_on: null, status: "open", places_held: 0, places_free: 1,
          queue: [], others: [],
        }],
      },
    });
  });

  expect(screen.queryByText("Previous barn opening")).not.toBeInTheDocument();
  expect(screen.getByText("Current barn opening")).toBeInTheDocument();
});

test("refresh after a lost create response finds the opening without another submit", async () => {
  const saved = {
    id: "sopen_new", barn_id: "barn-1", service: "board", label: "January boarding",
    capacity: 2, starts_on: null, status: "open", places_held: 0, places_free: 2,
    queue: [], others: [],
  };
  api.get.mockResolvedValueOnce({ data: { items: [] } })
    .mockResolvedValueOnce({ data: { items: [saved] } });
  api.post.mockRejectedValueOnce(new Error("Network Error"));

  renderOpenings("barn_manager");
  fireEvent.click(await screen.findByRole("button", { name: "New opening" }));
  fireEvent.change(screen.getByRole("combobox", { name: "Service" }), { target: { value: "board" } });
  fireEvent.change(screen.getByLabelText(/^Label/), { target: { value: saved.label } });
  fireEvent.change(screen.getByLabelText(/^Capacity/), { target: { value: "2" } });
  fireEvent.click(screen.getByRole("button", { name: "Create opening" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(/could not confirm.*opening/i);
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(
    "/service-openings",
    expect.objectContaining({ service: "board", label: saved.label, capacity: 2 }),
    expect.objectContaining({ _expectedUser: "staff-1", _expectedBarn: "barn-1" }),
  );
  expect(api.get).toHaveBeenCalledTimes(1);

  fireEvent.click(screen.getByRole("button", { name: /refresh/i }));

  expect(await screen.findByText(saved.label)).toBeInTheDocument();
  expect(api.get).toHaveBeenNthCalledWith(
    2,
    "/service-openings",
    expect.objectContaining({ _expectedUser: "staff-1", _expectedBarn: "barn-1" }),
  );
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.post).toHaveBeenCalledTimes(1);
});
