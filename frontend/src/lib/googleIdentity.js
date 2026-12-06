// Load the official library only after the user chooses Google on the web.
let loading;

export function loadGoogleIdentity() {
  if (window.google?.accounts?.id) return Promise.resolve(window.google.accounts.id);
  if (!loading) {
    loading = new Promise((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://accounts.google.com/gsi/client";
      script.async = true;
      const fail = () => {
        clearTimeout(timer);
        script.onload = null;
        script.onerror = null;
        script.remove();
        loading = undefined;
        reject(new Error("Google sign-in is unavailable."));
      };
      const timer = setTimeout(fail, 15000);
      script.onerror = fail;
      script.onload = () => {
        if (!window.google?.accounts?.id) { fail(); return; }
        clearTimeout(timer);
        resolve(window.google.accounts.id);
      };
      document.head.appendChild(script);
    });
  }
  return loading;
}
