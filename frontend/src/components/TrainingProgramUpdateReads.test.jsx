import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TrainingProgramUpdatePreviews from "./TrainingProgramUpdatePreviews";
import TrainingProgramOwnerUpdates from "./TrainingProgramOwnerUpdates";
import { api } from "../lib/api";

jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "a", role: "trainer", barn_id: "barn" } }) }));
jest.mock("../lib/api", () => ({ api: { get: jest.fn() }, activeBarn: { get: () => "barn" } }));
const day = "2026-10-10";
const horseId = "horse-a";
const date = { data: { date: day } };
const empty = { data: { date: day, truncated: false, settled_for_this_day: [] } };
const denies = (status, detail = "Private reason") => ({ response: { status, data: { detail } } });
beforeEach(() => api.get.mockReset());
test.each([403,404])("initial %i owner/horse refusal is neutral and offers no entry", async status => {
  api.get.mockRejectedValue(denies(status));
  render(<TrainingProgramOwnerUpdates horseId={horseId} />);
  await waitFor(() => expect(screen.queryByText("These updates are unavailable.")).toBeInTheDocument());
  expect(screen.queryByRole("region", { name: "Training program updates" })).toBeNull();
  expect(screen.queryByText("Private reason")).toBeNull();
});
test.each([401,403,404,503])("staff work queue %i distinguishes a refusal, an ended sign-in and a failed read", async status => {
  api.get.mockResolvedValueOnce(date).mockRejectedValueOnce(denies(status)).mockResolvedValueOnce(date).mockResolvedValueOnce(empty);
  render(<TrainingProgramUpdatePreviews horseId={horseId} />);
  if (status === 401) expect(await screen.findByRole("link", { name: "Sign in again" })).toHaveAttribute("href", "/login");
  else if (status === 503) {
    expect(await screen.findByText("Owner update previews could not be loaded.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByLabelText("Session date")).toHaveValue(day);
  } else await waitFor(() => expect(screen.queryByText("These previews are unavailable.")).toBeInTheDocument());
  expect(screen.queryByText("Private reason")).toBeNull();
});
test.each(["owner", "staff"])("the server programs-off answer keeps the %s entry silent", async view => {
  api.get.mockImplementation(path => path === "/training/loggable-horses" ? Promise.resolve(date) : Promise.reject(denies(404, "Not found")));
  const { container } = render(view === "owner" ? <TrainingProgramOwnerUpdates horseId={horseId} /> : <TrainingProgramUpdatePreviews horseId={horseId} />);
  await waitFor(() => expect(container).toBeEmptyDOMElement());
});
test("a mismatched audience, version or selected text yields no actionable preview", async () => {
  const row = { id: "w", horse_id: horseId, date: day, slot: 1, state: "completed", completion: { brief_update: { state: "accepted" } } };
  api.get.mockResolvedValueOnce(date).mockResolvedValueOnce({ data: { ...empty.data, settled_for_this_day: [row] } })
    .mockResolvedValueOnce({ data: { work_id: row.id, date: day, text: "Unconfirmed", audience: [{ user_id: "x", name: "A" }] } });
  render(<TrainingProgramUpdatePreviews horseId={horseId} />);
  fireEvent.click(await screen.findByRole("button", { name: /preview update/i }));
  await waitFor(() => expect(screen.queryByText("The preview could not be loaded.")).toBeInTheDocument());
  expect(screen.queryByText("Unconfirmed")).toBeNull();
});
