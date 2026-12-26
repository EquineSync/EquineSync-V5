// FF-06-R003: a page offers a link to the life events panel only while it shows, so it hears whether it does.
import React from "react";
import { render, waitFor } from "@testing-library/react";
import LifeEventsPanel from "./LifeEventsPanel";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn(), post: jest.fn() }, fmtDate: (v) => String(v) }));
const state = { horse_id: "h-1", facts: [], can_record: false, events: ["birth"],
  effective: { life_status: "unknown", basis_fact_id: null, meaning: "No life events recorded. Nothing is assumed from age or activity." } };
beforeEach(() => { api.get.mockReset(); });

test("the panel says it shows once it has a reading", async () => {
  api.get.mockResolvedValue({ data: state });
  const onShown = jest.fn();
  render(<LifeEventsPanel horseId="h-1" onShown={onShown} />);
  await waitFor(() => expect(onShown).toHaveBeenLastCalledWith(true));
});

test("a hidden panel never says it shows", async () => {
  api.get.mockRejectedValue({ response: { status: 404 } });
  const onShown = jest.fn();
  render(<LifeEventsPanel horseId="h-1" onShown={onShown} />);
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 0));
  expect(onShown).not.toHaveBeenCalledWith(true);
});
