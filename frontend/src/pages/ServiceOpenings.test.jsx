import React from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";

let mockUser;
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: mockUser }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  activeBarn: { get: () => null },
  api: { get: jest.fn(), post: jest.fn() },
}));

function renderOpenings(role, permissions = {}) {
  mockUser = { id: "staff-1", role, barn_id: "barn-1", ...permissions };
  return render(
    <MemoryRouter initialEntries={["/operations/service-openings"]}>
      <Routes>
        <Route path="/operations/service-openings" element={<ServiceOpenings />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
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
