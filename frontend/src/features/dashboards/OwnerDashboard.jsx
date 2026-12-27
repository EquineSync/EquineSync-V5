import PersonalDashboard from "./PersonalDashboard";
import TrainerConnectionsCard from "../../components/TrainerConnectionsCard";
import EmergencyCareClauseApprovals from "../../components/EmergencyCareClauseApprovals";
import FindProviderLink from "../directory/FindProviderLink";

export default function OwnerDashboard() {
  return (
    <>
      <PersonalDashboard profile="owner" />
      <TrainerConnectionsCard quiet />
      {/* #1597: the emergency care clauses their barn or trainer asks them to approve. */}
      <EmergencyCareClauseApprovals />
      {/* FF-27-R004: the owner's way in to the provider directory, private workspace included (its home is this page). */}
      <FindProviderLink className="max-w-6xl mx-auto mb-8" />
    </>
  );
}
