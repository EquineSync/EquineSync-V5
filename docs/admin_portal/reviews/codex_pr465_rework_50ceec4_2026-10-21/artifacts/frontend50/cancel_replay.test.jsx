import React from "react";
import {render,screen,fireEvent,waitFor,act} from "@testing-library/react";
jest.mock("sonner",()=>({toast:{success:jest.fn(),error:jest.fn()}}));
jest.mock("SRC/lib/api",()=>({api:{get:jest.fn(),post:jest.fn()}}));
import {api} from "SRC/lib/api";
import MfaCard from "SRC/components/MfaCard";
function refusal(){return {response:{status:403,headers:{"x-privileged-session":"step_up_required"},data:{detail:"Step-up verification required"}}};}
test("REPRO: cancelled step-up still automatically confirms a factor replacement",async()=>{
 let resolveStepUp;let stepped=false;
 const pending=new Promise(resolve=>{resolveStepUp=resolve;});
 api.get.mockResolvedValue({data:{enabled:true,recovery_codes_left:8}});
 api.post.mockImplementation((url)=>{
  if(url==="/auth/mfa/enroll") return Promise.resolve({data:{secret:"SYNTHETICNEWSECRET",otpauth_uri:"otpauth://totp/synthetic",qr_svg:""}});
  if(url==="/auth/mfa/confirm") return stepped?Promise.resolve({data:{recovery_codes:["synthetic-one-time-code"],sign_in_again:false}}):Promise.reject(refusal());
  if(url==="/auth/mfa/step-up")return pending;
  throw new Error("Unexpected request "+url);
 });
 render(<MfaCard platformRole/>);
 fireEvent.click(await screen.findByTestId("mfa-replace"));
 fireEvent.change(await screen.findByTestId("mfa-confirm-code"),{target:{value:"246810"}});
 fireEvent.click(screen.getByTestId("mfa-confirm"));
 fireEvent.change(await screen.findByTestId("mfa-step-up-code"),{target:{value:"135791"}});
 fireEvent.click(screen.getByTestId("mfa-step-up-confirm"));
 expect(api.post.mock.calls.filter(([p])=>p==="/auth/mfa/confirm")).toHaveLength(1);
 const notNow=screen.getByText("Not now");
 expect(notNow).not.toBeDisabled();
 fireEvent.click(notNow);
 expect(screen.queryByTestId("mfa-step-up-form")).toBeNull();
 // The enrollment form returns. Cancel the replacement as well before the first
 // request capable of replacing the factor is sent.
 fireEvent.click(screen.getByText("Cancel"));
 expect(screen.queryByTestId("mfa-enrol-form")).toBeNull();
 stepped=true;
 await act(async()=>{resolveStepUp({data:{verified:true}});await pending;});
 await waitFor(()=>expect(api.post.mock.calls.filter(([p])=>p==="/auth/mfa/confirm")).toEqual([
  ["/auth/mfa/confirm",{code:"246810"}],
  ["/auth/mfa/confirm",{code:"246810"}]
 ]));
 expect(await screen.findByTestId("mfa-recovery-codes")).toHaveTextContent("synthetic-one-time-code");
});
