import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { api } from "../lib/api";
import ServiceOpenings from "./ServiceOpenings";

const LIST = "/service-openings";
const board = { id: "sopen_board", barn_id: "barn-1", service: "board", label: "Board opening", capacity: 2, starts_on: null, status: "open", places_free: 2 };
const training = { ...board, id: "sopen_training", service: "training", label: "Training opening" };
const lesson = { ...board, id: "sopen_lesson", service: "lesson", label: "Lesson opening" };
const otherBarn = { ...board, id: "sopen_other", barn_id: "barn-2", label: "Other barn opening" };
const detailUrl = (opening) => LIST + "/" + opening.id;
const inquiryUrl = (opening) => detailUrl(opening) + "/interests";
const scope = (barn) => ({ _expectedUser: "staff-1", _expectedBarn: barn });
const detail = (opening, queue = []) => ({ data: { ...opening, queue, others: [] } });
const waitingInquiry = (opening, contactName) => ({
  id: "sint_" + opening.id, opening_id: opening.id, contact_name: contactName, state: "waiting",
});

let mockUser;
let mockActiveBarn;
jest.mock("../context/AuthContext", () => ({
  useAuth: () => ({ user: mockUser }),
}));
jest.mock("../lib/api", () => ({
  ...jest.requireActual("../lib/api"),
  activeBarn: { get: () => mockActiveBarn },
  api: { get: jest.fn(), post: jest.fn() },
}));

const page = () => <MemoryRouter><ServiceOpenings /></MemoryRouter>;

beforeEach(() => {
  mockActiveBarn = null;
  mockUser = { id: "staff-1", role: "barn_manager", barn_id: "barn-1" };
  api.get.mockReset();
  api.post.mockReset();
});

async function openInquiries(opening) {
  fireEvent.click(await screen.findByRole("button", { name: "View inquiries for " + opening.label }));
}

async function enterInquiry(name) {
  fireEvent.click(await screen.findByRole("button", { name: "Record inquiry" }));
  fireEvent.change(screen.getByLabelText("Contact name"), { target: { value: name } });
}

test("management records one inquiry on the selected opening and reads it once after refresh", async () => {
  const interest = waitingInquiry(board, "Synthetic Inquiry A");
  let queue = [];
  api.get.mockImplementation((url) => {
    if (url === LIST) return Promise.resolve({ data: { items: [board, training] } });
    if (url === detailUrl(board)) return Promise.resolve(detail(board, queue));
    return Promise.reject(new Error("Unexpected opening read"));
  });
  api.post.mockImplementation(async () => {
    queue = [interest];
    return { data: interest };
  });

  render(page());
  await openInquiries(board);
  expect(await screen.findByText("No waiting inquiries.")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledWith(detailUrl(board), scope("barn-1"));

  await enterInquiry(interest.contact_name);
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));
  expect(await screen.findByText("Inquiry recorded.")).toBeInTheDocument();
  expect(api.post).toHaveBeenCalledWith(inquiryUrl(board), expect.objectContaining({
    contact_name: interest.contact_name,
  }), scope("barn-1"));

  const detailReads = () => api.get.mock.calls.filter(([url]) => url === detailUrl(board)).length;
  const beforeRefresh = detailReads();
  fireEvent.click(screen.getByRole("button", { name: "Refresh inquiries" }));
  await waitFor(() => expect(detailReads()).toBe(beforeRefresh + 1));

  expect(await screen.findAllByText(interest.contact_name)).toHaveLength(1);
  expect(api.get).not.toHaveBeenCalledWith(detailUrl(training), expect.anything());
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a trainer may record inquiries for training and lessons and is offered no board inquiry control", async () => {
  mockUser = { ...mockUser, role: "trainer" };
  api.get.mockImplementation((url) => Promise.resolve(
    url === LIST ? { data: { items: [training, lesson, board] } } : detail(training),
  ));

  render(page());
  expect(await screen.findByRole("button", { name: "View inquiries for Training opening" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "View inquiries for Lesson opening" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "View inquiries for Board opening" })).not.toBeInTheDocument();
  await openInquiries(training);
  expect(await screen.findByRole("button", { name: "Record inquiry" })).toBeEnabled();
  expect(api.get).toHaveBeenCalledWith(detailUrl(training), scope("barn-1"));
  expect(api.get).not.toHaveBeenCalledWith(detailUrl(board), expect.anything());
  expect(api.post).not.toHaveBeenCalled();
});

test.each([403, 404])("a refused or cross-barn opening detail (%s) offers no inquiry write", async (status) => {
  api.get.mockImplementation((url) => (
    url === LIST ? Promise.resolve({ data: { items: [board] } })
      : Promise.reject({ response: { status } })
  ));

  render(page());
  await openInquiries(board);

  expect(await screen.findByRole("alert")).toHaveTextContent("This opening is unavailable.");
  expect(screen.queryByRole("button", { name: "Record inquiry" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save inquiry" })).not.toBeInTheDocument();
  expect(api.post).not.toHaveBeenCalled();
});

test("an inquiry acknowledgement from the previous barn cannot change or refresh the current opening", async () => {
  const previousInterest = waitingInquiry(board, "Synthetic Previous Inquiry");
  const currentInterest = waitingInquiry(otherBarn, "Synthetic Current Inquiry");
  let acknowledge;
  api.post.mockImplementation(() => new Promise((resolve) => { acknowledge = resolve; }));
  api.get.mockImplementation((url, { _expectedBarn }) => {
    const selected = _expectedBarn === "barn-2" ? otherBarn : board;
    if (url === LIST) return Promise.resolve({ data: { items: [selected] } });
    if (url === detailUrl(selected)) return Promise.resolve(
      detail(selected, selected === otherBarn ? [currentInterest] : []),
    );
    return Promise.reject(new Error("Unexpected barn or opening read"));
  });

  const { rerender } = render(page());
  await openInquiries(board);
  await enterInquiry(previousInterest.contact_name);
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));
  await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));

  mockActiveBarn = "barn-2";
  rerender(page());
  await openInquiries(otherBarn);
  expect(await screen.findByText(currentInterest.contact_name)).toBeInTheDocument();
  const readsBeforeAcknowledgement = api.get.mock.calls.length;

  await act(async () => { acknowledge({ data: previousInterest }); });

  expect(screen.queryByText(previousInterest.contact_name)).not.toBeInTheDocument();
  expect(screen.queryByText("Inquiry recorded.")).not.toBeInTheDocument();
  expect(screen.getByText(currentInterest.contact_name)).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(readsBeforeAcknowledgement);
  expect(api.post).toHaveBeenCalledTimes(1);
});

test("a lost acknowledgement is checked by refreshing that opening without another POST", async () => {
  const interest = waitingInquiry(board, "Synthetic Lost Acknowledgement");
  let queue = [];
  api.get.mockImplementation((url) => Promise.resolve(
    url === LIST ? { data: { items: [board] } } : detail(board, queue),
  ));
  api.post.mockImplementation(async () => {
    queue = [interest];
    throw new Error("Network Error");
  });

  render(page());
  await openInquiries(board);
  await enterInquiry(interest.contact_name);
  fireEvent.click(screen.getByRole("button", { name: "Save inquiry" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(/could not confirm.*inquiry/i);
  expect(screen.getByRole("button", { name: "Record inquiry" })).toBeDisabled();
  expect(api.post).toHaveBeenCalledTimes(1);
  const detailReads = () => api.get.mock.calls.filter(([url]) => url === detailUrl(board)).length;
  expect(detailReads()).toBe(1);

  fireEvent.click(screen.getByRole("button", { name: "Refresh inquiries" }));

  expect(await screen.findAllByText(interest.contact_name)).toHaveLength(1);
  expect(detailReads()).toBe(2);
  expect(api.get).toHaveBeenLastCalledWith(detailUrl(board), scope("barn-1"));
  expect(api.post).toHaveBeenCalledTimes(1);
});
