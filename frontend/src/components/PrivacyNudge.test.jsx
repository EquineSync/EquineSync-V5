import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import PrivacyNudge from "./PrivacyNudge";

const renderNudge = (props) => render(
  <MemoryRouter>
    <PrivacyNudge {...props} />
  </MemoryRouter>,
);

test("links to location sharing and privacy settings, as a note that never blocks the form", () => {
  renderNudge({ context: "invite" });
  const note = screen.getByRole("note");
  expect(note).toHaveAttribute("data-testid", "privacy-nudge-invite");
  expect(screen.getByTestId("privacy-nudge-locations")).toHaveAttribute("href", "/barn-locations");
  expect(screen.getByTestId("privacy-nudge-settings")).toHaveAttribute("href", "/settings");
  expect(note).toHaveTextContent(/location sharing is on/i);
  expect(note).toHaveTextContent(/grants its owner controls/i);
});

test("each connected-user context gets its own wording", () => {
  const { unmount } = renderNudge({ context: "leasee" });
  expect(screen.getByRole("note")).toHaveTextContent(/lessee sees this horse's care records/i);
  unmount();
  renderNudge({ context: "ledger" });
  expect(screen.getByRole("note")).toHaveTextContent(/material care history cannot be hidden/i);
});
