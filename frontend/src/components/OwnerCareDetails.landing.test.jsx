// FF-06-R003: the history's vet entries open on the Health section, which a link finds by its id.
import React from "react";
import { render } from "@testing-library/react";
import { OwnerCareSection } from "./OwnerCareDetails";

test("the Health section is the care-health landing", () => {
  const { container } = render(<OwnerCareSection name="health" sections={{ health: { vet_records_recent: [{ id: "v1", title: "Coggins" }] } }} />);
  expect(container.querySelector("#care-health")).toHaveAttribute("data-testid", "owner-care-detail-Health");
});

test("no other section takes the landing", () => {
  const { container } = render(<OwnerCareSection name="turnout" sections={{ turnout: { schedule: "AM" } }} />);
  expect(container.querySelector("#care-health")).toBeNull();
});
