// The assistant in the shell (AssistantDock.jsx, through index.js as the shell uses it): the button shows only on the
// server's yes; on a desktop it opens the side panel beside the page, on a phone the chat's page; the panel's header
// moves the button without a drag; Close Chat and Escape hand focus back; a screen that never shows the button
// closes the panel; a chat that throws leaves the page and the panel's header working; and nothing is read for a
// session that is not confirmed or an owner who must pay first.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { api, subscribeAuthorityChanges } from "../../lib/api";
import useWriteQueueStatus from "../../hooks/useWriteQueueStatus";
import { AssistantDock, AssistantProvider } from "./index";
import { AVAILABILITY_PATH } from "./assistantApi";
import * as conversation from "./conversation";
import {
  CHAT_PROBLEM, CHAT_TITLE, CLOSE_CHAT_LABEL, MOVED_TO_LEFT, MOVE_TO_LEFT_LABEL, MOVE_TO_RIGHT_LABEL, OPEN_CHAT_LABEL,
  TRY_AGAIN_LABEL,
} from "./assistantNames";

let mockBarn = "barn-a";
let mockCurrent = true;
jest.mock("../../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../../hooks/useWriteQueueStatus", () => ({ __esModule: true, default: jest.fn() }));
jest.mock("../../lib/api", () => {
  const real = jest.requireActual("../../lib/api");
  return {
    ...real,
    api: { get: jest.fn(), post: jest.fn() },
    activeBarn: { get: () => mockBarn },
    sessionIdentity: { get: () => ({ userId: "u-1", barnId: "barn-a" }), credentialsCurrent: () => mockCurrent },
    tokens: { getAccess: () => "synthetic-access" },
    subscribeAuthorityChanges: jest.fn(() => () => {}),
  };
});

const Location = () => <output data-testid="location">{useLocation().pathname}</output>;
let go;
const Navigator = () => { go = useNavigate(); return null; };

const tree = (desktop, route = "/dashboard") => (
  <MemoryRouter initialEntries={[route]}>
    <AssistantProvider>
      <main><button type="button">On the page</button></main>
      <AssistantDock desktop={desktop} />
    </AssistantProvider>
    <Location />
    <Navigator />
  </MemoryRouter>
);

function shell({ desktop = true, route = "/dashboard", user = { id: "u-1", role: "barn_manager", barn_id: "barn-a" } } = {}) {
  useAuth.mockReturnValue({ user });
  return render(tree(desktop, route));
}

const answers = (result) => api.get.mockImplementation(async (path) => {
  if (path !== AVAILABILITY_PATH) throw new Error(`unexpected read ${path}`);
  if (result instanceof Error) throw result;
  return result;
});
const yes = { data: { may_ask: true, questions_left_today: 30, resets_at: "2026-12-21T05:00:00Z",
  permission: { given: true, version: "2026-12-21", notice: ["The notice."] } } };
const refused = (status, detail, headers = {}) => Object.assign(new Error(`${status}`), { response: { status, data: { detail }, headers } });
const settle = () => act(async () => {});

beforeEach(() => {
  jest.clearAllMocks();
  mockBarn = "barn-a";
  mockCurrent = true;
  useWriteQueueStatus.mockReturnValue({ unsent: 0, failed: 0, held: 0 });
});

test("the button shows when the server says the account may use the assistant, even with the day used up", async () => {
  answers(yes);
  const view = shell();
  expect(await screen.findByRole("button", { name: OPEN_CHAT_LABEL })).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  view.unmount();
  answers({ data: { may_ask: false, questions_left_today: 0, resets_at: "2026-12-21T05:00:00Z",
    permission: { given: true, version: "2026-12-21", notice: ["The notice."] } } });
  shell();
  expect(await screen.findByRole("button", { name: OPEN_CHAT_LABEL })).toBeInTheDocument();
});

test.each([
  ["the assistant switched off", refused(404, "Not Found")],
  ["an account it is not on", refused(403, "The AI assistant isn't available on this account.")],
  ["a barn that never paid", refused(403, "Ask the account owner to choose a plan.", { "x-refusal-code": "unpaid_barn" })],
  ["a workspace with no plan", refused(403, "Choose a plan to use the AI assistant.", { "x-refusal-code": "unpaid_workspace" })],
  ["no key set up", refused(503, "The AI assistant isn't set up yet.")],
  ["no connection", new Error("Network Error")],
  ["a 200 without the server's answer", { data: [] }],
])("no button for %s", async (_, result) => {
  answers(result);
  shell();
  await settle();
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.queryByTestId("chat-button")).toBeNull();
});

test("nothing is read for an owner who must pay first, or a session whose credentials are not the confirmed ones", async () => {
  answers(yes);
  const view = shell({ user: { id: "u-1", role: "barn_owner", barn_id: "barn-a", payment_required: true } });
  await settle();
  view.unmount();
  mockCurrent = false;
  shell();
  await settle();
  expect(api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId("chat-button")).toBeNull();
});

test("on a desktop the button opens the side panel beside the page, which stays usable", async () => {
  answers(yes);
  shell({ desktop: true });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  const panel = screen.getByTestId("assistant-panel");
  expect(panel.tagName).toBe("ASIDE");
  expect(screen.getByRole("complementary", { name: CHAT_TITLE })).toBe(panel);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByTestId("chat-button")).toBeNull();
  expect(screen.getByRole("button", { name: "On the page" })).toBeEnabled();
  expect(screen.getByTestId("location")).toHaveTextContent("/dashboard");
  await waitFor(() => expect(screen.getByTestId("assistant-question")).toHaveFocus());
});

test("the chat takes the focus when it opens, though pressing the button moved none", async () => {
  answers(yes);
  shell({ desktop: true });
  const button = await screen.findByRole("button", { name: OPEN_CHAT_LABEL });
  act(() => { screen.getByRole("button", { name: "On the page" }).focus(); });
  fireEvent.click(button);   // a press that moves no focus of its own
  expect(screen.getByTestId("assistant-question")).toHaveFocus();
});

test("on a phone the button opens the chat's own page", async () => {
  answers(yes);
  shell({ desktop: false });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  expect(screen.getByTestId("location")).toHaveTextContent("/assistant");
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  // The chat's page never shows the button.
  expect(screen.queryByTestId("chat-button")).toBeNull();
});

test("the open chat's header moves the button to the other side, without a drag, and says so", async () => {
  answers(yes);
  shell({ desktop: true });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  fireEvent.click(screen.getByRole("button", { name: MOVE_TO_LEFT_LABEL }));
  expect(screen.getByTestId("chat-button-moved")).toHaveTextContent(MOVED_TO_LEFT);
  expect(screen.getByRole("button", { name: MOVE_TO_RIGHT_LABEL })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: CLOSE_CHAT_LABEL }));
  expect(screen.getByTestId("chat-button")).toHaveAttribute("data-side", "left");
});

test("Close Chat and Escape close the panel and its conversation, and focus goes back to the button", async () => {
  answers(yes);
  shell({ desktop: true });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "When is Daisy fed?" } });
  fireEvent.click(screen.getByRole("button", { name: CLOSE_CHAT_LABEL }));
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  expect(screen.getByTestId("chat-button")).toHaveFocus();

  fireEvent.click(screen.getByTestId("chat-button"));
  expect(screen.getByTestId("assistant-question")).toHaveValue("");
  fireEvent.keyDown(screen.getByTestId("assistant-question"), { key: "Escape" });
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  expect(screen.getByTestId("chat-button")).toHaveFocus();
});

test("a chat that throws while drawing an answer says so in the panel, and the page and Close Chat still work", async () => {
  answers(yes);
  api.post.mockResolvedValue({ data: { answer: "Daisy eats at seven.", sources: [] } });
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  const drawn = jest.spyOn(conversation, "sourceLinks").mockImplementation(() => { throw new Error("an answer the chat cannot draw"); });
  try {
    shell({ desktop: true });
    fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
    fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "When is Daisy fed?" } });
    await act(async () => { fireEvent.click(screen.getByTestId("assistant-ask")); });
    expect(screen.getByRole("alert")).toHaveTextContent(CHAT_PROBLEM);
    expect(screen.getByRole("button", { name: TRY_AGAIN_LABEL })).toHaveFocus();   // the question box had it
    expect(screen.queryByTestId("assistant-chat")).toBeNull();
    expect(screen.getByRole("button", { name: "On the page" })).toBeEnabled();
    expect(logged.mock.calls.some(([first]) => first === "The chat could not be shown")).toBe(true);
    // Try Again starts a new chat: nothing of the one that failed is in it.
    fireEvent.click(screen.getByRole("button", { name: TRY_AGAIN_LABEL }));
    expect(screen.queryByTestId("assistant-problem")).toBeNull();
    expect(screen.getByTestId("assistant-question")).toHaveValue("");
    expect(screen.queryByTestId("assistant-turn-user")).toBeNull();
    expect(screen.getByTestId("assistant-question")).toHaveFocus();
    // The header is outside the guard, so a chat that failed can be closed.
    fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "When is Daisy fed?" } });
    await act(async () => { fireEvent.click(screen.getByTestId("assistant-ask")); });
    expect(screen.getByTestId("assistant-problem")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: CLOSE_CHAT_LABEL }));
    expect(screen.queryByTestId("assistant-panel")).toBeNull();
    expect(screen.getByTestId("chat-button")).toHaveFocus();
    // So does Escape, from where the failure left the person.
    fireEvent.click(screen.getByTestId("chat-button"));
    fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "When is Daisy fed?" } });
    await act(async () => { fireEvent.click(screen.getByTestId("assistant-ask")); });
    expect(screen.getByTestId("assistant-problem")).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement, { key: "Escape" });
    expect(screen.queryByTestId("assistant-panel")).toBeNull();
  } finally {
    drawn.mockRestore();
    logged.mockRestore();
  }
});

test("an answer that lands while the person works on the page leaves them there, drawn or not", async () => {
  answers(yes);
  const logged = jest.spyOn(console, "error").mockImplementation(() => {});
  let drawn;
  try {
    shell({ desktop: true });
    fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
    const elsewhere = screen.getByRole("button", { name: "On the page" });
    const askThenMoveOn = async (beforeItLands = () => {}) => {
      let land;
      api.post.mockReturnValue(new Promise((resolve) => { land = resolve; }));
      fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "When is Daisy fed?" } });
      fireEvent.click(screen.getByTestId("assistant-ask"));
      act(() => { elsewhere.focus(); });
      beforeItLands();
      await act(async () => { land({ data: { answer: "Daisy eats at seven.", sources: [] } }); });
    };
    await askThenMoveOn();
    expect(screen.getByTestId("assistant-turn-assistant")).toBeInTheDocument();
    expect(elsewhere).toHaveFocus();
    await askThenMoveOn(() => {
      drawn = jest.spyOn(conversation, "sourceLinks").mockImplementation(() => { throw new Error("an answer the chat cannot draw"); });
    });
    expect(screen.getByTestId("assistant-problem")).toBeInTheDocument();
    expect(elsewhere).toHaveFocus();
    drawn.mockRestore();
    fireEvent.click(screen.getByRole("button", { name: TRY_AGAIN_LABEL }));   // a press that moves no focus of its own
    expect(screen.getByTestId("assistant-question")).toHaveFocus();
  } finally {
    drawn?.mockRestore();
    logged.mockRestore();
  }
});

test("a screen that never shows the button closes the panel, which stays closed after", async () => {
  answers(yes);
  shell({ desktop: true });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  act(() => go("/billing/subscription"));
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  expect(screen.queryByTestId("chat-button")).toBeNull();
  act(() => go("/horses"));
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  expect(screen.getByTestId("chat-button")).toBeInTheDocument();
});

test("the panel closes when the window narrows to a phone's width", async () => {
  answers(yes);
  const view = shell({ desktop: true });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  expect(screen.getByTestId("assistant-panel")).toBeInTheDocument();
  view.rerender(tree(false));
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  // Widening again does not open it by itself.
  view.rerender(tree(true));
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  expect(screen.getByTestId("chat-button")).toBeInTheDocument();
});

test("another barn reads again and closes the panel, so no conversation outlives its barn", async () => {
  answers(yes);
  shell({ desktop: true });
  fireEvent.click(await screen.findByRole("button", { name: OPEN_CHAT_LABEL }));
  expect(screen.getByTestId("assistant-panel")).toBeInTheDocument();
  const [listener] = subscribeAuthorityChanges.mock.calls.at(-1);
  mockBarn = "barn-b";
  let pending;
  api.get.mockImplementation(() => new Promise((resolve) => { pending = resolve; }));
  act(() => listener());
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
  expect(screen.queryByTestId("chat-button")).toBeNull();
  await act(async () => { pending(yes); });
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("chat-button")).toBeInTheDocument();
  expect(screen.queryByTestId("assistant-panel")).toBeNull();
});
