import GuardianAccountAgreements from "../../components/GuardianAccountAgreements";
import PersonalDashboard from "./PersonalDashboard";
import GuardianContactRestrictions from "../../components/GuardianContactRestrictions";
import TrainerConnectionsCard from "../../components/TrainerConnectionsCard";

export default function GuardianDashboard() {
  return (
    <>
      <PersonalDashboard profile="guardian" />
      <GuardianContactRestrictions />
      <GuardianAccountAgreements />
      <TrainerConnectionsCard quiet />
    </>
  );
}
