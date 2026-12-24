// FF-13-R001: the program editor's way in. Its route admits exactly whoever the program routes let write
// (training:write, by role or by delegation: lib/permissions.js can, kept equal to the server's table by
// backend/tests/test_frontend_capability_mirror.py), and the Programs link on Training Sessions shows only to them,
// and only once the program list answers.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import App from "../App";
import TrainingProgramsLink from "../features/trainingPrograms/TrainingProgramsLink";
import routes from "./__fixtures__/training_program_routes.json";

jest.mock("../context/AuthContext", () => ({ AuthProvider: ({ children }) => children, useAuth: jest.fn() }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"),
  api: { get: jest.fn(), post: jest.fn(), put: jest.fn(), patch: jest.fn(), delete: jest.fn() } }));
jest.mock("../components/NotificationsBell", () => () => null);
jest.mock("../components/ProfileMenu", () => () => null);
jest.mock("../components/LaunchMoment", () => () => null);

const person = (role, extra = {}) => ({ id: "person-1", role, full_name: "Synthetic person", barn_id: "barn_tp", ...extra });
const signIn = (user) => useAuth.mockReturnValue({ loading: false, user });
const refused = (status) => Object.assign(new Error("refused"), { response: { status, data: { detail: "No." } } });
const programReads = () => api.get.mock.calls.filter(([url]) => url === "/training-programs").length;

beforeEach(() => {
  sessionStorage.clear();
  api.get.mockReset().mockImplementation((url) => (url === "/training-programs"
    ? Promise.resolve({ data: routes.responses.list_empty }) : Promise.reject(new Error("offline"))));
});

describe("the /training/programs route", () => {
  test.each([
    ["a groom", person("groom")],
    ["a barn owner", person("barn_owner")],
    ["a horse owner", person("horse_owner")],
  ])("%s without training:write is refused, and the page reads nothing", async (_, user) => {
    signIn(user);
    window.history.pushState({}, "", "/training/programs");
    render(<App />);
    expect(await screen.findByTestId("forbidden-page")).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Training Programs" })).not.toBeInTheDocument();
    expect(programReads()).toBe(0);
  });

  test.each([
    ["a trainer", person("trainer")],
    ["a barn manager", person("barn_manager")],
    ["a groom holding training:write by delegation", person("groom", { delegated_capabilities: ["training:write"] })],
  ])("%s is let in", async (_, user) => {
    signIn(user);
    window.history.pushState({}, "", "/training/programs");
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Training Programs" })).toBeInTheDocument();
    await waitFor(() => expect(programReads()).toBe(1));
  });
});

describe("the Programs link", () => {
  const link = (user) => render(<MemoryRouter><TrainingProgramsLink user={user} requestConfig={{}} /></MemoryRouter>);

  test("someone without training:write sees no link, and nothing is read for it", async () => {
    link(person("barn_owner"));                       // opens Training Sessions, but may not write programs
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByTestId("training-programs-link")).not.toBeInTheDocument();
    expect(programReads()).toBe(0);
  });

  test.each([["a trainer", person("trainer")], ["a delegate", person("groom", { delegated_capabilities: ["training:write"] })]])(
    "%s sees the link once the program list answers", async (_, user) => {
      link(user);
      expect(await screen.findByTestId("training-programs-link")).toHaveAttribute("href", "/training/programs");
      expect(screen.getByRole("link", { name: "Programs" })).toBeInTheDocument();
    });

  test.each([["refuses (403)", 403], ["is off (404)", 404]])("no link when the program list %s", async (_, status) => {
    api.get.mockImplementation(() => Promise.reject(refused(status)));
    link(person("trainer"));
    await waitFor(() => expect(programReads()).toBe(1));
    expect(screen.queryByTestId("training-programs-link")).not.toBeInTheDocument();
  });
});
