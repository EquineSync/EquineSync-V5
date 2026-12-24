// FF-28-R008: "Blocked People" on Settings (Identity's answer on #1672, 7733470436). Adults only, and dormant: it shows
// nothing while GET /contact-blocks answers 404 (COMMS_FEATURES without contact_blocks), as MyQuietHoursCard does.
import React from "react";
import fs from "fs";
import path from "path";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import BlockedPeopleCard from "./BlockedPeopleCard";
import { api } from "../lib/api";

jest.mock("../lib/api", () => ({ api: { get: jest.fn() } }));
let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));

const refused = (status) => Object.assign(new Error("refused"), { response: { status, data: { detail: "x" } } });
const settle = async () => { await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };
const show = () => render(<MemoryRouter><BlockedPeopleCard /></MemoryRouter>);

beforeEach(() => {
  jest.clearAllMocks();
  mockUser = { id: "u-owner", role: "horse_owner", minor_status: "adult" };
});

test("an adult sees the card, with a link to the people they've blocked", async () => {
  api.get.mockResolvedValue({ data: { blocks: [], complete: true, barn: "Synthetic barn" } });
  show();
  await settle();
  expect(api.get).toHaveBeenCalledWith("/contact-blocks");
  expect(screen.getByRole("heading", { name: "Blocked People" })).toBeInTheDocument();
  expect(screen.getByText(/Someone you block can't start a conversation or reply to you/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "See who you've blocked" })).toHaveAttribute("href", "/settings/blocked-people");
});

test.each([[404], [403]])("the card shows nothing when the list answers %i (switched off, or not for this account)",
  async (status) => {
    api.get.mockRejectedValue(refused(status));
    const { container } = show();
    await settle();
    expect(container).toBeEmptyDOMElement();
  });

test("a list that can't be read still offers the page, which says why", async () => {
  api.get.mockRejectedValue(refused(503));
  show();
  await settle();
  expect(screen.getByRole("link", { name: "See who you've blocked" })).toBeInTheDocument();
});

test.each([
  ["a minor's account", { id: "u-teen", role: "rider", minor_status: "minor_13_to_17" }],
  ["a rider with no age on file", { id: "u-rider", role: "rider" }],
])("%s never sees the card, and nothing is read", async (_, user) => {
  mockUser = user;
  api.get.mockResolvedValue({ data: { blocks: [], complete: true, barn: "Synthetic barn" } });   // were it read
  const { container } = show();
  await settle();
  expect(container).toBeEmptyDOMElement();
  expect(api.get).not.toHaveBeenCalled();
});

test("Settings shows the card right after your quiet hours, and App.js routes its page under /settings", () => {
  const settings = fs.readFileSync(path.join(__dirname, "..", "pages", "Settings.jsx"), "utf8");
  expect(settings).toMatch(/<MyQuietHoursCard \/>\s*(?:\{\/\*[^]*?\*\/\}\s*)?<BlockedPeopleCard \/>/);
  const app = fs.readFileSync(path.join(__dirname, "..", "App.js"), "utf8");
  expect(app).toContain('<Route path="/settings/blocked-people" element={permit(<BlockedPeople />, BN17D_DIRECT_ROUTE_ROLES.accountSettings)} />');
});
