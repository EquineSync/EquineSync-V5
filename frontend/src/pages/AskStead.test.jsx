// The chat's own page (/assistant, AskStead.jsx): what it shows for each answer of the availability read, its
// header's controls, and Close Chat going back where the chat was opened from.
import React from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { AssistantPage, AssistantProvider } from "../components/assistant";
import { AVAILABILITY_PATH, NOT_AVAILABLE_HERE } from "../components/assistant/assistantApi";
import { CHAT_TITLE, CHOOSE_PLAN_LABEL, CLOSE_CHAT_LABEL, MOVE_TO_LEFT_LABEL } from "../components/assistant/assistantNames";
import { LOADING } from "./AskStead";

jest.mock("../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../lib/api", () => {
  const real = jest.requireActual("../lib/api");
  return {
    ...real,
    api: { get: jest.fn(), post: jest.fn() },
    activeBarn: { get: () => "barn-a" },
    sessionIdentity: { get: () => ({ userId: "u-1", barnId: "barn-a" }), credentialsCurrent: () => true },
    tokens: { getAccess: () => "synthetic-access" },
    subscribeAuthorityChanges: () => () => {},
  };
});

const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
const refused = (status, detail, headers = {}) => Object.assign(new Error(`${status}`), { response: { status, data: { detail }, headers } });

function page(result, entries = ["/assistant"]) {
  useAuth.mockReturnValue({ user: { id: "u-1", role: "barn_manager", barn_id: "barn-a" } });
  api.get.mockImplementation(async (path) => {
    if (path !== AVAILABILITY_PATH) throw new Error(`unexpected read ${path}`);
    if (result instanceof Error) throw result;
    return result;
  });
  return render(
    <MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}>
      <AssistantProvider>
        <Routes>
          <Route path="/assistant" element={<AssistantPage />} />
          <Route path="*" element={<p>Elsewhere</p>} />
        </Routes>
      </AssistantProvider>
      <Location />
    </MemoryRouter>,
  );
}

beforeEach(() => jest.clearAllMocks());

test("while the read is out, the page says it is checking", async () => {
  api.get.mockReturnValue(new Promise(() => {}));
  useAuth.mockReturnValue({ user: { id: "u-1", role: "barn_manager", barn_id: "barn-a" } });
  render(<MemoryRouter initialEntries={["/assistant"]}><AssistantProvider><AssistantPage /></AssistantProvider></MemoryRouter>);
  expect(screen.getByText(LOADING)).toHaveAttribute("role", "status");
  expect(screen.queryByText(NOT_AVAILABLE_HERE)).toBeNull();
});

test("an account that may ask gets the chat under its title, with the move control", async () => {
  page({ data: { may_ask: true, questions_left_today: 30, resets_at: "2026-12-21T05:00:00Z",
    permission: { given: true, version: "2026-12-21", notice: ["The notice."] } } });
  expect(await screen.findByTestId("assistant-chat")).toBeInTheDocument();
  expect(screen.getByRole("heading", { level: 1, name: CHAT_TITLE })).toBeInTheDocument();
  expect(screen.getByRole("region", { name: CHAT_TITLE })).toBe(screen.getByTestId("assistant-page"));
  expect(screen.getByRole("button", { name: MOVE_TO_LEFT_LABEL })).toBeInTheDocument();
});

test("a person in their own workspace with no plan gets the server's words and the plan page", async () => {
  page(refused(403, "Choose a plan to use the AI assistant.", { "x-refusal-code": "unpaid_workspace" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Choose a plan to use the AI assistant.");
  expect(screen.getByRole("link", { name: CHOOSE_PLAN_LABEL })).toHaveAttribute("href", "/billing/subscription");
  expect(screen.queryByTestId("assistant-chat")).toBeNull();
});

test("a barn member whose barn never paid gets the words with no link", async () => {
  page(refused(403, "Ask the account owner to choose a plan.", { "x-refusal-code": "unpaid_barn" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Ask the account owner to choose a plan.");
  expect(screen.queryByRole("link")).toBeNull();
});

test("with the assistant off, the page says it is not on this account", async () => {
  page(refused(404, "Not Found"));
  await act(async () => {});
  expect(screen.getByTestId("assistant-page-notice")).toHaveTextContent(NOT_AVAILABLE_HERE);
  expect(screen.queryByRole("alert")).toBeNull();
});

test("Close Chat goes back to where the chat was opened, or to the dashboard from a link alone", async () => {
  const yes = { data: { may_ask: true, questions_left_today: 30, resets_at: "2026-12-21T05:00:00Z",
    permission: { given: true, version: "2026-12-21", notice: ["The notice."] } } };
  const view = page(yes, ["/horses", "/assistant"]);
  fireEvent.click(await screen.findByRole("button", { name: CLOSE_CHAT_LABEL }));
  expect(screen.getByTestId("location")).toHaveTextContent("/horses");
  view.unmount();
  page(yes, ["/assistant"]);
  fireEvent.click(await screen.findByRole("button", { name: CLOSE_CHAT_LABEL }));
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard");
});
