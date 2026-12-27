import { useEffect } from "react";
import { prepareQueueKey } from "../lib/writeQueue";

// FF-39-R003: while a screen that queues its barn's incident reports or bulk completions is open, ask for that queue's
// key, and again whenever the connection comes back, so work saved after the connection drops can still be stored
// encrypted. One that gets no key is asked for by the save itself.
export function useQueueKey(kind) {
  useEffect(() => {
    // After this commit's effects: the queue takes the signed-in account in AuthContext's own effect, which runs after
    // a screen's when both mount together.
    let timer = null;
    const ask = () => { clearTimeout(timer); timer = setTimeout(() => { prepareQueueKey(kind); }, 0); };
    ask();
    window.addEventListener("online", ask);
    return () => { clearTimeout(timer); window.removeEventListener("online", ask); };
  }, [kind]);
}
