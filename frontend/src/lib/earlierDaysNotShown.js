// G-062: GET /tasks/today lists at most 500 open tasks from earlier barn days, the newest, and says how many older ones
// it left out (`earlier_days_not_shown`, task_engine.today_view). Today and "Assigned to you" both read that answer.
// Anything but a whole number above 0 (an older server sends no such field) shows nothing.
export const olderNotShown = (day) => {
  const count = day && typeof day === "object" ? day.earlier_days_not_shown : undefined;
  return Number.isInteger(count) && count > 0 ? count : 0;
};

const many = (count) => count.toLocaleString("en-US");

export const todayOlderLine = (count) => (count === 1
  ? "1 older open task is not shown."
  : `${many(count)} older open tasks are not shown.`);

export const assignedOlderLine = (count) => (count === 1
  ? "1 older open task at this barn is not shown here."
  : `${many(count)} older open tasks at this barn are not shown here.`);
