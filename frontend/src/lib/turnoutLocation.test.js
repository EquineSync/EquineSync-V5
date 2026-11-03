// C72/C73: the add-horse forms show and send only what the server says this person may fill.
import { renderHook, waitFor } from "@testing-library/react";
jest.mock("./api", () => ({ api: { get: jest.fn() } }));
import { api } from "./api";
import { AUTHORITY_FIELD, newHorseFields, newHorsePayload, useNewHorseTurnout } from "./turnoutLocation";

const FIELDS = [{ key: "name" }, { key: "stall" }, { key: "turnout_group" }, { key: "turnout_schedule" }];

beforeEach(() => jest.resetAllMocks());

test("an owner sees no location fields, is asked the authority question, and sends neither hidden value", async () => {
  api.get.mockResolvedValue({ data: { sets_location: false, chooses_authority: true } });
  const { result } = renderHook(() => useNewHorseTurnout());
  expect(result.current).toEqual({ setsLocation: true, choosesAuthority: false });   // until the server answers
  await waitFor(() => expect(result.current.setsLocation).toBe(false));
  expect(newHorseFields(FIELDS, result.current).map((f) => f.key)).toEqual(["name", "turnout_schedule", AUTHORITY_FIELD.key]);
  expect(newHorsePayload({ name: "Pip", stall: "B4", turnout_group: "G", facility_care_authority: "true" }, result.current))
    .toEqual({ name: "Pip", facility_care_authority: "true" });
});

test("management sees location and is not asked; an answer kept in a held form is not sent", async () => {
  api.get.mockResolvedValue({ data: { sets_location: true, chooses_authority: false } });
  const { result } = renderHook(() => useNewHorseTurnout());
  await waitFor(() => expect(api.get).toHaveBeenCalled());
  expect(newHorseFields(FIELDS, result.current).map((f) => f.key)).toEqual(FIELDS.map((f) => f.key));
  expect(newHorsePayload({ name: "Pip", stall: "B4", facility_care_authority: "true" }, result.current)).toEqual({ name: "Pip", stall: "B4" });
});

test("a failed read keeps location fields; the server still refuses", async () => {
  api.get.mockRejectedValue(new Error("offline"));
  const { result } = renderHook(() => useNewHorseTurnout());
  await waitFor(() => expect(api.get).toHaveBeenCalledWith("/trainer-authority/capabilities"));
  expect(result.current).toEqual({ setsLocation: true, choosesAuthority: false });
});
