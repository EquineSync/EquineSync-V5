// FF-38-R011 T3: an owner update drafted from this week's shared training becomes the
// composer's text; the trainer saves it as a draft with the existing button.
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { OwnerUpdateEditor } from "./OwnerUpdateEditors";
import CitedSummary from "./CitedSummary";
import { api } from "../lib/api";
jest.mock("../lib/api", () => ({ activeBarn: { get: () => "barn" }, api: { get: jest.fn(), post: jest.fn(), patch: jest.fn() }, fmtDate: () => "today" }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "trainer", barn_id: "barn", role: "trainer" } }) }));
jest.mock("sonner", () => ({ toast: { error: jest.fn(), success: jest.fn() } }));
jest.mock("../hooks/useProtectedDraft", () => ({ __esModule: true, default: () => ({ status: "ready", ready: true, preserve: jest.fn(async () => true), complete: jest.fn(async () => true), guardLeave: jest.fn() }) }));
const root = "/ai/summaries/owner-update";
const context = { sources: [{ id: "training:t1", label: "Training 2026-10-30" }], source_version: "a".repeat(64), configured: true, omitted: 0 };
const points = [{ text: "June worked well on transitions.", sources: [{ label: "Training 2026-10-30" }] },
                { text: "Homework: hold the halt.", sources: [{ label: "Training 2026-10-30" }] }];
beforeEach(() => {
  jest.clearAllMocks();
  api.get.mockImplementation(path => Promise.resolve({ data: path === `${root}/context` ? context
    : { job: { status: "draft_ready" }, summary: { points, dropped_uncited_points: 0 }, source_current: true } }));
  api.post.mockResolvedValue({ data: { job: { status: "draft_ready" } } });
});

test("the cited points become the composer text and nothing is saved until the trainer saves", async () => {
  let seed = null;
  const view = render(<CitedSummary kind="owner-update" subject="h1" onUse={body => { seed = { body, at: 1 }; }} useLabel="Use as the update text" />);
  fireEvent.click(await screen.findByTestId("summary-owner-update-prepare"));
  fireEvent.click(await screen.findByText("Use as the update text"));
  await waitFor(() => expect(seed).not.toBeNull());
  expect(seed.body).toBe("June worked well on transitions.\n\nHomework: hold the halt.");
  view.unmount();
  render(<OwnerUpdateEditor horseId="h1" seed={seed} />);
  expect(screen.getByTestId("composer-body")).toHaveValue(seed.body);
  expect(screen.getByTestId("composer-sensitive")).not.toBeChecked();
  expect(api.post.mock.calls.filter(([path]) => path === "/owner-updates")).toHaveLength(0);
});

test("without onUse there is no use button", async () => {
  render(<CitedSummary kind="owner-update" subject="h1" />);
  fireEvent.click(await screen.findByTestId("summary-owner-update-prepare"));
  await screen.findByText("June worked well on transitions.");
  expect(screen.queryByTestId("summary-owner-update-use")).not.toBeInTheDocument();
});

const receipt = (extra = {}) => ({ job: { status: "draft_ready" }, summary: { points, dropped_uncited_points: 0 }, source_current: true, ...extra });

test("a summary whose records changed offers no use", async () => {
  api.get.mockImplementation(path => Promise.resolve({ data: path === `${root}/context` ? context : receipt({ source_current: false }) }));
  render(<CitedSummary kind="owner-update" subject="h1" onUse={jest.fn()} />);
  fireEvent.click(await screen.findByTestId("summary-owner-update-prepare"));
  await screen.findByText(/records changed after this was prepared/);
  expect(screen.queryByTestId("summary-owner-update-use")).not.toBeInTheDocument();
});

test("a session unshared after preparing is caught at the moment of use", async () => {
  const onUse = jest.fn();
  render(<CitedSummary kind="owner-update" subject="h1" onUse={onUse} />);
  fireEvent.click(await screen.findByTestId("summary-owner-update-prepare"));
  await screen.findByTestId("summary-owner-update-use");
  api.get.mockImplementation(path => Promise.resolve({ data: path === `${root}/context` ? context : receipt({ source_current: false }) }));
  fireEvent.click(screen.getByTestId("summary-owner-update-use"));
  await screen.findByText(/Prepare it again before using it/);
  expect(onUse).not.toHaveBeenCalled();
});

test("a draft joins text already written and keeps a chosen kind", () => {
  const view = render(<OwnerUpdateEditor horseId="h1" seed={null} />);
  fireEvent.change(screen.getByTestId("composer-body"), { target: { value: "My own opening." } });
  fireEvent.change(screen.getByTestId("composer-kind"), { target: { value: "wellness" } });
  view.rerender(<OwnerUpdateEditor horseId="h1" seed={{ body: "June worked well.", at: 1 }} />);
  expect(screen.getByTestId("composer-body")).toHaveValue("My own opening.\n\nJune worked well.");
  expect(screen.getByTestId("composer-kind")).toHaveValue("wellness");
});

test("a draft never replaces input held for a save whose result is unknown", async () => {
  api.post.mockRejectedValue(new Error("Lost reply"));
  const view = render(<OwnerUpdateEditor horseId="h1" seed={null} />);
  fireEvent.change(screen.getByTestId("composer-body"), { target: { value: "Sent text" } });
  fireEvent.click(screen.getByTestId("composer-submit"));
  await screen.findByText("Lost reply");
  view.rerender(<OwnerUpdateEditor horseId="h1" seed={{ body: "June worked well.", at: 2 }} />);
  expect(screen.getByTestId("composer-body")).toHaveValue("Sent text");
  expect(screen.getByText(/Finish or check the update being saved/)).toBeInTheDocument();
});
