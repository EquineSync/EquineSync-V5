import React from "react";
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: v => String(v || "") }));
import { api } from "../lib/api";
import { BroadcastReceived, BroadcastsLink, BroadcastsReceived, BroadcastThread } from "./Broadcasts";

const BROADCAST = { id: "b1", subject: "Barn closed Friday", body: "The barn is closed for the holiday.", sender_name: "Sunny Barn", sent_at: "2026-11-03", read_at: null };
const THREAD = { id: "t1", subject: "Barn closed Friday", messages: [{ id: "m1", author_name: "Tia", body: "Thanks for telling us", created_at: "2026-11-03" }] };

const at = (path, route, element) => render(<MemoryRouter initialEntries={[path]}><Routes><Route path={route} element={element} /></Routes></MemoryRouter>);
const gets = table => api.get.mockImplementation(url => (url in table ? Promise.resolve({ data: table[url] }) : Promise.reject({ response: { status: 404 } })));

beforeEach(() => jest.resetAllMocks());

test("a recipient reads the body, not just the subject", async () => {
  gets({ "/broadcasts/received/b1": BROADCAST, "/broadcast-threads": [] });
  at("/broadcasts/received/b1", "/broadcasts/received/:broadcastId", <BroadcastReceived />);
  expect(await screen.findByTestId("broadcast-body")).toHaveTextContent("The barn is closed for the holiday.");
  expect(screen.getByText(/Other people who received this do not see it/)).toBeInTheDocument();
});

test("a recipient replies privately, and the same id goes on a retry of the same message", async () => {
  gets({ "/broadcasts/received/b1": BROADCAST, "/broadcast-threads": [] });
  api.post.mockRejectedValueOnce({ response: { status: 403, data: { detail: "You can no longer reply to this broadcast." } } });
  api.post.mockResolvedValueOnce({ data: THREAD });
  at("/broadcasts/received/b1", "/broadcasts/received/:broadcastId", <BroadcastReceived />);
  fireEvent.change(await screen.findByLabelText("Reply privately"), { target: { value: "Thanks for telling us" } });
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("You can no longer reply to this broadcast.");
  fireEvent.click(screen.getByRole("button", { name: "Send reply" }));
  expect(await screen.findByTestId("broadcast-thread-messages")).toHaveTextContent("Thanks for telling us");
  const [first, second] = api.post.mock.calls;
  expect(first[0]).toBe("/broadcasts/received/b1/replies");
  expect(first[1].request_id).toMatch(/^[A-Za-z0-9_-]{6,128}$/);
  expect(second[1].request_id).toBe(first[1].request_id);
});

test("an earlier reply is shown with the broadcast", async () => {
  gets({ "/broadcasts/received/b1": BROADCAST, "/broadcast-threads": [{ id: "t1" }], "/broadcast-threads/t1": THREAD });
  at("/broadcasts/received/b1", "/broadcasts/received/:broadcastId", <BroadcastReceived />);
  expect(await screen.findByTestId("broadcast-thread-messages")).toHaveTextContent("Thanks for telling us");
});

test("someone who did not receive it, or broadcasts off, is told it is not available", async () => {
  gets({});
  at("/broadcasts/received/b9", "/broadcasts/received/:broadcastId", <BroadcastReceived />);
  expect(await screen.findByRole("alert")).toHaveTextContent("This broadcast is not available.");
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

test("the list opens each broadcast", async () => {
  gets({ "/broadcasts/received": [BROADCAST] });
  at("/broadcasts/received", "/broadcasts/received", <BroadcastsReceived />);
  expect(await screen.findByRole("link", { name: "Barn closed Friday" })).toHaveAttribute("href", "/broadcasts/received/b1");
});

test("the Messages link shows only for someone with a broadcast", async () => {
  gets({ "/broadcasts/received": [BROADCAST] });
  const { unmount } = render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  expect(await screen.findByRole("link", { name: "Broadcasts from your barn (1)" })).toBeInTheDocument();
  unmount();
  gets({});
  const { container } = render(<MemoryRouter><BroadcastsLink /></MemoryRouter>);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});
