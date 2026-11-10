import PersonalDashboard from "./PersonalDashboard";
import { SharedTackSetupsCard } from "../../components/TackSetupsCard";
import TackLoansCard from "../../components/TackLoansCard";
import MinorRiderLists from "../../components/MinorRiderLists";

export default function RiderDashboard() {
  // FF-25-R003 (tack_setups): setups shared with this rider; renders nothing when off.
  return <><div className="max-w-6xl mx-auto"><SharedTackSetupsCard /><TackLoansCard /><MinorRiderLists /></div><PersonalDashboard profile="rider" /></>;
}
