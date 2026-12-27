// G-067: a task shared with another family's horse. Its note was typed once for every horse on it, so the server
// sends notes_state "shared_task" in place of the note (core/care_note_release.SHARED_TASK): the owner is told there
// is a note, never what it says.
export const SHARED_TASK = "shared_task";
export const SHARED_TASK_NOTE = "The barn recorded a note on a task shared with other horses. Ask the barn about it.";
