// The export hands over a file, so these cover what the file is and when it is
// withheld: the identity that asked must still hold when the answer arrives.
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
jest.mock("sonner", () => ({ toast: { success: jest.fn(), error: jest.fn() } }));
const scope = { capture: () => () => true, requestConfig: {}, locked: false };
jest.mock("../hooks/useOperationalRecovery", () => ({ useOperationalContext: () => scope }));
jest.mock("./Primitives", () => ({ Card: ({ children, ...rest }) => <div {...rest}>{children}</div> }));

import { api } from "../lib/api";
import AccountDataExport from "./AccountDataExport";

const PAYLOAD = {
  generated_at: "2026-11-11T09:30:00+00:00",
  account: { id: "u_1", email: "rider@example.com" },
  owners: [],
  note: "This export covers records referencing your account id or email within your barn.",
};

let saved;
let clicks;

beforeEach(() => {
  jest.clearAllMocks();
  scope.capture = () => () => true;
  scope.locked = false;
  saved = [];
  clicks = 0;
  global.URL.createObjectURL = jest.fn((blob) => { saved.push(blob); return "blob:export"; });
  global.URL.revokeObjectURL = jest.fn();
  jest.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function () {
    clicks += 1;
    saved.push({ download: this.download, href: this.href });
  });
});

afterEach(() => { jest.restoreAllMocks(); });

test("downloads the account's own records, named for the day the server built them", async () => {
  api.get.mockResolvedValue({ data: PAYLOAD });
  render(<AccountDataExport />);
  expect(api.get).not.toHaveBeenCalled();

  fireEvent.click(screen.getByTestId("account-data-export-download"));

  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/account/export", {}));
  await waitFor(() => expect(clicks).toBe(1));
  expect(saved.some((entry) => entry.download === "equinesync-my-data-2026-11-11.json")).toBe(true);
  expect(global.URL.revokeObjectURL).toHaveBeenCalledWith("blob:export");
  // The card repeats the server's own statement of coverage rather than its own.
  expect(await screen.findByTestId("account-data-export-receipt")).toHaveTextContent(PAYLOAD.note);
  expect(screen.queryByTestId("account-data-export-notice")).toBeNull();
});

test("hands over nothing when the account or barn changed while the export was being built", async () => {
  api.get.mockResolvedValue({ data: PAYLOAD });
  scope.capture = () => () => false;
  render(<AccountDataExport />);

  fireEvent.click(screen.getByTestId("account-data-export-download"));

  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(clicks).toBe(0);
  expect(global.URL.createObjectURL).not.toHaveBeenCalled();
  expect(screen.queryByTestId("account-data-export-receipt")).toBeNull();
});

test("an incomplete answer is refused rather than saved as a file", async () => {
  api.get.mockResolvedValue({ data: { note: "no account section" } });
  render(<AccountDataExport />);

  fireEvent.click(screen.getByTestId("account-data-export-download"));

  expect(await screen.findByTestId("account-data-export-notice")).toHaveTextContent("Nothing was changed");
  expect(clicks).toBe(0);
});

test("a refused session says to sign in again, and saves no file", async () => {
  api.get.mockRejectedValue({ response: { status: 401 } });
  render(<AccountDataExport />);

  fireEvent.click(screen.getByTestId("account-data-export-download"));

  expect(await screen.findByTestId("account-data-export-notice")).toHaveTextContent("Sign in again");
  expect(clicks).toBe(0);
});

test("two clicks ask once, so one click leaves one audit row", async () => {
  let release;
  api.get.mockReturnValue(new Promise((resolve) => { release = () => resolve({ data: PAYLOAD }); }));
  render(<AccountDataExport />);

  const button = screen.getByTestId("account-data-export-download");
  fireEvent.click(button);
  fireEvent.click(button);
  release();

  await waitFor(() => expect(clicks).toBe(1));
  expect(api.get).toHaveBeenCalledTimes(1);
});
