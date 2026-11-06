// FF-46-R009 part C: the /service-provider/horses page (where a handover's acceptance notice lands the successor).
// Shared horses come from the operating center; earlier records show only under horses with an accepted handover.
import React from "react";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import ProviderHorses from "./ProviderHorses";
import routes from "./__fixtures__/provider_visit_routes.json";
import { api } from "../lib/api";

jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn() } }));
let mockCurrent = true;
const mockContext = { capture: () => () => mockCurrent, requestConfig: {} };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => mockContext }));
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: { id: "pvs-free", role: "farrier" } }) }));

const refused = (status) => Object.assign(new Error(`Request failed with status code ${status}`), { response: { status } });
const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const show = () => render(<MemoryRouter><ProviderHorses /></MemoryRouter>);

beforeEach(() => { jest.clearAllMocks(); mockCurrent = true; });

test("lists shared horses and shows earlier records only where an accepted handover reaches", async () => {
  api.get.mockImplementation((url) => {
    if (url === "/service-provider/operating-center") return Promise.resolve({ data: routes.center });
    if (url.includes("/predecessor-records")) {
      return url.includes("pvs-h2") ? Promise.resolve({ data: routes.predecessor_records }) : Promise.reject(refused(404));
    }
    return Promise.reject(new Error(`unexpected ${url}`));
  });
  show();
  expect(await screen.findByTestId("provider-horses")).toHaveTextContent("Horse records");
  expect(await screen.findByTestId("provider-predecessor-records-pvs-h2")).toHaveTextContent(routes.predecessor_records.horse_name);
  await settle();
  expect(screen.queryByTestId("provider-predecessor-records-pvs-h1")).toBeNull();   // no handover there
});

test("an empty roster says nothing is shared yet", async () => {
  api.get.mockResolvedValue({ data: { shared_horses: [], entitlements: {} } });
  show();
  expect(await screen.findByTestId("provider-horses-empty")).toHaveTextContent("No horses are shared with you yet");
});

test("a failed center read shows an error with a retry", async () => {
  api.get.mockRejectedValueOnce(new Error("boom"));
  show();
  expect(await screen.findByText("Shared horses unavailable")).toBeInTheDocument();
  expect(screen.getByText("Try again")).toBeInTheDocument();
});
