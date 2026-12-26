// The open chat (AssistantChat.jsx): a question goes with the turns before it, the answer shows with what it was read
// from, each refusal reads as the server words it, Report This Answer sends that conversation, and nothing of it is
// kept anywhere but the chat's memory: a sealed session clears it, and a late answer lands nowhere.
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { useAuth } from "../../context/AuthContext";
import { api } from "../../lib/api";
import { sealRecovery } from "../../lib/recoveryLifecycle";
import AssistantChat, { INTRO, NO_ANSWER, REPORT_INTRO, REPORTED, WITHHELD } from "./AssistantChat";
import { AssistantAvailabilityProvider } from "./AssistantAvailability";
import { AVAILABILITY_PATH, CHAT_PATH, NO_CONNECTION, REPORTS_PATH } from "./assistantApi";
import { CANCEL_LABEL, CHOOSE_PLAN_LABEL, REPORT_ANSWER_LABEL, SEND_REPORT_LABEL } from "./assistantNames";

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

const RESETS = "2026-12-21T05:00:00Z";
const ready = (left = 30) => ({ data: { may_ask: left > 0, questions_left_today: left, resets_at: RESETS,
  permission: { given: true, version: "2026-12-21", notice: ["The notice."] } } });
const answer = (text, extra = {}) => ({ data: { answer: text, sources: [], withheld: 0, ...extra } });
const refused = (status, detail, headers = {}) => Object.assign(new Error(`${status}`), { response: { status, data: { detail }, headers } });

function open({ role = "barn_manager", left = 30 } = {}) {
  useAuth.mockReturnValue({ user: { id: "u-1", role, barn_id: "barn-a" } });
  api.get.mockImplementation(async (path) => {
    if (path === AVAILABILITY_PATH) return ready(left);
    throw new Error(`unexpected read ${path}`);
  });
  return render(
    <MemoryRouter>
      <button type="button">On the page</button>
      <AssistantAvailabilityProvider><AssistantChat /></AssistantAvailabilityProvider>
    </MemoryRouter>,
  );
}

const ask = async (text) => {
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: text } });
  await act(async () => { fireEvent.click(screen.getByTestId("assistant-ask")); });
};

// As a browser does on a click: the Ask button takes focus, then is disabled while the question is sent.
// (The box has focus from the start, and jsdom's click moves no focus, so a test of where focus ends up starts here.)
const askFromTheButton = async (text) => {
  fireEvent.change(screen.getByTestId("assistant-question"), { target: { value: text } });
  screen.getByTestId("assistant-ask").focus();
  expect(screen.getByTestId("assistant-ask")).toHaveFocus();
  await act(async () => { fireEvent.click(screen.getByTestId("assistant-ask")); });
};

beforeEach(() => {
  jest.clearAllMocks();
  window.localStorage.clear();
  window.sessionStorage.clear();
});

test("the chat starts empty and says how many questions are left", async () => {
  open({ left: 12 });
  expect(screen.getByTestId("assistant-intro")).toHaveTextContent(INTRO);
  expect(await screen.findByText("12 questions left today.")).toBeInTheDocument();
  expect(screen.getByTestId("assistant-question")).toHaveFocus();
});

test("each question goes with the turns before it, and the server's count follows each answer", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7.", { usage: { questions_left_today: 29, resets_at: RESETS } }));
  await ask("When is Daisy fed?");
  expect(api.post).toHaveBeenLastCalledWith(CHAT_PATH, { question: "When is Daisy fed?", earlier: [] });
  expect(screen.getByText("Daisy is fed at 7.")).toBeInTheDocument();
  expect(screen.getByText("29 questions left today.")).toBeInTheDocument();
  expect(screen.getByTestId("assistant-question")).toHaveValue("");

  api.post.mockResolvedValueOnce(answer("Maple is fed at 8.", { usage: { questions_left_today: 1, resets_at: RESETS } }));
  await ask("And Maple?");
  expect(api.post).toHaveBeenLastCalledWith(CHAT_PATH, {
    question: "And Maple?",
    earlier: [{ role: "user", text: "When is Daisy fed?" }, { role: "assistant", text: "Daisy is fed at 7." }],
  });
  expect(screen.getAllByTestId("assistant-turn-user").map((li) => li.textContent)).toEqual(["YouWhen is Daisy fed?", "YouAnd Maple?"]);
  expect(screen.getByText("1 question left today.")).toBeInTheDocument();
});

test("Ctrl or Cmd with Enter asks; Enter alone starts a new line", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValue(answer("Yes."));
  const box = screen.getByTestId("assistant-question");
  fireEvent.change(box, { target: { value: "Is Daisy in?" } });
  fireEvent.keyDown(box, { key: "Enter" });
  expect(api.post).not.toHaveBeenCalled();
  await act(async () => { fireEvent.keyDown(box, { key: "Enter", metaKey: true }); });
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("an answer says what it was read from, with links for those who may open the page", async () => {
  open({ role: "barn_manager" });
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy has 2 flakes.", {
    sources: [{ tool: "horse_feed", arguments: { horse_id: "h-1" } }], withheld: 2,
  }));
  await ask("What does Daisy eat?");
  const sources = screen.getByTestId("assistant-sources");
  expect(within(sources).getByRole("link", { name: "A horse's feed plan" })).toHaveAttribute("href", "/horses/h-1?tab=feed");
  expect(screen.getByText(WITHHELD)).toBeInTheDocument();
});

test("an owner sees what was read with no link to a page they cannot open", async () => {
  open({ role: "horse_owner" });
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy has 2 flakes.", { sources: [{ tool: "horse_feed", arguments: { horse_id: "h-1" } }] }));
  await ask("What does Daisy eat?");
  expect(within(screen.getByTestId("assistant-sources")).queryByRole("link")).toBeNull();
  expect(screen.getByText("A horse's feed plan")).toBeInTheDocument();
});

test("a person in their own workspace with no plan is offered the plan page", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockRejectedValueOnce(refused(403, "Choose a plan to use the AI assistant.", { "x-refusal-code": "unpaid_workspace" }));
  await ask("When is Daisy fed?");
  const refusal = screen.getByTestId("assistant-refusal");
  expect(refusal).toHaveTextContent("Choose a plan to use the AI assistant.");
  expect(within(refusal).getByRole("link", { name: CHOOSE_PLAN_LABEL })).toHaveAttribute("href", "/billing/subscription");
  expect(screen.getByTestId("assistant-question")).toHaveValue("When is Daisy fed?");
});

test("a barn member's refusal keeps its words, with no link", async () => {
  open({ role: "groom" });
  await screen.findByText("30 questions left today.");
  api.post.mockRejectedValueOnce(refused(403, "Ask the account owner to choose a plan.", { "x-refusal-code": "unpaid_barn" }));
  await ask("When is Daisy fed?");
  const refusal = screen.getByTestId("assistant-refusal");
  expect(refusal).toHaveTextContent("Ask the account owner to choose a plan.");
  expect(within(refusal).queryByRole("link")).toBeNull();
});

test("today's limit says when the questions come back and stops the box", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockRejectedValueOnce(refused(429, {
    code: "daily_limit", whose: "barn", resets_at: RESETS,
    message: "This barn has asked today's 300 questions. You can ask again after the daily reset.",
  }));
  await askFromTheButton("When is Daisy fed?");
  expect(screen.getByTestId("assistant-refusal")).toHaveTextContent(/This barn has asked today's 300 questions\..*The daily reset is at/);
  // Read-only, not disabled: the box keeps focus, and says why through the line it is described by.
  const box = screen.getByTestId("assistant-question");
  expect(box).toHaveAttribute("readonly");
  expect(box).toHaveFocus();
  expect(document.getElementById(box.getAttribute("aria-describedby"))).toBe(screen.getByTestId("assistant-left"));
  expect(screen.getByTestId("assistant-ask")).toBeDisabled();
  expect(screen.getByTestId("assistant-left")).toHaveTextContent(/^Today's questions are used up\. The daily reset is at/);
});

test("a day already used up shows so before anything is asked", async () => {
  open({ left: 0 });
  expect(await screen.findByText(/^Today's questions are used up\./)).toBeInTheDocument();
  expect(screen.getByTestId("assistant-question")).toHaveAttribute("readonly");
  expect(screen.getByTestId("assistant-ask")).toBeDisabled();
  // Ctrl or Cmd with Enter sends nothing either.
  await act(async () => { fireEvent.keyDown(screen.getByTestId("assistant-question"), { key: "Enter", ctrlKey: true }); });
  expect(api.post).not.toHaveBeenCalled();
});

test("focus goes back to the question box after each answer", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await askFromTheButton("When is Daisy fed?");
  expect(screen.getByTestId("assistant-question")).toHaveFocus();
});

test("focus goes back to the question box where the browser dropped it with the disabled Ask button", async () => {
  open();
  await screen.findByText("30 questions left today.");
  let land;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { land = resolve; }));
  await askFromTheButton("When is Daisy fed?");
  // jsdom leaves the focus on the disabled button, and some browsers do not: put it where they do, on the body.
  act(() => { screen.getByTestId("assistant-question").focus(); document.activeElement.blur(); });
  expect(document.body).toHaveFocus();
  await act(async () => { land(answer("Daisy is fed at 7.")); });
  expect(screen.getByTestId("assistant-question")).toHaveFocus();
});

test("each answer lands in a live log that was there before it, and only the new turns are added", async () => {
  open();
  await screen.findByText("30 questions left today.");
  const log = screen.getByRole("log");
  expect(log).toHaveAttribute("aria-live", "polite");
  expect(log).toBeEmptyDOMElement();
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await ask("When is Daisy fed?");
  expect(screen.getByRole("log")).toBe(log);
  const first = within(log).getByTestId("assistant-turn-assistant");
  expect(first).toHaveTextContent("Daisy is fed at 7.");
  expect(screen.getByText("Daisy is fed at 7.").closest("[aria-live]")).toBe(log);
  // The report form opens and is typed in inside the turn, and none of that is an answer.
  expect(screen.getByTestId("assistant-report").closest("[aria-live]")).toHaveAttribute("aria-live", "off");
  api.post.mockResolvedValueOnce(answer("Maple is fed at 8."));
  await ask("And Maple?");
  expect(screen.getByRole("log")).toBe(log);
  const drawn = within(log).getAllByTestId("assistant-turn-assistant");
  expect(drawn).toHaveLength(2);
  expect(drawn[0]).toBe(first);
  expect(drawn[1]).toHaveTextContent("Maple is fed at 8.");
});

test("an answer that came back empty says so, not that there is no connection, and counts the question", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce({ data: { answer: "", sources: [], usage: { questions_left_today: 29, resets_at: RESETS } } });
  await ask("When is Daisy fed?");
  expect(screen.getByTestId("assistant-refusal")).toHaveTextContent(NO_ANSWER);
  expect(screen.getByText("29 questions left today.")).toBeInTheDocument();
  expect(screen.queryAllByTestId("assistant-turn-user")).toHaveLength(0);
  expect(screen.getByTestId("assistant-question")).toHaveValue("When is Daisy fed?");
});

test("Report This Answer sends the conversation up to that answer, with the note", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await ask("When is Daisy fed?");
  api.post.mockResolvedValueOnce(answer("Maple is fed at 8."));
  await ask("And Maple?");
  api.post.mockResolvedValueOnce(answer("Both are in."));
  await ask("Are they in?");

  // Report the middle answer: what went with its question, and nothing after it.
  const middle = screen.getAllByTestId("assistant-turn-assistant")[1];
  fireEvent.click(within(middle).getByRole("button", { name: REPORT_ANSWER_LABEL }));
  fireEvent.change(within(middle).getByTestId("assistant-report-note"), { target: { value: "  Maple is fed at 9.  " } });
  api.post.mockResolvedValueOnce({ status: 201, data: { id: "r-1", created_at: "2026-12-20T12:00:00Z" } });
  await act(async () => { fireEvent.click(within(middle).getByRole("button", { name: SEND_REPORT_LABEL })); });
  expect(api.post).toHaveBeenLastCalledWith(REPORTS_PATH, {
    conversation: [{ role: "user", text: "When is Daisy fed?" }, { role: "assistant", text: "Daisy is fed at 7." },
      { role: "user", text: "And Maple?" }],
    answer: "Maple is fed at 8.",
    note: "Maple is fed at 9.",
  });
  expect(within(middle).getByTestId("assistant-reported")).toHaveTextContent(REPORTED);
  expect(within(screen.getAllByTestId("assistant-turn-assistant")[0]).getByRole("button", { name: REPORT_ANSWER_LABEL })).toBeInTheDocument();
});

test("a report the server refuses keeps the form open with the server's words", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await ask("When is Daisy fed?");
  fireEvent.click(screen.getByRole("button", { name: REPORT_ANSWER_LABEL }));
  fireEvent.change(screen.getByTestId("assistant-report-note"), { target: { value: "Daisy is fed at 6." } });
  let fail;
  api.post.mockImplementationOnce(() => new Promise((_, reject) => { fail = reject; }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: SEND_REPORT_LABEL })); });
  // The note cannot change while its report is on its way.
  expect(screen.getByTestId("assistant-report-note")).toHaveAttribute("readonly");
  await act(async () => { fail(refused(429, {
    code: "report_limit", resets_at: RESETS, message: "You've sent today's 20 reports. You can send more after the daily reset.",
  })); });
  expect(screen.getByTestId("assistant-report-note")).toHaveValue("Daisy is fed at 6.");
  expect(screen.getByTestId("assistant-report-note")).not.toHaveAttribute("readonly");
  api.post.mockRejectedValueOnce(refused(429, {
    code: "report_limit", resets_at: RESETS, message: "You've sent today's 20 reports. You can send more after the daily reset.",
  }));
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: SEND_REPORT_LABEL })); });
  expect(within(screen.getByTestId("assistant-report-form")).getByRole("alert"))
    .toHaveTextContent("You've sent today's 20 reports. You can send more after the daily reset.");
  expect(screen.getByTestId("assistant-reported")).toBeEmptyDOMElement();
});

// One answer is on screen, and the person's place is on the page beside the chat.
async function answered() {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await ask("When is Daisy fed?");
  const elsewhere = screen.getByRole("button", { name: "On the page" });
  act(() => { elsewhere.focus(); });
  return elsewhere;
}
// A press that moves no focus of its own, as fireEvent's does not.
const pressNamed = (name) => act(async () => { fireEvent.click(screen.getByRole("button", { name })); });

test("Report This Answer takes the person to the note", async () => {
  await answered();
  await pressNamed(REPORT_ANSWER_LABEL);
  expect(screen.getByTestId("assistant-report-note")).toHaveFocus();
  expect(screen.getByTestId("assistant-report-note")).toHaveAccessibleDescription(REPORT_INTRO);   // heard on the way in
});

test("Cancel takes the person back to Report This Answer", async () => {
  const elsewhere = await answered();
  await pressNamed(REPORT_ANSWER_LABEL);
  act(() => { elsewhere.focus(); });
  await pressNamed(CANCEL_LABEL);
  expect(screen.getByRole("button", { name: REPORT_ANSWER_LABEL })).toHaveFocus();
});

test("a report sent from its form takes the person to the line that says so, which is then not said a second time", async () => {
  const elsewhere = await answered();
  await pressNamed(REPORT_ANSWER_LABEL);
  act(() => { elsewhere.focus(); });
  api.post.mockResolvedValueOnce({ status: 201, data: { id: "r-1" } });
  await pressNamed(SEND_REPORT_LABEL);
  expect(screen.getByText(REPORTED)).toHaveFocus();
  expect(screen.getByText(REPORTED)).not.toHaveAttribute("role");
});

test("a person who has gone on to the page while a report is sent stays there, and hears that it was", async () => {
  const elsewhere = await answered();
  await pressNamed(REPORT_ANSWER_LABEL);
  const line = screen.getByTestId("assistant-reported");   // there before it has anything to say, so it is heard
  expect(line).toHaveAttribute("role", "status");
  expect(line).toBeEmptyDOMElement();
  let sent;
  api.post.mockReturnValueOnce(new Promise((resolve) => { sent = resolve; }));
  await pressNamed(SEND_REPORT_LABEL);
  act(() => { elsewhere.focus(); });
  await act(async () => { sent({ status: 201, data: { id: "r-1" } }); });
  expect(elsewhere).toHaveFocus();
  expect(screen.getByTestId("assistant-reported")).toBe(line);
  expect(line).toHaveAttribute("role", "status");
  expect(line).toHaveTextContent(REPORTED);
});

test("Send Report keeps the person's place while the report is sent and when it is refused, and sends it once", async () => {
  await answered();
  await pressNamed(REPORT_ANSWER_LABEL);
  api.post.mockClear();
  let fail;
  api.post.mockReturnValueOnce(new Promise((_, reject) => { fail = reject; }));
  await pressNamed(SEND_REPORT_LABEL);
  const button = screen.getByRole("button", { name: SEND_REPORT_LABEL });
  expect(button).toHaveAttribute("aria-disabled", "true");
  expect(button).toBeEnabled();   // a browser may take the focus from a disabled button
  await pressNamed(SEND_REPORT_LABEL);
  expect(api.post).toHaveBeenCalledTimes(1);
  await act(async () => { fail(refused(429, { code: "report_limit", message: "Not today." })); });
  expect(screen.getByRole("alert")).toHaveTextContent("Not today.");
  expect(button).toHaveFocus();
});

test("nothing of the conversation is written to the browser's storage", async () => {
  const writes = jest.spyOn(Storage.prototype, "setItem");
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await ask("When is Daisy fed?");
  fireEvent.click(screen.getByRole("button", { name: REPORT_ANSWER_LABEL }));
  fireEvent.change(screen.getByTestId("assistant-report-note"), { target: { value: "wrong time" } });
  const written = writes.mock.calls.map((call) => call.join(" ")).join("\n");
  expect(written).not.toMatch(/Daisy|wrong time/);
  for (const store of [window.localStorage, window.sessionStorage]) {
    const all = Array.from({ length: store.length }, (_, i) => store.getItem(store.key(i))).join("\n");
    expect(all).not.toMatch(/Daisy|wrong time/);
  }
  writes.mockRestore();
});

test("a sealed session clears the conversation, and an answer still on its way lands nowhere", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockResolvedValueOnce(answer("Daisy is fed at 7."));
  await ask("When is Daisy fed?");
  let late;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }));
  await ask("And Maple?");
  await act(async () => { await sealRecovery(); });
  expect(screen.getByTestId("assistant-intro")).toBeInTheDocument();
  expect(screen.queryByText("Daisy is fed at 7.")).toBeNull();
  expect(screen.getByTestId("assistant-question")).toHaveValue("");
  // The person has moved on: the late answer does not pull focus back into the box either.
  act(() => { document.activeElement.blur(); });
  expect(document.body).toHaveFocus();
  await act(async () => { late(answer("Maple is fed at 8.")); });
  expect(screen.queryByText("Maple is fed at 8.")).toBeNull();
  expect(screen.queryAllByTestId("assistant-turn-user")).toHaveLength(0);
  expect(screen.getByTestId("assistant-question")).not.toHaveFocus();
});

test("an answer that arrives after the chat closed is dropped", async () => {
  const view = open();
  await screen.findByText("30 questions left today.");
  let late;
  api.post.mockImplementationOnce(() => new Promise((resolve) => { late = resolve; }));
  await ask("When is Daisy fed?");
  view.unmount();
  const errors = jest.spyOn(console, "error").mockImplementation(() => {});
  await act(async () => { late(answer("Daisy is fed at 7.")); });
  expect(errors).not.toHaveBeenCalled();
  errors.mockRestore();
});

test("no answer from the server says so and keeps the question", async () => {
  open();
  await screen.findByText("30 questions left today.");
  api.post.mockRejectedValueOnce(new Error("Network Error"));
  await ask("When is Daisy fed?");
  await waitFor(() => expect(screen.getByTestId("assistant-refusal")).toHaveTextContent(NO_CONNECTION));
  expect(screen.getByTestId("assistant-question")).toHaveValue("When is Daisy fed?");
});
