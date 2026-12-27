// The public Terms of Service and Privacy Policy pages. People agree to the version each page shows, so neither page
// may call its own text a draft (the notice came off with version 2026-12-27).
import React from "react";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import LegalPage from "./LegalPage";
import { LEGAL_DOCS } from "../lib/legalVersions";

test.each(["terms", "privacy"])("the %s page shows its version alone, with no draft notice", (doc) => {
  render(<MemoryRouter><LegalPage doc={doc} /></MemoryRouter>);
  const title = screen.getByRole("heading", { level: 1, name: LEGAL_DOCS[doc].title });
  const version = screen.getByTestId(`legal-${doc}-version`);
  expect(version.textContent).toBe(`Version ${LEGAL_DOCS[doc].version}`);
  // Title, version, section 1, with nothing in between: a notice in any other words fails here.
  expect(title.nextElementSibling).toBe(version);
  expect(version.nextElementSibling.firstElementChild.textContent).toMatch(/^1\. /);
  expect(screen.queryByTestId(`legal-${doc}-draft-notice`)).toBeNull();
  expect(screen.getByTestId(`legal-${doc}`)).not.toHaveTextContent(/legal review|draft pending|binding version/i);
});

test("the Privacy Policy still says who to contact, in both places that name the address", () => {
  render(<MemoryRouter><LegalPage doc="privacy" /></MemoryRouter>);
  expect(screen.getByText("EquineSync is the data controller for the personal data described here. Contact: support@equine-sync.com.")).toBeInTheDocument();
  expect(screen.getByText("Privacy questions and requests: support@equine-sync.com. Website: www.equine-sync.com.")).toBeInTheDocument();
});
