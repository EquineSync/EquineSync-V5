import Today from "../../pages/Today";
import EmergencyCareClauseApprovals from "../../components/EmergencyCareClauseApprovals";

export default function StaffDashboard() {
  // #1597: a groom or working student who owns a horse somewhere sees the clauses waiting for them (nothing otherwise).
  return <><EmergencyCareClauseApprovals /><Today /></>;
}
