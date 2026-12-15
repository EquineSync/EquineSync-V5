// #1888, Question 1 (approved 9 Dec 2026): the care editor passes the opt-in through, so a held care-plan save is sent
// again, identically and once, after its receipt read finds the claim; without the opt-in it is only read.
import React, { useState } from "react";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import useCareEditor from "./useCareEditor";
import useProtectedDraft from "./useProtectedDraft";
import { api } from "../lib/api";
let mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" };
jest.mock("../context/AuthContext", () => ({ useAuth: () => ({ user: mockUser }) }));
jest.mock("../lib/api", () => ({ activeBarn: { get: () => null }, api: { get: jest.fn(), post: jest.fn() } }));
jest.mock("./useProtectedDraft", () => ({ __esModule: true, default: jest.fn() }));
const DATA = { sections: { turnout: { turnout_group: "Quiet paddock" } }, reason: "Bullied", effective_date: null, notify_owner: true,
  owner_copy: "Care plan updated (turnout)", owner_reviewed_version: "v7", owner_audience_user_ids: ["own"] };
let done;
function Harness({ resend }) {
  const [form, setForm] = useState({ reason: "Bullied" });
  const editor = useCareEditor({ name: "plan_change", subjectId: "horse", form, setForm, label: "Care-plan change", onSuccess: done,
    ...(resend ? { resendOnRecovery: true } : {}) });
  return <><p>{editor.error || editor.sourceError}</p><p>{editor.pending ? "pending" : "clear"}</p>
    <button disabled={editor.disabled} onClick={() => editor.execute("save", DATA)}>Save</button><button onClick={editor.check}>Check</button></>;
}
beforeAll(() => { Object.defineProperty(globalThis, "crypto", { value: require("crypto").webcrypto, configurable: true }); });
beforeEach(() => {
  mockUser = { id: "manager", role: "barn_manager", barn_id: "barn" }; done = jest.fn(); api.get.mockReset(); api.post.mockReset();
  useProtectedDraft.mockImplementation(() => ({ ready: true, preserve: jest.fn().mockResolvedValue(true), complete: jest.fn().mockResolvedValue(true), guardLeave: action => action() }));
});
const receipt = id => ({ state: "completed", adapter: "care_editor_plan_change", action: "save", request_id: id, result: { id: "cpc_1", owner_told: true } });

test.each([[true, 2], [false, 1]])("a held care-plan save is checked by its receipt read and sent again only with the opt-in (%s)", async (resend, posts) => {
  api.get.mockImplementation(path => path.startsWith("/editor-sources/")
    ? Promise.resolve({ data: { source_version: "source-1" } })
    : Promise.resolve({ data: receipt(api.post.mock.calls[0][1].request_id) }));
  api.post.mockRejectedValueOnce(new Error("Lost response")).mockImplementation((path, body) => Promise.resolve({ data: receipt(body.request_id) }));
  render(<Harness resend={resend} />);
  await waitFor(() => expect(screen.getByText("Save")).not.toBeDisabled());
  fireEvent.click(screen.getByText("Save")); await screen.findByText("pending");
  fireEvent.click(screen.getByText("Check"));
  await waitFor(() => expect(done).toHaveBeenCalledTimes(1));
  expect(api.post).toHaveBeenCalledTimes(posts);
  if (resend) expect(api.post.mock.calls[1]).toEqual(api.post.mock.calls[0]);
});
