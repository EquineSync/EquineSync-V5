// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a widget that throws while rendering shows its own failed-read state,
// with Try again, and the others still render; Try again remounts it (so it reads again); the error is never silent.
import React, { useEffect } from "react";
import { fireEvent, render, screen } from "@testing-library/react";
import WidgetBoundary from "./WidgetBoundary";

let mockThrows;
let mounts;
function Fragile() {
  useEffect(() => { mounts += 1; }, []);
  if (mockThrows) throw new Error("an answer this widget cannot draw");
  return <div data-testid="fragile">Drawn</div>;
}
let logged;
beforeEach(() => {
  mockThrows = true;
  mounts = 0;
  logged = jest.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => { logged.mockRestore(); });

const show = (props = {}) => render(
  <div>
    <WidgetBoundary name="FragileCard" what="Fragile rows" testid="fragile-boundary" {...props}><Fragile /></WidgetBoundary>
    <div data-testid="neighbour">Still here</div>
  </div>);

test("a widget that throws while rendering shows its failed-read state, and the others still render", () => {
  show();
  expect(screen.getByTestId("fragile-boundary-read-failed"))
    .toHaveTextContent("Fragile rows could not be loaded. Check your connection before assuming there are none.");
  expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.getByTestId("neighbour")).toHaveTextContent("Still here");
});

test("the error is reported with the widget's name, never silent", () => {
  show();
  expect(logged).toHaveBeenCalledWith("FragileCard could not be shown", expect.any(Error));
});

test("Try again remounts the widget, so a good answer then recovers it", () => {
  const onRetry = jest.fn();
  show({ onRetry });
  mockThrows = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByTestId("fragile")).toHaveTextContent("Drawn");
  expect(onRetry).toHaveBeenCalledTimes(1);
  expect(mounts).toBe(1);   // mounted afresh after the throw, so its own read starts again
});

test("a new answer (resetKey) brings the widget back without Try again", () => {
  const view = show({ resetKey: "first" });
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
  mockThrows = false;
  view.rerender(
    <div>
      <WidgetBoundary name="FragileCard" what="Fragile rows" testid="fragile-boundary" resetKey="second"><Fragile /></WidgetBoundary>
      <div data-testid="neighbour">Still here</div>
    </div>);
  expect(screen.getByTestId("fragile")).toHaveTextContent("Drawn");
});
