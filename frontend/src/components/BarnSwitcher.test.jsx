// FD-2026-10-05-50: the barn switcher.
import React from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

jest.mock("../lib/api", () => ({ activeBarn: { get: jest.fn(), set: jest.fn(), clear: jest.fn() } }));
import { activeBarn } from "../lib/api";
import BarnSwitcher from "./BarnSwitcher";

const barns = [
  { barn_id: "barn-a", name: "Alder Farm", role: "horse_owner", home: true, active: true },
  { barn_id: "barn-b", name: "Birch Stables", role: "horse_owner", home: false, active: false },
];
let assign;
beforeEach(() => {
  activeBarn.set.mockReset();
  assign = jest.fn();
  delete window.location;
  window.location = { assign };
});

test("a person in one barn sees no switcher", () => {
  const { container } = render(<BarnSwitcher user={{ id: "u", barns: [barns[0]] }} />);
  expect(container).toBeEmptyDOMElement();
  expect(render(<BarnSwitcher user={{ id: "u" }} />).container).toBeEmptyDOMElement();
});

test("choosing another barn stores it and reloads; choosing home clears it", async () => {
  const { unmount } = render(<BarnSwitcher user={{ id: "u", barns }} />);
  expect(screen.getByRole("option", { name: /Alder Farm · horse owner/ }).selected).toBe(true);
  await userEvent.selectOptions(screen.getByTestId("barn-switcher-select"), "barn-b");
  expect(activeBarn.set).toHaveBeenCalledWith("barn-b");
  expect(assign).toHaveBeenCalledWith("/");
  unmount();
  const away = [{ ...barns[0], active: false }, { ...barns[1], active: true }];
  render(<BarnSwitcher user={{ id: "u", barns: away }} />);
  await userEvent.selectOptions(screen.getByTestId("barn-switcher-select"), "barn-a");
  expect(activeBarn.set).toHaveBeenLastCalledWith(null);
});
