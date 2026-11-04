import React from "react";
import { act, render, screen, waitFor, fireEvent } from "@testing-library/react";
import { Link, MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: v => String(v || "") }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "tia" } }) }));
import { api } from "../lib/api";
import { BroadcastReceived, BroadcastsLink, BroadcastsReceived, BroadcastThread } from "./Broadcasts";

// The shapes backend/routes/broadcasts.py returns: lists are wrapped, not bare arrays.
const BROADCAST = { id: "b1", subject: "Barn closed Friday", body: "The barn is closed for the holiday.", sender_name: "Sunny Barn", sent_at: "2026-11-03", read_at: null };
const THREAD = { id: "t1", subject: "Barn closed Friday", messages: [{ id: "m1", author_name: "Tia", body: "Thanks for telling us", created_at: "2026-11-03" }] };
const received = rows => ({ broadcasts: rows });
const threads = rows => ({ threads: rows });

const at = (path, route, element) => render(<MemoryRouter initialEntries={[path]}><Routes><Route path={route} element={element} /></Routes></MemoryRouter>);
const gets = table => api.get.mockImplementation(url => (url in table ? Promise.resolve({ data: table[url] }) : Promise.reject({ response: { status: 404 } })));
const openBroadcast = () => at("/broadcasts/received/b1", "/broadcasts/received/:broadcastId", <BroadcastReceived />);

beforeEach(() => jest.resetAllMocks());

test("a recipient reads the body, not just the subject", async () => {
  gets({ "/broadcasts/received/b1": BROADCAST, "/broadcast-threads": threads([]) });
  openBroadcast();
  expect(await screen.findByTestId("broadcast-body")).toHaveTextContent("The barn is closed for the holiday.");
  expect(screen.getByText(/Other people who received this do not see it/)).toHaveTextContent("a guardian if your account has one");
});

test("resending the same text keeps its id; changed text and a new message get new ones", async () => {
  gets({ "/broadcasts/received/b1": BROADCAST, "/broadcast-threads": threads([]) });
  api.post.mockRejectedValueOnce({ response: { status: 500 } });
  api.post.mockRejectedValueOnce({ response: { status: 500 } });
  api.post.mockResolvedValueOnce({ data: THREAD });
  api.post.mockResolvedValueOnce({ data: THREAD });
  openBroadcast();
  const box = await screen.findByLabelText("Reply privately");
  const send = () => fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  fireEvent.change(box, { target: { value: "First words" } });
  send();
  await screen.findByRole("alert");
  send();                                                                 // the same text: a retry
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2));
  await screen.findByRole("alert");
  fireEvent.change(box, { target: { value: "Better words" } });           // edited: the backend refuses one id with two bodies
  send();
  await screen.findByTestId("broadcast-thread-messages");
  fireEvent.change(box, { target: { value: "One more thing" } });         // a new message
  send();
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(4));
  const ids = api.post.mock.calls.map(call => call[1].request_id);
  expect(ids[0]).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(ids[1]).toBe(ids[0]);
  expect(new Set([ids[1], ids[2], ids[3]]).size).toBe(3);
  expect(api.post.mock.calls[0][0]).toBe("/broadcasts/received/b1/replies");
});

test("the reader's own earlier reply is shown with the broadcast, not a thread they read as a guardian", async () => {
  gets({ "/broadcasts/received/b1": BROADCAST, "/broadcast-threads/t1": THREAD,
         "/broadcast-threads": threads([{ id: "t9", client_user_id: "child" }, { id: "t1", client_user_id: "tia" }]) });
  openBroadcast();
  expect(await screen.findByTestId("broadcast-thread-messages")).toHaveTextContent("Thanks for telling us");
  expect(api.get).not.toHaveBeenCalledWith("/broadcast-threads/t9");
});

test("someone who did not receive it, or broadcasts off, is told it is not available", async () => {
  gets({});
  at("/broadcasts/received/b9", "/broadcasts/received/:broadcastId", <BroadcastReceived />);
  expect(await screen.findByRole("alert")).toHaveTextContent("This broadcast is not available.");
});

test("with broadcasts off the list says so, and a 403 keeps the backend's own words", async () => {
  gets({});
  const { unmount } = at("/broadcasts/received", "/broadcasts/received", <BroadcastsReceived />);
  expect(await screen.findByRole("alert")).toHaveTextContent("This broadcast is not available.");
  unmount();
  api.get.mockRejectedValue({ response: { status: 403, data: { detail: "Your account is under review." } } });
  at("/broadcast-threads/t1", "/broadcast-threads/:threadId", <BroadcastThread />);
  expect(await screen.findByRole("alert")).toHaveTextContent("Your account is under review.");
});

test("a handler opens the reply thread from the bell link and answers it", async () => {
  gets({ "/broadcast-threads/t1": THREAD });
  api.post.mockResolvedValueOnce({ data: { ...THREAD, messages: [...THREAD.messages, { id: "m2", author_name: "Pat", body: "You are welcome", created_at: "2026-11-03" }] } });
  at("/broadcast-threads/t1", "/broadcast-threads/:threadId", <BroadcastThread />);
  fireEvent.change(await screen.findByLabelText("Reply"), { target: { value: "You are welcome" } });
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  await screen.findByText("You are welcome", { selector: "p" });
  expect(api.post.mock.calls[0][0]).toBe("/broadcast-threads/t1/messages");
});

test("a minor's contact refusal shows its message and hint, and none of its ids", async () => {
  gets({ "/broadcast-threads/t1": THREAD });
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: { code: "x", message: "A guardian asked for no contact.", hint: "Speak to the barn.", student_profile_id: "sp-secret" } } } });
  at("/broadcast-threads/t1", "/broadcast-threads/:threadId", <BroadcastThread />);
  fireEvent.change(await screen.findByLabelText("Reply"), { target: { value: "Hello" } });
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("A guardian asked for no contact. Speak to the barn.");
  expect(alert).not.toHaveTextContent("sp-secret");
});

test("opening another thread from the bell shows it, with no error or draft from the last", async () => {
  gets({ "/broadcast-threads/t2": { ...THREAD, id: "t2", messages: [{ id: "m9", author_name: "Sam", body: "Second thread", created_at: "2026-11-03" }] } });
  render(<MemoryRouter initialEntries={["/broadcast-threads/t1"]}>
    <Link to="/broadcast-threads/t2">Next notice</Link>
    <Routes><Route path="/broadcast-threads/:threadId" element={<BroadcastThread />} /></Routes>
  </MemoryRouter>);
  await screen.findByRole("alert");                                       // t1 is unavailable
  fireEvent.click(screen.getByRole("link", { name: "Next notice" }));
  expect(await screen.findByText("Second thread")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a late answer for the last broadcast never replaces the one on screen", async () => {
  let finishFirst;
  api.get.mockImplementation(url => {
    if (url === "/broadcasts/received/b1") return new Promise(resolve => { finishFirst = () => resolve({ data: BROADCAST }); });
    if (url === "/broadcasts/received/b2") return Promise.resolve({ data: { ...BROADCAST, id: "b2", body: "Second body" } });
    return Promise.resolve({ data: threads([]) });
  });
  render(<MemoryRouter initialEntries={["/broadcasts/received/b1"]}>
    <Link to="/broadcasts/received/b2">Next notice</Link>
    <Routes><Route path="/broadcasts/received/:broadcastId" element={<BroadcastReceived />} /></Routes>
  </MemoryRouter>);
  fireEvent.click(screen.getByRole("link", { name: "Next notice" }));
  expect(await screen.findByTestId("broadcast-body")).toHaveTextContent("Second body");
  await act(async () => { finishFirst(); });
  expect(screen.getByTestId("broadcast-body")).toHaveTextContent("Second body");
});

test("the list never tells a minor their replies are hidden from a guardian", async () => {
  gets({ "/broadcasts/received": received([]) });
  at("/broadcasts/received", "/broadcasts/received", <BroadcastsReceived />);
  expect(await screen.findByText(/a guardian if your account has one/)).toBeInTheDocument();
  expect(screen.queryByText(/never see your replies/)).toBeNull();
});

test("the list opens each broadcast, and says so when there are none", async () => {
  gets({ "/broadcasts/received": received([BROADCAST]) });
  const { unmount } = at("/broadcasts/received", "/broadcasts/received", <BroadcastsReceived />);
  expect(await screen.findByRole("link", { name: "Barn closed Friday" })).toHaveAttribute("href", "/broadcasts/received/b1");
  unmount();
  gets({ "/broadcasts/received": received([]) });
  at("/broadcasts/received", "/broadcasts/received", <BroadcastsReceived />);
  expect(await screen.findByText("No broadcasts yet.")).toBeInTheDocument();
});

test("the Messages link shows only for someone with a broadcast", async () => {
  gets({ "/broadcasts/received": received([BROADCAST]) });
  const { unmount } = render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Broadcasts from your barn (1)" })).toBeInTheDocument();
  unmount();
  gets({});
  const { container } = render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});
