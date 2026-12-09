import React from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import FacilityPlacements from "./FacilityPlacements";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { post: jest.fn(), put: jest.fn() } }));
const row = { location_id: "p", location: "Hill", approved: 2, pending: 1, complete: false };
const board = { at: "2026-12-08T12:00:00Z", locations: [row] };

test("a reader sees known counts and incomplete records without save controls", () => {
  render(<FacilityPlacements board={board} />);
  expect(screen.getByText(/Hill · 2 approved · 1 pending · Incomplete records/)).toBeInTheDocument();
  expect(screen.queryByRole("button")).toBeNull();
});

test("an unconfirmed save reuses its request ID and needs no second approval action", async () => {
  const reload = jest.fn();
  api.post.mockRejectedValueOnce(new Error("lost")).mockResolvedValueOnce({ data: { state: "approved" } });
  render(<FacilityPlacements reload={reload} board={{...board, placements: [], horses: [{id:"h",name:"Star"}], places:[{id:"p",name:"Hill"}]}} />);
  for (const [label,value] of [["Horse","h"],["Location","p"],["Start with time zone","2026-12-08T07:00:00Z"],["End with time zone","2026-12-08T12:00:00Z"]]) {
    fireEvent.change(screen.getByLabelText(label), {target:{value}});
  }
  fireEvent.click(screen.getByText("Save placement"));
  expect(await screen.findByRole("status")).toHaveTextContent("Save unconfirmed");
  fireEvent.click(screen.getByText("Save placement"));
  await waitFor(() => expect(reload).toHaveBeenCalledTimes(1));
  expect(api.post.mock.calls[0]).toEqual(api.post.mock.calls[1]);
  expect(api.post.mock.calls[1][1]).toEqual(expect.objectContaining({horse_id:"h",location_id:"p",revision:0,request_id:expect.any(String)}));
});

test("a plan does not establish an actual location when movements are missing or stale", () => {
  render(<FacilityPlacements board={{...board, actual: {locations:[], unknown:2, stale:1, away:0}}} />);
  expect(screen.getByText(/Hill · 2 approved/)).toBeInTheDocument();
  const actual = screen.getByRole("region", {name:"Recorded occupancy"});
  expect(actual).toHaveTextContent("No current location confirmed.");
  expect(actual).toHaveTextContent("Location unknown · 2 · Stale · 1");
  expect(actual).not.toHaveTextContent("Hill");
});
