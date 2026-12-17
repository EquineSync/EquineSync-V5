// UI projection/transport only. The server owns audience, lineage and authority.
export const PARTICIPANT_MESSAGING_ROLES = ["horse_owner", "parent", "rider"];
export const OPERATIONAL_MESSAGING_ROLES = ["admin", "barn_owner", "barn_manager", "trainer", "groom", "working_student"];
const identity = value => typeof value === "string" && value.length > 0 && Array.from(value).length <= 256;
const version = value => typeof value === "string" && /^[a-f0-9]{64}$/.test(value);
const unavailable = () => { throw new Error("The current conversation could not be verified. Refresh Messages."); };

export const conversationHref = root => `/messaging?${new URLSearchParams({ conversation: root }).toString()}`;
export function conversationTarget(search) {
  const values = new URLSearchParams(search).getAll("conversation");
  if (!values.length) return { root: null, invalid: false };
  return values.length === 1 && identity(values[0]) ? { root: values[0], invalid: false } : { root: null, invalid: true };
}
export function currentConversation(value, barn, expectedRoot = null) {
  if (!value || !identity(value.conversation_id) || value.root_message_id !== value.conversation_id || (expectedRoot !== null && value.conversation_id !== expectedRoot)
    || value.context?.barn_id !== barn || typeof value.context?.label !== "string" || !version(value.context_version)
    || !Array.isArray(value.participants) || !value.participants.every(p => typeof p?.name === "string" && typeof p?.is_self === "boolean")
    || !Array.isArray(value.messages) || !value.messages.length || value.messages.length > 201) unavailable();
  const seen = new Set();
  for (const [index, m] of value.messages.entries()) {
    if (!identity(m?.id) || seen.has(m.id) || (index === 0 ? m.id !== value.conversation_id : !seen.has(m.parent_message_id))
      || typeof m?.author?.name !== "string" || typeof m?.author?.is_self !== "boolean" || typeof m.subject !== "string" || typeof m.body !== "string" || typeof m.created_at !== "string"
      || !Array.isArray(m.attachments) || !m.attachments.every(a => identity(a?.id) && (typeof a.filename === "string" || a.withheld === true))) unavailable();
    seen.add(m.id);
  }
  if (typeof value.capabilities?.reply !== "boolean") unavailable();
  return value;
}
export function currentInbox(value, barn) {
  if (!value || value.scope !== "ordinary_addressed" || !["loaded", "empty", "context_required", "partial_page"].includes(value.state)
    || !Array.isArray(value.items) || !(value.next_cursor === null || (typeof value.next_cursor === "string" && value.next_cursor.length <= 4096))) unavailable();
  if (value.state === "context_required" && (value.items.length || value.next_cursor !== null)) unavailable();
  const seen = new Set();
  value.items.forEach(item => { currentConversation(item, barn); if (seen.has(item.conversation_id)) unavailable(); seen.add(item.conversation_id); });
  return value;
}
export function completedReply(value, root, parent) {
  if (value?.state !== "completed" || !identity(value.result?.id) || value.result.conversation_id !== root || value.result.parent_message_id !== parent
    // FF-28-R001 PR 3: "emitted" once a reply tells the conversation's other readers in the app (participant_reply_notices).
    || value.outcome !== "stored_in_app" || !["not_emitted", "emitted"].includes(value.notification?.status) || value.external_channels !== "not_requested") {
    throw new Error("The original reply receipt could not be confirmed. Keep this draft and check the action again; do not send another reply.");
  }
  return value.result;
}
export const messageTime = value => Number.isNaN(Date.parse(value)) ? "Time not recorded" : new Date(value).toLocaleString();
export function inboxError(error) {
  if ([403, 404].includes(error?.response?.status)) return "This conversation is unavailable in your current account or facility. Return to Messages or confirm your access.";
  if (error?.response?.status === 409) return "The conversation or your access changed. Refresh the current conversation before continuing.";
  return "Messages could not be loaded. Your saved input has not been submitted. Try again.";
}
export function replyDrafts(value, root) {
  if (!Array.isArray(value?.drafts) || typeof value?.has_more !== "boolean" || (value.has_more && typeof value.next_after !== "string")) unavailable();
  return value.drafts.filter(row => row.subject_id === root).map(row => {
    if (!identity(row.record_id) || !version(row.source_version) || typeof row.draft_id !== "string") unavailable();
    return row;
  });
}
