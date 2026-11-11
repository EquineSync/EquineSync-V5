import React from "react";
import { render, screen } from "@testing-library/react";
import ReviewStep from "./ReviewStep";
import { api } from "../../lib/api";

jest.mock("../../lib/api", () => ({ api: { get: jest.fn() } }));

test.each([[false, "Time zone not set"], [true, "America/New_York"], [undefined, "America/New_York"]])(
  "the last setup screen doesn't state a zone nobody chose (stored: %p)", async (stored, shown) => {
    api.get.mockImplementation(async (path) => ({ data: path === "/barn" ? { name: "Barn", facility_type: "boarding", timezone: "America/New_York", timezone_stored: stored } : [] }));
    render(<ReviewStep />);
    expect(await screen.findByText(new RegExp(shown))).toBeInTheDocument();
  });
