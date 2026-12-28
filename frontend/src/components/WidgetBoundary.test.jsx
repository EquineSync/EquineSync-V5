// FF-01-R006 (R006-1b), the lead (23 Nov 2026): a widget that throws while rendering says it could not be shown
// (G-172, 27 Dec 2026: "{What} could not be shown. Try again."), with Try again, and the others still render; the
// error is never silent. A widget whose own read fails keeps the failed-read words, which ask the person to check
// their connection. Try again mounts a widget afresh, so its own read starts again. Where the data is held above the
// widget, it stays out until a new answer arrives, so the old answer is never drawn into the same throw again.
import React, { useEffect } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
import { api } from "../lib/api";
import useWidgetRead, { listOf } from "../hooks/useWidgetRead";
import ReadProblem from "./ReadProblem";
import WidgetBoundary from "./WidgetBoundary";

let mockThrows;
let mounts;
function Fragile() {
  useEffect(() => { mounts += 1; }, []);
  if (mockThrows) throw new Error("an answer this widget cannot draw");
  return <div data-testid="fragile">Drawn</div>;
}
// A widget whose answer is held above it: it cannot draw an answer that starts "bad".
function Draws({ answer }) {
  if (answer.startsWith("bad")) throw new Error(`cannot draw ${answer}`);
  return <div data-testid="drawn">{answer}</div>;
}
// A widget with its own read, as each of the four cards has: it cannot draw a row marked poison.
function Reads() {
  const [read] = useWidgetRead("/fragile-rows", listOf);
  if (read.status !== "answered") return null;
  if (read.rows.some((row) => row.poison)) throw new Error("a row this widget cannot draw");
  return <div data-testid="rows">{read.rows.length} rows</div>;
}
// A widget with its own read that says so in ReadProblem's words when the read fails, as each card does.
function ReadsAndSays() {
  const [read, reload] = useWidgetRead("/fragile-rows", listOf);
  if (read.status === "failed") {
    return <ReadProblem kind="failed" what="Fragile rows" testid="fragile" onRetry={reload} retrying={read.retrying} />;
  }
  return read.status === "answered" ? <div data-testid="rows">{read.rows.length} rows</div> : null;
}

let logged;
beforeEach(() => {
  mockThrows = true;
  mounts = 0;
  api.get.mockReset();
  logged = jest.spyOn(console, "error").mockImplementation(() => {});
});
afterEach(() => { logged.mockRestore(); });
const reports = () => logged.mock.calls.filter(([first]) => first === "FragileCard could not be shown").length;

const tree = (props = {}) => (
  <div>
    <WidgetBoundary name="FragileCard" what="Fragile rows" testid="fragile-boundary" {...props}><Fragile /></WidgetBoundary>
    <div data-testid="neighbour">Still here</div>
  </div>);
const held = (answer, props = {}) => (
  <WidgetBoundary name="FragileCard" what="Fragile rows" testid="fragile-boundary" resetKey={answer} {...props}>
    <Draws answer={answer} />
  </WidgetBoundary>);

const UNSHOWN = "Fragile rows could not be shown. Try again.";
const CHECK_CONNECTION = "Fragile rows could not be loaded. Check your connection before assuming there are none.";

test("a widget that throws while rendering says it could not be shown, with Try again; the others still render", () => {
  render(tree());
  const failed = screen.getByTestId("fragile-boundary-read-failed");
  expect(within(failed).queryByText(UNSHOWN)).toBeInTheDocument();
  expect(failed).not.toHaveTextContent("Check your connection");
  expect(within(failed).getByRole("button", { name: "Try again" })).toBeEnabled();
  expect(screen.getByTestId("neighbour")).toHaveTextContent("Still here");
});

test("a widget whose own read fails, inside the boundary, still asks to check the connection", async () => {
  api.get.mockRejectedValueOnce({ response: { status: 500 } });
  await act(async () => {
    render(
      <WidgetBoundary name="FragileCard" what="Fragile rows" testid="fragile-boundary">
        <ReadsAndSays />
      </WidgetBoundary>);
  });
  const failed = screen.getByTestId("fragile-read-failed");
  expect(within(failed).queryByText(CHECK_CONNECTION)).toBeInTheDocument();
  expect(within(failed).getByRole("button", { name: "Try again" })).toBeInTheDocument();
  expect(screen.queryByTestId("fragile-boundary-read-failed")).not.toBeInTheDocument();
  expect(reports()).toBe(0);
});

test("the error is reported once with the widget's name, never silent", () => {
  render(tree());
  expect(logged).toHaveBeenCalledWith("FragileCard could not be shown", expect.any(Error));
  expect(reports()).toBe(1);
});

test("Try again mounts the widget afresh, and a good answer then recovers it", () => {
  mockThrows = false;
  const view = render(tree());
  expect(mounts).toBe(1);
  mockThrows = true;
  view.rerender(tree());   // it throws on an update, after it was mounted
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
  mockThrows = false;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(screen.getByTestId("fragile")).toHaveTextContent("Drawn");
  expect(mounts).toBe(2);   // a new mount, never the old one drawn again
});

test("Try again makes a widget's own read start again, as each card's does", async () => {
  api.get.mockResolvedValueOnce({ data: { items: [{ id: "a", poison: true }] } })
    .mockResolvedValueOnce({ data: { items: [{ id: "a" }] } });
  await act(async () => {
    render(<WidgetBoundary name="FragileCard" what="Fragile rows" testid="fragile-boundary"><Reads /></WidgetBoundary>);
  });
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
  expect(api.get).toHaveBeenCalledTimes(1);
  await act(async () => { fireEvent.click(screen.getByRole("button", { name: "Try again" })); });
  expect(api.get).toHaveBeenCalledTimes(2);
  expect(screen.getByTestId("rows")).toHaveTextContent("1 rows");
});

test("where the data is held above, Try again asks for it again and the old answer is never drawn again", () => {
  const onRetry = jest.fn();
  const view = render(held("bad", { onRetry }));
  expect(reports()).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(onRetry).toHaveBeenCalledTimes(1);
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
  expect(reports()).toBe(1);   // the same answer was not drawn into the same throw
  view.rerender(held("good", { onRetry }));
  expect(screen.getByTestId("drawn")).toHaveTextContent("good");
});

test("while the data is on its way again, Try again waits and says so", () => {
  render(held("bad", { onRetry: jest.fn(), retrying: true }));
  expect(screen.getByRole("button", { name: "Trying again…" })).toBeDisabled();
  expect(within(screen.getByTestId("fragile-boundary-read-failed")).queryByText(UNSHOWN)).toBeInTheDocument();
});

test("a healthy widget whose new answer throws is reported once, not twice", () => {
  const view = render(held("good"));
  view.rerender(held("bad"));
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
  expect(reports()).toBe(1);
});

test("a newer answer that still throws is tried once; the same answer is never drawn again", () => {
  const view = render(held("bad"));
  view.rerender(held("bad again"));
  expect(reports()).toBe(2);
  view.rerender(held("bad again"));
  expect(reports()).toBe(2);
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
});

test("a new answer brings the widget back without Try again", () => {
  const view = render(held("bad"));
  view.rerender(held("good"));
  expect(screen.getByTestId("drawn")).toHaveTextContent("good");
  expect(screen.queryByTestId("fragile-boundary-read-failed")).not.toBeInTheDocument();
});

test("the page is told when a widget is caught, and which answer it could not draw", () => {
  const onCaught = jest.fn();
  render(held("bad", { onCaught }));
  expect(onCaught).toHaveBeenCalledTimes(1);
  expect(onCaught).toHaveBeenCalledWith("bad");
});

test("a card that throws again after Try again stays failed, and is reported once more", () => {
  render(tree());
  expect(reports()).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));   // it still throws
  expect(screen.getByTestId("fragile-boundary-read-failed")).toBeInTheDocument();
  expect(reports()).toBe(2);
});
