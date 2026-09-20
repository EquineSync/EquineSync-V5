import PersonalDashboard from "./PersonalDashboard";
import GuardianContactRestrictions from "../../components/GuardianContactRestrictions";

export default function GuardianDashboard() {
  return (
    <>
      <PersonalDashboard profile="guardian" />
      <GuardianContactRestrictions />
    </>
  );
}
