import React from "react";
import EventSectionPage from "../components/EventSectionPage";
import EventDuties, { dutyFields, validDuties } from "../components/EventDuties";
import EventResults, { validResults } from "../components/EventResults";

const sections = {
  duties: { title: "Duties and attendance", path: "/duties", valid: validDuties, project: dutyFields, View: EventDuties },
  results: { title: "Results and review", path: "/results", switch: "results", valid: validResults, View: EventResults },
};
export default function TrainingEventDutiesResults({ section }) {
  return <EventSectionPage spec={sections[section]} />;
}
