import React from "react";
import { PageHeader } from "../components/Primitives";
import TrainerConnectionsCard from "../components/TrainerConnectionsCard";

// C72 slice c: where trainer connection notices lead. The card renders nothing while the feature is off.
export default function TrainerConnections() {
  return (
    <div data-testid="trainer-connections-page">
      <PageHeader eyebrow="Trainers" title="Trainer connections" subtitle="Trainers you look after horses for, or who look after yours." />
      <TrainerConnectionsCard />
    </div>
  );
}
