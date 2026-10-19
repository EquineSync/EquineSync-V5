import React from "react";
import { render, screen } from "@testing-library/react";
import { UsageMeter } from "./UsageMeter";

const usage = (used, limit) => ({ usage: { users: { used, limit } } });

test.each(["card", "inline"])("%s distinguishes exact capacity from exceeded capacity", variant => {
  const view = render(<UsageMeter usage={usage(1, 1)} kind="users" variant={variant} />);
  const meter = screen.getByTestId(`usage-meter-users-${variant}`);
  const text = variant === "inline" ? meter.title : meter.textContent;
  expect(text).toMatch(/at your plan limit/i);
  expect(text).not.toMatch(/over your plan limit|60 seconds/i);
  view.rerender(<UsageMeter usage={usage(2, 1)} kind="users" variant={variant} />);
  const exceeded = variant === "inline" ? meter.title : meter.textContent;
  expect(exceeded).toMatch(/over your plan limit/i);
});

test("known zero and approaching capacity remain distinct and never block an action", () => {
  const view = render(<><UsageMeter usage={usage(0, 10)} kind="users" variant="card" /><button>Add staff</button></>);
  expect(screen.getByTestId("usage-meter-users-count")).toHaveTextContent("0");
  expect(screen.queryByTestId("usage-meter-users-warn")).not.toBeInTheDocument();
  view.rerender(<><UsageMeter usage={usage(8, 10)} kind="users" variant="card" /><button>Add staff</button></>);
  expect(screen.getByTestId("usage-meter-users-warn")).toHaveTextContent("Approaching plan capacity");
  expect(screen.getByRole("button", { name: "Add staff" })).toBeEnabled();
});

test.each([undefined, null, "unknown", "1", -1, Infinity, NaN, true])("unusable count %p is not invented as zero", used => {
  render(<UsageMeter usage={usage(used, 1)} kind="users" variant="card" />);
  expect(screen.queryByTestId("usage-meter-users-card")).not.toBeInTheDocument();
});

test.each([undefined, null, 0, -1, Infinity])("existing hidden allowance %p remains hidden", limit => {
  render(<UsageMeter usage={usage(0, limit)} kind="users" variant="card" />);
  expect(screen.queryByTestId("usage-meter-users-card")).not.toBeInTheDocument();
});
