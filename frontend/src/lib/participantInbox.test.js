import { conversationTarget, conversationHref, currentConversation, currentInbox } from "./participantInbox";
const dto = root => ({ conversation_id: root, root_message_id: root, context: { barn_id: "barn", label: "Current" }, context_version: "a".repeat(64), participants: [], messages: [{ id: root, author: { name: "Author", is_self: false }, subject: "Subject", body: "Body", created_at: "2026-10-19T01:00:00Z", attachments: [] }], capabilities: { reply: false } });
test.each([1,128,129,256])("root bound counts%i Unicode codepoints without normalization", count => {
 const root = "🐴".repeat(count); expect(conversationTarget("?"+new URLSearchParams({ conversation: root })).root).toBe(root);
 expect(currentConversation(dto(root),"barn",root).conversation_id).toBe(root);
 expect(currentInbox({ scope:"ordinary_addressed",state:"loaded",items:[dto("ascii"),dto(root)],next_cursor:null },"barn").items).toHaveLength(2);
 expect(conversationHref(root)).toBe("/messaging?"+new URLSearchParams({conversation:root}));
});
test.each(["x".repeat(257),"🐴".repeat(257)])("257-codepoint identifier is held without changing it", root => {
 expect(conversationTarget("?"+new URLSearchParams({ conversation:root })).invalid).toBe(true); expect(()=>currentConversation(dto(root),"barn",root)).toThrow();
});
test("FF-31-R002 PR C: a withheld file's placeholder is a valid attachment; a file with neither a name nor the placeholder is not", () => {
 const withFiles = attachments => ({ ...dto("root"), messages: [{ ...dto("root").messages[0], attachments }] });
 expect(currentConversation(withFiles([{ id: "f", withheld: true }]), "barn", "root").messages[0].attachments).toEqual([{ id: "f", withheld: true }]);
 expect(currentConversation(withFiles([{ id: "f", filename: "plan.pdf" }, { id: "g", withheld: true }]), "barn", "root").messages[0].attachments).toHaveLength(2);
 expect(() => currentConversation(withFiles([{ id: "f" }]), "barn", "root")).toThrow();
 expect(() => currentConversation(withFiles([{ id: "f", withheld: "yes" }]), "barn", "root")).toThrow();
});
