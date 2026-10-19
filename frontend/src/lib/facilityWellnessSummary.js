// Display only a verified full-roster average; preserve clinical unknowns.
export function facilityWellnessDisplay(summary, failed = false) {
  const unavailable = { value: "Unavailable", caption: "Wellness summary unavailable" };
  if (failed || !summary?.wellness_summary) return unavailable;
  const p = summary.wellness_summary;
  if (p.status === "review_required") {
    return { value: "Needs review", caption: "Wellness summary could not be verified" };
  }
  const fields = ["total_horses", "observed_horses", "recorded_scores", "unrecorded_scores", "invalid_scores"];
  if (!fields.every(key => Number.isInteger(p[key]) && p[key] >= 0)
      || p.total_horses !== summary.total_horses || p.roster_complete !== true
      || p.observed_horses !== p.total_horses
      || p.recorded_scores + p.unrecorded_scores + p.invalid_scores !== p.observed_horses
      || p.invalid_scores !== 0) return unavailable;
  if (p.status === "empty" && p.total_horses === 0) {
    return { value: "Not recorded", caption: "No horses in this facility" };
  }
  if (p.status === "not_recorded" && p.total_horses > 0 && p.recorded_scores === 0) {
    return { value: "Not recorded", caption: "No wellness scores recorded" };
  }
  if (p.status === "partial" && p.recorded_scores > 0 && p.unrecorded_scores > 0) {
    return { value: "Incomplete", caption: `${p.recorded_scores} of ${p.total_horses} horses have recorded scores` };
  }
  if (p.status === "ready" && p.total_horses > 0 && p.unrecorded_scores === 0
      && typeof summary.avg_wellness === "number" && Number.isFinite(summary.avg_wellness)
      && summary.avg_wellness >= 0 && summary.avg_wellness <= 100) {
    return { value: summary.avg_wellness, caption: "0–100 score" };
  }
  return unavailable;
}
