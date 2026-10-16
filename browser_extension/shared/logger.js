(() => {
  let debugEnabled = false;


  function setDebug(enabled) {
    debugEnabled = enabled === true;
  }


  function debug(message, details) {
    if (debugEnabled) console.debug("[Second Brain]", message, details ?? "");
  }


  function warn(message, details) {
    console.warn("[Second Brain]", message, details ?? "");
  }


  function error(message, details) {
    console.error("[Second Brain]", message, details ?? "");
  }


  globalThis.SecondBrainLogger = Object.freeze({ setDebug, debug, warn, error });
})();
