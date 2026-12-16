(() => {
  // pagehide may be a trip to the back/forward cache, not an unload. An
  // ordinary hidden tab, in contrast, must keep consuming the entire stream.
  function whileActive(start) {
    let stop = null;
    function resume() {
      if (!stop) stop = start();
    }
    window.addEventListener("pagehide", () => {
      if (stop) stop();
      stop = null;
    });
    window.addEventListener("pageshow", resume);
    resume();
  }

  function pageInterval(fn, ms) {
    whileActive(() => {
      const id = setInterval(fn, ms);
      return () => clearInterval(id);
    });
  }

  // Coalesce visual work only. Each caller still applies every data update.
  function createRenderScheduler(render, { intervalMs = 250 } = {}) {
    const pending = new Set();
    let timer = null;
    let lastPaint = -Infinity;
    let disposed = false;
    let paused = false;

    function schedule() {
      if (disposed || paused || document.hidden || !pending.size || timer !== null) return;
      const delay = Math.max(0, intervalMs - (performance.now() - lastPaint));
      timer = setTimeout(flush, delay);
    }

    function flush() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      if (disposed || paused || document.hidden || !pending.size) return;
      const sections = new Set(pending);
      pending.clear();
      lastPaint = performance.now();
      render(sections);
    }

    function request(...sections) {
      if (disposed) return;
      sections.forEach(section => pending.add(section));
      schedule();
    }

    function pageHidden() {
      paused = true;
      visibilityChanged();
    }

    function pageShown() {
      paused = false;
      schedule();
    }

    function visibilityChanged() {
      if (paused || document.hidden) {
        if (timer !== null) clearTimeout(timer);
        timer = null;
      } else {
        schedule();
      }
    }

    function dispose() {
      disposed = true;
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
      window.removeEventListener("pagehide", pageHidden);
      window.removeEventListener("pageshow", pageShown);
      document.removeEventListener("visibilitychange", visibilityChanged);
    }

    window.addEventListener("pagehide", pageHidden);
    window.addEventListener("pageshow", pageShown);
    document.addEventListener("visibilitychange", visibilityChanged);
    return { request, flush, dispose };
  }

  function isRecord(value) {
    return value !== null && typeof value === "object" && !Array.isArray(value);
  }

  function validBroker(broker) {
    return typeof broker?.connected === "boolean" &&
      (broker.transport == null || typeof broker.transport === "string") &&
      (broker.external_url == null || typeof broker.external_url === "string");
  }

  // Revision numbers are local to a socket. The only recovery point is a new
  // socket's initial snapshot; never replay a delta or fetch a protected API.
  function connectStream(page, receive) {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const url = `${scheme}://${location.host}/ws?page=${page}&stream=2`;
    const pill = document.getElementById("status-pill");
    const label = document.getElementById("status-text");
    let current = null;
    let retryTimer = null;
    let watchdog = null;
    let retryDelay = 1000;

    function disconnect() {
      clearTimeout(retryTimer);
      clearTimeout(watchdog);
      const socket = current;
      current = null; // Late close/error/message events belong to the old stream.
      if (socket) socket.close();
      pill.classList.toggle("connected", false);
      label.textContent = "Stream offline";
    }

    function retry() {
      disconnect();
      retryTimer = setTimeout(connect, retryDelay);
      retryDelay = Math.min(30000, retryDelay * 2);
    }

    function connect() {
      let socket;
      try {
        socket = new WebSocket(url);
      } catch {
        retry();
        return;
      }
      current = socket;
      let revision = null;
      let lastFrame = performance.now();
      function failed() {
        if (current === socket) retry();
      }
      // Allow three missed 10s heartbeats, including during setup. Only
      // reschedule on expiry, not once for every packet in a burst.
      function checkSilence() {
        if (current !== socket) return;
        const remaining = 35000 - (performance.now() - lastFrame);
        if (remaining <= 0) failed();
        else watchdog = setTimeout(checkSilence, remaining);
      }
      checkSilence();
      socket.addEventListener("close", failed);
      socket.addEventListener("error", failed);
      socket.addEventListener("message", event => {
        if (current !== socket) return;
        try {
          const message = JSON.parse(event.data);
          if (!isRecord(message) || !Number.isSafeInteger(message.revision)) return failed();
          const snapshot = message.type === "snapshot";
          if (revision === null) {
            if (!snapshot || message.revision !== 0) return failed();
          } else if (snapshot || message.base !== revision || message.revision !== revision + 1) {
            return failed();
          }
          const hasBroker = snapshot || message.type === "broker_status";
          if (hasBroker && !validBroker(message.broker)) return failed();
          if (message.type !== "heartbeat" && receive(message) === false) return failed();
          revision = message.revision;
          lastFrame = performance.now();
          if (snapshot) retryDelay = 1000;
          if (hasBroker) {
            const connected = message.broker.connected;
            pill.classList.toggle("connected", connected);
            label.textContent = connected ? "MQTT connected" : "MQTT disconnected";
          }
        } catch {
          failed();
        }
      });
    }

    whileActive(() => {
      connect();
      return disconnect;
    });
  }

  // The server validates and selects one site root. MQTT supplies only a key
  // and a text label, never a host, protocol, query string or HTML.
  function nodeLink(key, label) {
    const { analyzer, nodeBase } = document.documentElement.dataset;
    if (!analyzer || !nodeBase || typeof key !== "string" ||
        key.length !== 64 || !/^[0-9a-f]{64}$/i.test(key)) return null;
    if (analyzer === "Beacon" ? nodeBase !== "/beacon/node/" :
        analyzer !== "CoreScope" || !/^https?:\/\//i.test(nodeBase)) return null;
    return analyzerLink(nodeBase + key.toLowerCase(), label, "node", analyzer);
  }

  function packetLink(hash, label) {
    const { analyzer, packetBase } = document.documentElement.dataset;
    if (!/^https?:\/\//i.test(packetBase || "") || typeof hash !== "string" ||
        hash.length !== 16 || !/^[a-f0-9]+$/i.test(hash)) return null;
    const target = hash.toLowerCase();
    if (analyzer === "Beacon") {
      return analyzerLink(`${packetBase}?tab=Packets&hash=${target}&analyze=1`, label, "packet", analyzer);
    }
    if (analyzer === "CoreScope") {
      return analyzerLink(`${packetBase}#/packets/${target}`, label, "packet", analyzer);
    }
    return null;
  }

  function analyzerLink(url, label, kind, analyzer) {
    const link = document.createElement("a");
    link.className = `${kind}-link`;
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.title = `Open ${kind} in ${analyzer} (new tab)`;
    link.textContent = label;
    link.addEventListener("click", event => event.stopPropagation());
    return link;
  }

  window.DashboardUI = { createRenderScheduler, connectStream, isRecord, whileActive, pageInterval, nodeLink, packetLink };
})();
