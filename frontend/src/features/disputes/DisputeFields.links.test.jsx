// LinksEditor (DisputeFields): Remove can take the row it is in off the page, and the browser then drops focus to the
// page. Rows are keyed by place, so the one taken off the page is the last; focus goes to the row now in the removed
// row's place, or the one before it, or to Link a record once no row is left.
import React, { useState } from "react";
import { fireEvent, render, screen, within } from "@testing-library/react";
import { LinksEditor } from "./DisputeFields";
import { LINK_TYPES } from "./disputeWords";

function Editor({ ids }) {
  const [links, setLinks] = useState(ids.map((id) => ({ type: LINK_TYPES[0][0], id })));
  return <LinksEditor value={links} onChange={setLinks} testid="links" />;
}
const press = (control) => { control.focus(); fireEvent.click(control); };   // as a keyboard does: it has focus when it is pressed
const removes = () => within(screen.getByTestId("links")).getAllByRole("button", { name: "Remove" });
const ids = () => within(screen.getByTestId("links")).queryAllByRole("textbox").map((field) => field.value);

test.each([
  ["the last of three", 2, ["a", "b"], 1],
  ["the first of three", 0, ["b", "c"], 0],
  ["the middle of three", 1, ["a", "c"], 1],
])("Remove on %s: focus goes to the row now in its place, or the one before it", (_, at, left, focused) => {
  render(<Editor ids={["a", "b", "c"]} />);
  press(removes()[at]);
  expect(ids()).toEqual(left);
  expect(screen.getByTestId(`links-type-${focused}`)).toHaveFocus();
});

test("after Remove, typing in a row's record reference keeps focus in that field: the move happens once", () => {
  render(<Editor ids={["a", "b", "c"]} />);
  press(removes()[2]);
  const field = screen.getByTestId("links-id-0");
  field.focus();
  fireEvent.change(field, { target: { value: "a2" } });
  expect(ids()).toEqual(["a2", "b"]);
  expect(field).toHaveFocus();
});

test("Remove on the only row: focus goes to Link a record", () => {
  render(<Editor ids={["a"]} />);
  press(removes()[0]);
  expect(ids()).toEqual([]);
  expect(screen.getByTestId("links-add")).toHaveFocus();
});
