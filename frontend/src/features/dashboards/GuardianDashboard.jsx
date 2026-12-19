import PersonalDashboard from "./PersonalDashboard";
import GuardianContactRestrictions from "../../components/GuardianContactRestrictions";
import TrainerConnectionsCard from "../../components/TrainerConnectionsCard";
import EmergencyCareClauseApprovals from "../../components/EmergencyCareClauseApprovals";

export default function GuardianDashboard() {
  return (
    <>
      <PersonalDashboard profile="guardian" />
      <GuardianContactRestrictions />
      <TrainerConnectionsCard quiet />
      {/* #1597: the emergency care clauses their barn or trainer asks them to approve. */}
      <EmergencyCareClauseApprovals />
    </>
  );
}
