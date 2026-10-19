import React from "react";
import { render, screen } from "@testing-library/react";
import { Field } from "./FormPrimitives";

test("the actual onboarding input preserves recovered numeric zero and leaves unknown blank", () => {
  const view = render(<Field label="Current stock" value={0} onChange={jest.fn()} testid="stock" />);
  expect(screen.getByTestId("stock")).toHaveValue("0");
  view.rerender(<Field label="Current stock" value={null} onChange={jest.fn()} testid="stock" />);
  expect(screen.getByTestId("stock")).toHaveValue("");
});
