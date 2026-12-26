// Asking, once per account, whether questions may go to the AI provider: until the server says it was allowed the chat
// shows the server's notice and no box to ask in; the answer is the server's to keep, and Withdraw Permission takes it
// back. Nothing about it is written to the browser.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { api } from "../../lib/api";
import AssistantChat, { ALLOWED, NO_ANSWER } from "./AssistantChat";
import { AssistantAvailabilityProvider, useAssistantAvailability } from "./AssistantAvailability";
import { AVAILABILITY_PATH, CHAT_PATH, NO_CONNECTION, PERMISSION_PATH, permissionOf } from "./assistantApi";
import { ALLOW_LABEL, NOT_NOW_LABEL, PERMISSION_TITLE, PRIVACY_POLICY_LABEL, WITHDRAW_LABEL } from "./assistantNames";

jest.mock("../../context/AuthContext", () => ({ useAuth: jest.fn() }));
jest.mock("../../lib/api", () => {
  const real = jest.requireActual("../../lib/api");
  return {
    ...real,
    api: { get: jest.fn(), post: jest.fn(), delete: jest.fn() },
    activeBarn: { get: () => "barn-a" },
    sessionIdentity: { get: () => ({ userId: "u-1", barnId: "barn-a" }), credentialsCurrent: () => true },
    tokens: { getAccess: () => "synthetic-access" },
    subscribeAuthorityChanges: () => () => {},
  };
});

const NOTICE = ["Answers come from Anthropic, an AI company.", "You can withdraw at any time."];
const GIVEN = { given: true, version: "v1", notice: NOTICE };
const NOT_GIVEN = { given: false, version: "v1", notice: NOTICE };
const available = (permission) => ({ data: { may_ask: true, questions_left_today: 30, resets_at: "2026-12-22T00:00:00Z", permission } });
const refused = (status, detail, headers = {}) => Object.assign(new Error(`${status}`), { response: { status, data: { detail }, headers } });

function Status() {
  return <output data-testid="status">{useAssistantAvailability().status}</output>;
}

// ``stands`` is each availability read's permission, in turn (an error is a read that fails); the last one stays.
function open(...stands) {
  useAuth.mockReturnValue({ user: { id: "u-1", role: "barn_manager", barn_id: "barn-a" } });
  api.get.mockImplementation(async (path) => {
    if (path !== AVAILABILITY_PATH) throw new Error(`unexpected read ${path}`);
    const now = stands.length > 1 ? stands.shift() : stands[0];
    if (now instanceof Error) throw now;
    return available(await now);
  });
  const onClose = jest.fn();
  const tree = () => (
    <MemoryRouter>
      <button type="button">On the page</button>
      <AssistantAvailabilityProvider><Status /><AssistantChat onClose={onClose} /></AssistantAvailabilityProvider>
    </MemoryRouter>
  );
  const { rerender } = render(tree());
  return { onClose, again: () => rerender(tree()) };
}

const press = async (testId) => { await act(async () => { fireEvent.click(screen.getByTestId(testId)); }); };

beforeEach(() => {
  jest.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

test("until it is allowed the chat shows the server's notice, and there is nothing to ask in", async () => {
  open(NOT_GIVEN);
  const title = await screen.findByRole("heading", { name: PERMISSION_TITLE });
  expect(title).toHaveFocus();
  NOTICE.forEach((words) => expect(screen.getByText(words)).toBeInTheDocument());
  const policy = screen.getByRole("link", { name: PRIVACY_POLICY_LABEL });
  expect(policy).toHaveAttribute("href", "/privacy");
  expect(policy).toHaveAttribute("target", "_blank");   // the open conversation stays
  expect(screen.queryByTestId("assistant-question")).toBeNull();
  expect(screen.queryByTestId("assistant-ask")).toBeNull();
  expect(screen.queryByTestId("assistant-intro")).toBeNull();
  expect(api.post).not.toHaveBeenCalled();
});

test("Allow and Continue sends the notice's version, then the question box is there with focus", async () => {
  open(NOT_GIVEN);
  await screen.findByRole("button", { name: ALLOW_LABEL });
  api.post.mockResolvedValueOnce({ data: GIVEN });
  await press("assistant-allow");
  expect(api.post).toHaveBeenCalledTimes(1);
  expect(api.post).toHaveBeenCalledWith(PERMISSION_PATH, { version: "v1" });
  expect(screen.queryByTestId("assistant-permission")).toBeNull();
  expect(screen.getByTestId("assistant-question")).toHaveFocus();
  expect(screen.getByText(ALLOWED, { exact: false })).toBeInTheDocument();
  expect([window.localStorage.length, window.sessionStorage.length]).toEqual([0, 0]);
});

test("a notice that comes up while the person works on the page leaves them there, and is said by its title", async () => {
  open(GIVEN);
  await screen.findByTestId("assistant-withdraw");
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  let refuse;
  api.post.mockReturnValueOnce(new Promise((resolve, reject) => { refuse = reject; }));
  await press("assistant-ask");
  const elsewhere = screen.getByRole("button", { name: "On the page" });
  act(() => { elsewhere.focus(); });
  const status = screen.getByTestId("assistant-status");   // there before the notice, so what it says is heard
  expect(status).toHaveAttribute("aria-live", "polite");
  await act(async () => { refuse(refused(403, "Allow first.", { "x-refusal-code": "assistant_permission_needed" })); });
  expect(screen.getByRole("heading", { name: PERMISSION_TITLE })).toBeInTheDocument();
  expect(elsewhere).toHaveFocus();
  expect(screen.getByTestId("assistant-status")).toBe(status);
  expect(status).toHaveTextContent(PERMISSION_TITLE);
  api.post.mockResolvedValueOnce({ data: GIVEN });
  await press("assistant-allow");
  expect(status).toBeEmptyDOMElement();
});

test("Withdraw and Allow take the focus when pressed, so what replaces them has it wherever the person was", async () => {
  open(GIVEN);
  await screen.findByTestId("assistant-withdraw");
  const elsewhere = screen.getByRole("button", { name: "On the page" });
  act(() => { elsewhere.focus(); });
  api.delete.mockResolvedValueOnce({ data: NOT_GIVEN });
  await press("assistant-withdraw");   // a press that moves no focus of its own
  expect(screen.getByRole("heading", { name: PERMISSION_TITLE })).toHaveFocus();
  act(() => { elsewhere.focus(); });
  api.post.mockResolvedValueOnce({ data: GIVEN });
  await press("assistant-allow");
  expect(screen.getByTestId("assistant-question")).toHaveFocus();
});

test("a person who goes on to the page while Allow is sent is left there when the box comes back", async () => {
  open(NOT_GIVEN);
  await screen.findByTestId("assistant-allow");
  expect(screen.getByTestId("assistant-status")).toBeEmptyDOMElement();   // the title had the focus
  let allowed;
  api.post.mockReturnValueOnce(new Promise((resolve) => { allowed = resolve; }));
  await press("assistant-allow");
  const elsewhere = screen.getByRole("button", { name: "On the page" });
  act(() => { elsewhere.focus(); });
  await act(async () => { allowed({ data: GIVEN }); });
  expect(screen.getByTestId("assistant-question")).toBeInTheDocument();
  expect(elsewhere).toHaveFocus();
});

test("Not Now closes the chat and sends nothing", async () => {
  const { onClose } = open(NOT_GIVEN);
  await screen.findByRole("button", { name: NOT_NOW_LABEL });
  await press("assistant-not-now");
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(api.post).not.toHaveBeenCalled();
});

test("with no answer to Allow and no way to read where it stands, the notice stays and says so", async () => {
  open(NOT_GIVEN, new Error("network"));
  (await screen.findByTestId("assistant-allow")).focus();
  api.post.mockRejectedValueOnce(new Error("network"));
  await press("assistant-allow");
  expect(screen.getByRole("alert")).toHaveTextContent(NO_CONNECTION);
  expect(NO_CONNECTION).not.toMatch(/nothing was sent/i);   // it may have been: only the answer was lost
  expect(screen.getByTestId("assistant-allow")).toHaveFocus();
  expect(screen.queryByTestId("assistant-question")).toBeNull();
});

test("an Allow the server recorded but whose answer was lost shows as given, with the way to withdraw it", async () => {
  open(NOT_GIVEN, GIVEN);
  await screen.findByTestId("assistant-allow");
  api.post.mockRejectedValueOnce(new Error("network"));
  await press("assistant-allow");
  expect(screen.queryByTestId("assistant-permission")).toBeNull();
  expect(screen.getByRole("button", { name: WITHDRAW_LABEL })).toBeInTheDocument();
});

test("Allow is sent once however often it is pressed", async () => {
  open(NOT_GIVEN);
  await screen.findByTestId("assistant-allow");
  api.post.mockReturnValueOnce(new Promise(() => {}));
  await press("assistant-allow");
  await press("assistant-allow");
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a notice that has changed is shown in its new words before it can be allowed", async () => {
  open(NOT_GIVEN, { given: false, version: "v2", notice: ["The new words."] });
  await screen.findByTestId("assistant-allow");
  api.post.mockRejectedValueOnce(refused(409, { code: "notice_changed", message: "This notice has changed. Please read it again." }));
  await press("assistant-allow");
  expect(await screen.findByText("The new words.")).toBeInTheDocument();
  expect(screen.queryByText(NOTICE[0])).toBeNull();
  expect(screen.getByRole("heading", { name: PERMISSION_TITLE })).toHaveFocus();   // read again from the top
  expect(screen.getByRole("alert")).toHaveTextContent("This notice has changed. Please read it again.");
  api.post.mockResolvedValueOnce({ data: { ...GIVEN, version: "v2" } });
  await press("assistant-allow");
  expect(api.post).toHaveBeenLastCalledWith(PERMISSION_PATH, { version: "v2" });
  expect(screen.getByTestId("assistant-question")).toBeInTheDocument();
});

test("Withdraw Permission brings the notice back and leaves the conversation on screen", async () => {
  open(GIVEN);
  await screen.findByRole("button", { name: WITHDRAW_LABEL });
  api.post.mockResolvedValueOnce({ data: { answer: "Two flakes.", sources: [], withheld: 0 } });
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  await press("assistant-ask");
  api.delete.mockResolvedValueOnce({ data: NOT_GIVEN });
  await press("assistant-withdraw");
  expect(api.delete).toHaveBeenCalledWith(PERMISSION_PATH);
  expect(screen.getByRole("heading", { name: PERMISSION_TITLE })).toHaveFocus();
  expect(screen.getByText("Two flakes.")).toBeInTheDocument();
  expect(screen.queryByTestId("assistant-question")).toBeNull();
});

test("with no answer to a withdrawal and no way to read where it stands, the chat stays and says so", async () => {
  open(GIVEN, new Error("network"));
  (await screen.findByTestId("assistant-withdraw")).focus();
  api.delete.mockRejectedValueOnce(new Error("network"));
  await press("assistant-withdraw");
  expect(screen.getByTestId("assistant-refusal")).toHaveTextContent(NO_CONNECTION);
  expect(screen.getByTestId("assistant-withdraw")).toHaveFocus();
  expect(screen.queryByTestId("assistant-permission")).toBeNull();
});

test("a withdrawal the server recorded but whose answer was lost shows as withdrawn, with no old message later", async () => {
  open(GIVEN, NOT_GIVEN);
  await screen.findByTestId("assistant-withdraw");
  api.delete.mockRejectedValueOnce(new Error("network"));
  await press("assistant-withdraw");
  expect(screen.getByTestId("assistant-permission")).toBeInTheDocument();
  api.post.mockResolvedValueOnce({ data: GIVEN });
  await press("assistant-allow");
  expect(screen.getByTestId("assistant-question")).toBeInTheDocument();
  expect(screen.queryByTestId("assistant-refusal")).toBeNull();
});

test("no question is sent while a withdrawal is, and a withdrawal can be sent while a question is answered", async () => {
  open(GIVEN);
  await screen.findByTestId("assistant-withdraw");
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  let refuse;
  api.post.mockReturnValueOnce(new Promise((resolve, reject) => { refuse = reject; }));
  await press("assistant-ask");
  let withdrawn;
  api.delete.mockReturnValueOnce(new Promise((resolve) => { withdrawn = resolve; }));
  await press("assistant-withdraw");
  expect(api.delete).toHaveBeenCalledTimes(1);
  // The server stopped the question part-way: its refusal comes first here, and the withdrawal's own answer decides.
  await act(async () => { refuse(refused(403, "Allow first.", { "x-refusal-code": "assistant_permission_needed" })); });
  expect(screen.queryByTestId("assistant-permission")).toBeNull();
  expect(screen.getByTestId("assistant-ask")).toBeDisabled();
  await act(async () => { withdrawn({ data: NOT_GIVEN }); });
  expect(screen.getByTestId("assistant-permission")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a refusal that arrives after the person has allowed it again does not bring the notice back", async () => {
  open(GIVEN);
  await screen.findByTestId("assistant-withdraw");
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  let refuse;
  api.post.mockReturnValueOnce(new Promise((resolve, reject) => { refuse = reject; }));
  await press("assistant-ask");
  api.delete.mockResolvedValueOnce({ data: NOT_GIVEN });
  await press("assistant-withdraw");
  api.post.mockResolvedValueOnce({ data: GIVEN });
  await press("assistant-allow");
  await act(async () => { refuse(refused(403, "Allow first.", { "x-refusal-code": "assistant_permission_needed" })); });
  expect(screen.queryByTestId("assistant-permission")).toBeNull();
  expect(screen.getByTestId("assistant-refusal")).toHaveTextContent(NO_ANSWER);
  expect(screen.getByTestId("assistant-question")).toHaveValue("What does Hay eat?");
  expect(screen.getByTestId("assistant-ask")).toBeEnabled();
});

test("a refusal after a withdrawal whose answer was lost brings the notice", async () => {
  open(GIVEN, new Error("network"));
  await screen.findByTestId("assistant-withdraw");
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  let refuse;
  api.post.mockReturnValueOnce(new Promise((resolve, reject) => { refuse = reject; }));
  await press("assistant-ask");
  api.delete.mockRejectedValueOnce(new Error("network"));
  await press("assistant-withdraw");
  expect(screen.queryByTestId("assistant-permission")).toBeNull();
  // The withdrawal had been recorded: the question's own refusal is what says so.
  await act(async () => { refuse(refused(403, "Allow first.", { "x-refusal-code": "assistant_permission_needed" })); });
  expect(screen.getByTestId("assistant-permission")).toBeInTheDocument();
});

test("while changed words are being read, the old ones can't be allowed again", async () => {
  open(NOT_GIVEN, new Promise(() => {}));
  await screen.findByTestId("assistant-allow");
  api.post.mockRejectedValueOnce(refused(409, { code: "notice_changed", message: "This notice has changed. Please read it again." }));
  await press("assistant-allow");
  await press("assistant-allow");
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("the box can't ask until a withdrawal has been answered", async () => {
  open(GIVEN);
  await screen.findByTestId("assistant-withdraw");
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  api.delete.mockReturnValueOnce(new Promise(() => {}));
  await press("assistant-withdraw");
  expect(screen.getByTestId("assistant-ask")).toBeDisabled();
  fireEvent.keyDown(screen.getByTestId("assistant-question"), { key: "Enter", metaKey: true });
  expect(api.post).not.toHaveBeenCalled();
});

test("withdrawn on another device, the next question brings the notice with nothing read again, and waits", async () => {
  open(GIVEN, new Error("network"));   // a second read would fail: the open conversation must not depend on one
  await screen.findByTestId("assistant-withdraw");
  api.post.mockResolvedValueOnce({ data: { answer: "Two flakes.", sources: [], withheld: 0 } });
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "How much?" } });
  await press("assistant-ask");
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: "What does Hay eat?" } });
  api.post.mockRejectedValueOnce(refused(403, "Allow your questions to go to Anthropic before you ask.", { "x-refusal-code": "assistant_permission_needed" }));
  await press("assistant-ask");
  expect(api.post).toHaveBeenLastCalledWith(CHAT_PATH, expect.objectContaining({ question: "What does Hay eat?" }));
  await screen.findByTestId("assistant-permission");
  expect(api.get).toHaveBeenCalledTimes(1);
  expect(screen.getByText("Two flakes.")).toBeInTheDocument();
  api.post.mockResolvedValueOnce({ data: GIVEN });
  await press("assistant-allow");
  expect(screen.getByTestId("assistant-question")).toHaveValue("What does Hay eat?");
  expect(screen.queryByTestId("assistant-refusal")).toBeNull();
});

test("an answer that arrives after someone else signed in is not kept for them", async () => {
  const { again } = open(NOT_GIVEN);
  await screen.findByTestId("assistant-allow");
  let answer;
  api.post.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
  await press("assistant-allow");
  useAuth.mockReturnValue({ user: { id: "u-2", role: "barn_manager", barn_id: "barn-a" } });
  await act(async () => { again(); });
  expect(api.get).toHaveBeenCalledTimes(2);
  await act(async () => { answer({ data: GIVEN }); });
  expect(screen.getByTestId("assistant-permission")).toBeInTheDocument();
  expect(screen.queryByTestId("assistant-question")).toBeNull();
});

test("a server that says nothing of the permission, or gives no notice to read, shows no assistant", async () => {
  open(undefined);
  await waitFor(() => expect(screen.getByTestId("status")).toHaveTextContent("off"));
  expect(permissionOf({ given: false, version: "v1", notice: [] })).toBeNull();
  expect(permissionOf({ given: "yes", version: "v1", notice: NOTICE })).toBeNull();
  expect(permissionOf({ given: true, version: "v1", notice: [] })).toBeNull();
  expect(permissionOf({ given: true, notice: NOTICE })).toBeNull();
  expect(permissionOf(GIVEN)).toEqual(GIVEN);
  expect(permissionOf(NOT_GIVEN)).toEqual(NOT_GIVEN);
});
