// C72: the add-horse forms leave out stall and turnout group for someone the server says may not set them.
import { renderHook, waitFor } from "@testing-library/react";
jest.mock("./api", () => ({ api: { get: jest.fn() } }));
import { api } from "./api";
import { useSetsTurnoutLocation, withoutLocation } from "./turnoutLocation";

const FIELDS = [{ key: "name" }, { key: "stall" }, { key: "turnout_group" }, { key: "turnout_schedule" }];

beforeEach(() => jest.resetAllMocks());

test("fields are left out only when the server says this person may not set location", async () => {
  api.get.mockResolvedValue({ data: { sets_location: false } });
  const { result } = renderHook(() => useSetsTurnoutLocation());
  expect(result.current).toBe(true);                                 // shown until the server answers
  await waitFor(() => expect(result.current).toBe(false));
  expect(withoutLocation(FIELDS, result.current).map((f) => f.key)).toEqual(["name", "turnout_schedule"]);
  expect(withoutLocation(FIELDS, true)).toBe(FIELDS);
});

test("an unanswered or failed read keeps the fields; the server still refuses", async () => {
  api.get.mockRejectedValue(new Error("offline"));
  const { result } = renderHook(() => useSetsTurnoutLocation());
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/capabilities"));
  expect(result.current).toBe(true);
});
