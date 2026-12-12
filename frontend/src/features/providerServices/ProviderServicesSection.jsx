import React from "react";
import ProviderServiceMenuCard from "./ProviderServiceMenuCard";
import ProviderServiceRequestsCard from "./ProviderServiceRequestsCard";

// The provider's services work on the Service Provider Center: the one place it is reached from. Each module's card
// gates on its own read and shows nothing while its module is off, so with every module off this section is empty.
// There is no shared heading, link or empty state here on purpose. A later module adds its own gated card below.
export default function ProviderServicesSection() {
  return (
    <>
      {/* FF-46-R002, PROVIDER_FEATURES=service_menu */}
      <ProviderServiceMenuCard />
      <ProviderServiceRequestsCard />
    </>
  );
}
