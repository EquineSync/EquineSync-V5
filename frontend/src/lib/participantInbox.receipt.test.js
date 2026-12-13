// FF-28-R001 PR 3 (COMMS_FEATURES=participant_reply_notices): a reply's receipt says whether the conversation's other
// readers were told in the app ("emitted") or not ("not_emitted", with a reason). Either confirms the stored reply;
// anything else is not a receipt this page can confirm.
import { completedReply } from "./participantInbox";

const receipt = (notification) => ({ state: "completed", result: { id: "reply-1", conversation_id: "root", parent_message_id: "root" },
  outcome: "stored_in_app", notification, external_channels: "not_requested" });

test("a reply whose readers were told is confirmed", () => {
  expect(completedReply(receipt({ status: "emitted" }), "root", "root")).toEqual({ id: "reply-1", conversation_id: "root", parent_message_id: "root" });
});

test.each([["participant_reply_stored_only"], ["no_other_reader"], ["notice_not_queued"]])(
  "a reply stored without telling anyone (%s) is confirmed, as before", (reason) => {
    expect(completedReply(receipt({ status: "not_emitted", reason }), "root", "root").id).toBe("reply-1");
  });

test.each([[{ status: "sent" }], [{ status: "emailed" }], [undefined], [{}]])("any other notice status (%j) is not confirmed", (notification) => {
  expect(() => completedReply(receipt(notification), "root", "root")).toThrow("The original reply receipt could not be confirmed.");
});
