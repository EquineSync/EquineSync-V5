import GuardianAccountAgreements from "../../components/GuardianAccountAgreements";
import PersonalDashboard from "./PersonalDashboard";
import TrainerConnectionsCard from "../../components/TrainerConnectionsCard";

export default function OwnerDashboard() {
  return (
    <>
      <PersonalDashboard profile="owner" />
      <GuardianAccountAgreements />
      <TrainerConnectionsCard quiet />
    </>
  );
}
