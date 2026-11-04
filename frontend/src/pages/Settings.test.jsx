import React from "react";
import { act, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import Settings from "./Settings";
import { api } from "../lib/api";

let mockUser;
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser, refreshMe: jest.fn(), logout: jest.fn() }) }));
jest.mock("../lib/api", () => ({ ...jest.requireActual("../lib/api"), api: { get: jest.fn().mockResolvedValue({ data: {} }), post: jest.fn(), put: jest.fn() } }));
jest.mock("../components/QuietHoursCard", () => ({ __esModule: true, default: () => <div data-testid="barn-clock-card" /> }));
jest.mock("../components/DelegationCard", () => ({ __esModule: true, default: () => null }));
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
  ["barn_owner", "private", false], ["barn_manager", "private", true]])("the barn clock card for %s in a %s workspace: %p", async (role, workspace, shown) => {
    mockUser = { id: "u", barn_id: "barn", role, workspace };
    await act(async () => { render(<MemoryRouter><Settings /></MemoryRouter>); });
    expect(screen.queryAllByTestId("barn-clock-card")).toHaveLength(shown ? 1 : 0);
  });
