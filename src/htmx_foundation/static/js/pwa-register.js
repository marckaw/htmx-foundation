// Registers /sw.js, then asks the active worker to control this document when
// it does not. Activation claims the clients that exist at that moment; a
// navigation already in flight commits afterwards and stays uncontrolled
// (a race reproduced in testing). Each app's worker answers the message:
//   self.addEventListener("message", (event) => {
//     if (event.data?.type === "pwa:claim") event.waitUntil(self.clients.claim());
//   });
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch((error) => {
      console.warn("Service worker registration failed", error);
    });
    navigator.serviceWorker.ready.then((registration) => {
      if (!navigator.serviceWorker.controller) {
        registration.active?.postMessage({ type: "pwa:claim" });
      }
    }).catch((error) => console.warn("Could not request service-worker control", error));
  });
}
