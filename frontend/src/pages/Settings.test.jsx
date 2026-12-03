import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Settings from "./Settings";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn(), logout: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn().mockResolvedValue({ data: {} }), post: jest.fn(), put: jest.fn() } }));
jest.mock("../components/QuietHoursCard", () => ({ __esModule: true, default: () => <div data-testid="barn-clock-card" /> }));
jest.mock("../components/DelegationCard", () => ({ __esModule: true, default: ({ offersOnly }) => <div data-testid="delegation-card-mock" data-offers-only={offersOnly ? "yes" : "no"} /> }));
jest.mock("../components/BarnGrantsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/TrainingProgramRunnersCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/HorseSharingCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/BarnJoinRequestsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/GuardianAuthorityPanel", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/NotificationPrefsCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/MyQuietHoursCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/OwnerUpdateEmailCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/SmsProofCard", () => ({ __esModule: true, default: () => null }));
jest.mock("../components/PushProofCard", () => ({ __esModule: true, default: () => null }));

beforeEach(() => { api.get.mockResolvedValue({ data: {} }); });

test.each([["admin", "barn", true], ["barn_owner", "barn", true], ["barn_manager", "barn", true], ["trainer", "barn", false], ["parent", "barn", false],
  ["barn_owner", "acct_owner_1", false], ["barn_manager", "acct_owner_1", false]])("the barn clock card for %s on %s: %p", async (role, barn_id, shown) => {
    mockUser = { id: "u", barn_id, role };
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    expect(screen.queryAllByTestId("barn-clock-card")).toHaveLength(shown ? 1 : 0);
  });

// FF-04-R004 PR 2: the five roles that had the card keep it as it was; everyone else may be offered a delegation (a
// barn owner is in the card's "To" list), so they get the card in its offers-only form, which shows only while offers
// are on and they have one.
test.each([["admin", "no"], ["barn_manager", "no"], ["trainer", "no"], ["groom", "no"], ["working_student", "no"],
  ["barn_owner", "yes"], ["horse_owner", "yes"], ["rider", "yes"], ["parent", "yes"]])("the delegation card for %s, offers only: %s", async (role, offersOnly) => {
    mockUser = { id: "u", barn_id: "barn", role };
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    const cards = screen.getAllByTestId("delegation-card-mock");
    expect(cards).toHaveLength(1);
    expect(cards[0]).toHaveAttribute("data-offers-only", offersOnly);
  });
