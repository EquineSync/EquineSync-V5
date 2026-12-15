// FF-27-R004 wiring: the trainer's home (/dashboard/trainer) and the horse owner's home (/dashboard/owner, also the
// private-workspace owner's landing page, lib/roleLanding.js resolveDashboardPath) offer "Find a provider" only once
// GET /directory/providers?limit=1 answers with a list. The real dashboards; their other cards read 404 here.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import TrainerDashboard from "./TrainerDashboard";
import OwnerDashboard from "./OwnerDashboard";
import { api } from "../../lib/api";

jest.mock("sonner", () => ({ toast: Object.assign(jest.fn(), { success: jest.fn(), error: jest.fn() }) }));
jest.mock("../../lib/api", () => ({ ...jest.requireActual("../../lib/api"), api: { get: jest.fn(), post: jest.fn(), put: jest.fn() } }));
let mockUser;
jest.mock("../../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../../components/TrustWorkflowPanel", () => () => null);
jest.mock("../../components/TrainerWorkflowPanel", () => () => null);
jest.mock("./PersonalDashboard", () => () => <div data-testid="personal-dashboard-stand-in" />);

const fail = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status, data: { detail: "Not found" } } });
const CENTER = { trainer: { id: "t1", name: "Avery Trainer" }, counts: {}, assigned_horses: [], riders: [],
  upcoming_lessons: [], recent_training: [], active_plans: [], timezone: "America/Denver" };
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
let directory;
const TRAINER = { id: "t1", role: "trainer", barn_id: "barn-1" };
const PRIVATE_OWNER = { id: "o1", role: "horse_owner", workspace: "private", plan_code: "individual_owner" };
const HOMES = [
  ["the trainer's dashboard", TRAINER, TrainerDashboard, "dashboard-trainer"],
  ["the private-workspace owner's dashboard", PRIVATE_OWNER, OwnerDashboard, "personal-dashboard-stand-in"],
];

beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation((url, config) => {
    if (url === "/directory/providers") return directory(config);
    if (url === "/trainer/operating-center") return Promise.resolve({ data: CENTER });
    return Promise.reject(fail(404));
  });
});

test.each(HOMES)("%s links to the directory once search answers, asking for one listing", async (_name, user, Home) => {
  mockUser = user;
  directory = () => Promise.resolve({ data: { items: [], next: null } });
  render(<MemoryRouter><Home /></MemoryRouter>);
  expect(await screen.findByTestId("find-provider-link")).toHaveAttribute("href", "/directory");
  expect(api.get).toHaveBeenCalledWith("/directory/providers", expect.objectContaining({ params: { limit: 1 } }));
  expect(api.get.mock.calls.filter(([url]) => url === "/directory/providers")).toHaveLength(1);
});

test.each(HOMES)("%s shows no link while the directory is switched off", async (_name, user, Home, testid) => {
  mockUser = user;
  directory = () => Promise.reject(fail(404));
  render(<MemoryRouter><Home /></MemoryRouter>);
  expect(await screen.findByTestId(testid)).toBeInTheDocument();
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/directory/providers", expect.objectContaining({ params: { limit: 1 } })));
  await settle();
  expect(screen.queryByTestId("find-provider")).toBeNull();
});
