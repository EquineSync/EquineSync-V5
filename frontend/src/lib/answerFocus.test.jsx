// FF-30-R002 PR B: focus a card placed itself is marked only while it stays there.
import React from "react";
import { render, screen } from "@testing-library/react";
import { focusDropped, placeFocus } from "./answerFocus";

test("a placed focus reads as the card's until it leaves; then the same element focused by the person is theirs", () => {
  render(<><p tabIndex={-1}>Line</p><button type="button">Elsewhere</button></>);
  const line = screen.getByText("Line");
  placeFocus(line);
  expect(line).toHaveFocus();
  expect(focusDropped()).toBe(true);
  screen.getByRole("button", { name: "Elsewhere" }).focus();
  expect(line.hasAttribute("data-focus-placed")).toBe(false);
  line.focus();                       // the person, e.g. a screen reader's cursor, comes back to the line
  expect(focusDropped()).toBe(false);
});

test("placing focus never scrolls: the line is in the card the person just acted on", () => {
  render(<p tabIndex={-1}>Line</p>);
  const line = screen.getByText("Line");
  const focus = jest.spyOn(line, "focus");
  placeFocus(line);
  expect(focus.mock.calls).toEqual([[{ preventScroll: true }]]);
  focus.mockRestore();
});
