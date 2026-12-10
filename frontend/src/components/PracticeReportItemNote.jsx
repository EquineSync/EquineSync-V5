// What a practice item said when a report was made against it. The server sends the words only where the item was
// reworded since or is archived (the trainer's page still lists an archived item's text, so there the line repeats
// it). A report's private photo stays open after such a change, so the words it belongs to are shown with it.
export function PracticeReportItemNote({ report }) {
  const words = typeof report.item_text_at_report === "string" ? report.item_text_at_report.trim() : "";
  const lines = [];
  if (report.item_changed_since) lines.push("The item has changed since this report.");
  if (words) lines.push(`When this was reported, the item read: “${words}”`);
  if (lines.length === 0) return null;
  return <p className="text-[12px] text-equine-inkMuted" data-testid={`practice-report-item-note-${report.id}`}>{lines.join(" ")}</p>;
}
