import PersonalDashboard from "./PersonalDashboard";
import TrainerConnectionsCard from "../../components/TrainerConnectionsCard";

export default function OwnerDashboard() {
  return (
    <>
      <PersonalDashboard profile="owner" />
      <TrainerConnectionsCard quiet />
    </>
  );
}
