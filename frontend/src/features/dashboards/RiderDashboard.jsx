import PersonalDashboard from "./PersonalDashboard";
import { SharedTackSetupsCard } from "../../components/TackSetupsCard";
import TackLoansCard from "../../components/TackLoansCard";
import MinorRiderLists from "../../components/MinorRiderLists";
import LeasedHorseMedications from "../../components/LeasedHorseMedications";
import EmergencyCareClauseApprovals from "../../components/EmergencyCareClauseApprovals";

export default function RiderDashboard() {
  // FF-25-R003 (tack_setups): setups shared with this rider; renders nothing when off.
  // Founder answer 11 (9 Nov 2026): a lessee's medication lists, on the home a rider-role lessee reaches.
  return <><div className="max-w-6xl mx-auto"><SharedTackSetupsCard /><TackLoansCard /><MinorRiderLists /><LeasedHorseMedications /><EmergencyCareClauseApprovals className="mb-6" /></div><PersonalDashboard profile="rider" /></>;
}
// B7-5: the rider's Home in the menu is this page, so this is where a minor's own lists have to be.
