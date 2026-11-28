import React from "react";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount, riderAgeUnknown } from "../lib/billingAccess";
import EventSectionPage from "../components/EventSectionPage";
import EventTransport, { validTransport } from "../components/EventTransport";
import EventEstimates, { estimateFields, validEstimate } from "../components/EventEstimates";
import EventItinerary, { validItinerary } from "../components/EventItinerary";

const sections = {
  transport: { title: "Transport and stabling", path: "/logistics", View: EventTransport, valid: validTransport },
  costs: { title: "Event cost estimates", path: "/estimate", View: EventEstimates, valid: validEstimate, project: estimateFields },
  itinerary: { title: "Event itinerary", path: "/itinerary", View: EventItinerary, valid: validItinerary },
};
export default function TrainingEventTravel({ section }) {
  const { user } = useAuth();
  return <EventSectionPage spec={sections[section]} allowed={section !== "costs" || (!isMinorAccount(user) && !riderAgeUnknown(user))} />;
}
