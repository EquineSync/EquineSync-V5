// FF-06-R004: the passport card shows each field as known or unknown, marks a
// disputed one with its reason, and hides itself when the read is refused.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, fmtDate: (s) => s }));
import { api } from "../lib/api";
import HorsePassportView from "./HorsePassportView";

const field = (over) => ({ value: null, state: "unknown", source: "profile", as_of: null, disputed: false, disputed_reason: null, ...over });

test("fields read as value or unknown, with source and disputes", async () => {
  api.get.mockResolvedValue({ data: {
    purpose: "owner_view", generated_at: "2026-11-01T07:00:00Z", notice: "Editing them does not transfer ownership.",
    fields: {
      name: field({ value: "Bella", state: "known", disputed: true, disputed_reason: "Another horse in this barn has the same name." }),
      breed: field({ value: "Hanoverian", state: "known", source: "correction", as_of: "2026-10-05" }),
      color: field(),
    },
    passport_recorded: true, passport_record: { passport_number: "P-77", issued_by: "BHS" },
    life: { available: true, life_status: "retired", meaning: null },
  } });
  render(<HorsePassportView horseId="h1" />);
  expect(await screen.findByTestId("horse-passport-view")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith("/horses/h1/passport", { params: { purpose: "owner_view" } });
  expect(screen.getByTestId("horse-passport-field-color")).toHaveTextContent("Unknown");
  expect(screen.getByTestId("horse-passport-field-breed")).toHaveTextContent("Corrected 2026-10-05");
  expect(screen.getByTestId("horse-passport-dispute-name")).toHaveTextContent("same name");
  expect(screen.getByTestId("horse-passport-record")).toHaveTextContent("Passport P-77, issued by BHS");
  expect(screen.getByTestId("horse-passport-life")).toHaveTextContent("Retired");
  expect(screen.getByTestId("horse-passport-notice")).toHaveTextContent("does not transfer ownership");
});

test("a refused or switched-off read shows nothing", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const { container } = render(<HorsePassportView horseId="h1" purpose="grant_review" />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(container).toBeEmptyDOMElement();
});

// FF-06-R009: a read that failed is not a passport that isn't there. It says so, shows no record contents, and
// trying again reads once more; a refusal or a switched-off read (404) still shows nothing.
test.each([
  ["a server error", { response: { status: 500 } }],
  ["no answer at all", new Error("Network Error")],
])("%s says the passport could not be loaded, and Try again reads it again", async (_name, failure) => {
  api.get.mockReset();
  api.get.mockRejectedValueOnce(failure).mockResolvedValueOnce({ data: {
    purpose: "owner_view", generated_at: "2026-11-01", notice: "n", fields: { name: field({ value: "Bella", state: "known" }) } } });
  const onShown = jest.fn();
  render(<HorsePassportView horseId="h1" onShown={onShown} />);
  const failed = await screen.findByTestId("horse-passport-failed");
  expect(failed).toHaveTextContent("The passport could not be loaded.");
  expect(failed).not.toHaveTextContent("Bella");
  expect(onShown).toHaveBeenLastCalledWith(true);
  fireEvent.click(screen.getByTestId("horse-passport-retry"));
  expect(await screen.findByTestId("horse-passport-field-name")).toHaveTextContent("Bella");
  expect(api.get).toHaveBeenCalledTimes(2);
});

test("it tells the page whether there is a passport section to link to", async () => {
  api.get.mockReset();
  api.get.mockRejectedValue({ response: { status: 404 } });
  const onShown = jest.fn();
  render(<HorsePassportView horseId="h1" onShown={onShown} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await waitFor(() => expect(onShown).toHaveBeenLastCalledWith(false));
  expect(onShown).not.toHaveBeenCalledWith(true);
});

test("a grantee's view has no passport record line and undated profile values say so", async () => {
  api.get.mockResolvedValue({ data: { purpose: "grant_review", generated_at: "2026-11-01", notice: "n",
    fields: { name: field({ value: "Bella", state: "known" }) } } });
  render(<HorsePassportView horseId="h1" purpose="grant_review" />);
  expect(await screen.findByTestId("horse-passport-field-name")).toHaveTextContent("Profile (date not recorded)");
  expect(screen.queryByTestId("horse-passport-record")).toBeNull();
  expect(screen.queryByTestId("horse-passport-life")).toBeNull();
});

test("while it tries again there is no passport on screen, so the page is told so until the answer comes", async () => {
  api.get.mockReset();
  let answer;
  api.get.mockRejectedValueOnce({ response: { status: 500 } })
    .mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  const onShown = jest.fn();
  render(<HorsePassportView horseId="h1" onShown={onShown} />);
  await screen.findByTestId("horse-passport-failed");
  expect(onShown).toHaveBeenLastCalledWith(true);
  fireEvent.click(screen.getByTestId("horse-passport-retry"));
  await waitFor(() => expect(onShown).toHaveBeenLastCalledWith(false));
  answer({ data: { purpose: "owner_view", generated_at: "2026-11-01", notice: "n", fields: { name: field({ value: "Bella", state: "known" }) } } });
  await screen.findByTestId("horse-passport-field-name");
  expect(onShown).toHaveBeenLastCalledWith(true);
});

// FF-06-R004: a re-read the page asks for (after the owner decides a request, or Refresh care) keeps this passport on
// screen until the new answer, and does not tell the page there is no passport while it reads, so its link and a
// #passport landing hold. A refused re-read (switched off, or access removed) takes the passport away.
// A different horse starts empty: one horse's passport is never shown under another while the new one reads.
const read = (notice, color) => ({ data: { generated_at: "2026-12-18", notice, fields: { color } } });
test("a re-read keeps this passport on screen and the page is not told it is gone", async () => {
  const onShown = jest.fn();
  api.get.mockReset().mockResolvedValueOnce(read("first read", field({ disputed: true, disputed_reason: "A change to this is waiting for the owner." })));
  const view = render(<HorsePassportView horseId="h1" onShown={onShown} reread={0} />);
  expect(await screen.findByText("first read")).toBeInTheDocument();
  let answer;
  api.get.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
  onShown.mockClear();
  view.rerender(<HorsePassportView horseId="h1" onShown={onShown} reread={1} />);
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByText("first read")).toBeInTheDocument();
  expect(onShown).not.toHaveBeenCalledWith(false);
  await act(async () => { answer(read("second read", field())); });
  expect(screen.getByText("second read")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-passport-dispute-color")).not.toBeInTheDocument();
  expect(onShown).toHaveBeenLastCalledWith(true);
});

test("another horse's passport is not shown while the new horse's passport reads", async () => {
  const onShown = jest.fn();
  api.get.mockReset().mockResolvedValueOnce(read("first horse", field()));
  const view = render(<HorsePassportView horseId="h1" onShown={onShown} reread={3} />);
  expect(await screen.findByText("first horse")).toBeInTheDocument();
  api.get.mockImplementationOnce(() => new Promise(() => {}));
  view.rerender(<HorsePassportView horseId="h2" onShown={onShown} reread={3} />);
  expect(screen.queryByText("first horse")).not.toBeInTheDocument();
  expect(onShown).toHaveBeenLastCalledWith(false);
});

test("a refused re-read takes the passport away and tells the page there is none", async () => {
  const onShown = jest.fn();
  api.get.mockReset().mockResolvedValueOnce(read("before the refusal", field()));
  const view = render(<HorsePassportView horseId="h1" onShown={onShown} reread={0} />);
  expect(await screen.findByText("before the refusal")).toBeInTheDocument();
  api.get.mockRejectedValueOnce({ response: { status: 404 } });
  view.rerender(<HorsePassportView horseId="h1" onShown={onShown} reread={1} />);
  await waitFor(() => expect(screen.queryByText("before the refusal")).not.toBeInTheDocument());
  expect(view.container).toBeEmptyDOMElement();
  expect(onShown).toHaveBeenLastCalledWith(false);
});

test("a re-read after a failed read shows the passport it brings, not the failure", async () => {
  api.get.mockReset().mockRejectedValueOnce({ response: { status: 500 } });
  const view = render(<HorsePassportView horseId="h1" reread={0} />);
  expect(await screen.findByTestId("horse-passport-failed")).toBeInTheDocument();
  api.get.mockResolvedValueOnce(read("after the failure", field()));
  view.rerender(<HorsePassportView horseId="h1" reread={1} />);
  expect(await screen.findByText("after the failure")).toBeInTheDocument();
  expect(screen.queryByTestId("horse-passport-failed")).not.toBeInTheDocument();
});
