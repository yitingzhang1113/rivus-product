import "@testing-library/jest-dom";

// jsdom does not implement scrollIntoView — polyfill it so components that call
// element.scrollIntoView() (e.g. AlphaMiningView) don't crash in unit tests.
if (typeof Element !== "undefined" && !Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {};
}

// jsdom does not implement ResizeObserver. Layout libraries such as
// react-resizable-panels need a constructor during mount; tests do not rely on
// real element measurements.
if (typeof globalThis.ResizeObserver === "undefined") {
  class InertResizeObserver {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  globalThis.ResizeObserver = InertResizeObserver;
}

// jsdom does not implement EventSource. Components that open an SSE stream on
// mount (e.g. MiningJob's live-survivor stream) would throw "EventSource is not
// defined" in any test that does not explicitly stub it. Provide an inert
// default stub so unrelated tests mount cleanly; tests that assert SSE behaviour
// install their own richer stub over this one.
if (typeof globalThis.EventSource === "undefined") {
  class InertEventSource {
    constructor() {
      this.onmessage = null;
      this.onerror = null;
    }
    close() {}
  }
  globalThis.EventSource = InertEventSource;
}
