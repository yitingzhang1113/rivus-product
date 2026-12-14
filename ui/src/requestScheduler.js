const PRIORITY_RANK = {
  foreground: 0,
  normal: 1,
  background: 2,
};

const MAX_IN_FLIGHT = 4;
const MAX_BACKGROUND_IN_FLIGHT = 1;
const MAX_QUEUE = 120;
const MAX_BACKGROUND_QUEUE = 32;
const DEFAULT_TIMEOUT_MS = 30_000;
const BACKGROUND_TIMEOUT_MS = 12_000;
const DEFAULT_BACKOFF_INITIAL_MS = 2_000;
const DEFAULT_BACKOFF_MAX_MS = 30_000;

let nextSeq = 1;
let inFlight = 0;
let backgroundInFlight = 0;
const queue = [];
const keyedRequests = new Map();
const keyBackoff = new Map();

function priorityRank(priority) {
  return PRIORITY_RANK[priority] ?? PRIORITY_RANK.normal;
}

function isBackground(priority) {
  return priorityRank(priority) === PRIORITY_RANK.background;
}

function makeAbortError(message) {
  try {
    return new DOMException(message, "AbortError");
  } catch {
    const err = new Error(message);
    err.name = "AbortError";
    return err;
  }
}

function cloneResponse(res) {
  return typeof res?.clone === "function" ? res.clone() : res;
}

function normalizeDedupeKey(input, options) {
  if (options.dedupeKey) return String(options.dedupeKey);
  if (!options.dedupe) return null;
  const method = String(options.method || "GET").toUpperCase();
  return `${method} ${String(input)}`;
}

function backoffConfig(options) {
  if (!options.backoff) return null;
  if (options.backoff === true) {
    return {
      initialMs: DEFAULT_BACKOFF_INITIAL_MS,
      maxMs: DEFAULT_BACKOFF_MAX_MS,
    };
  }
  return {
    initialMs: options.backoff.initialMs ?? DEFAULT_BACKOFF_INITIAL_MS,
    maxMs: options.backoff.maxMs ?? DEFAULT_BACKOFF_MAX_MS,
  };
}

function nextBackoffDelay(key, config) {
  const previous = keyBackoff.get(key);
  const previousDelay = previous?.delayMs ?? 0;
  return Math.min(
    previousDelay > 0 ? previousDelay * 2 : config.initialMs,
    config.maxMs,
  );
}

function noteBackoff(key, config) {
  if (!key || !config) return;
  const delayMs = nextBackoffDelay(key, config);
  keyBackoff.set(key, {
    delayMs,
    until: Date.now() + delayMs,
  });
}

function clearBackoff(key) {
  if (key) keyBackoff.delete(key);
}

function isBackedOff(key) {
  if (!key) return false;
  const state = keyBackoff.get(key);
  if (!state) return false;
  if (Date.now() >= state.until) {
    keyBackoff.delete(key);
    return false;
  }
  return true;
}

function queuedBackgroundCount() {
  return queue.filter((task) => isBackground(task.priority)).length;
}

function pickNextTask() {
  const sorted = queue
    .map((task, index) => ({ task, index }))
    .sort((a, b) => {
      const rankDelta = priorityRank(a.task.priority) - priorityRank(b.task.priority);
      if (rankDelta !== 0) return rankDelta;
      return a.task.seq - b.task.seq;
    });

  for (const { task, index } of sorted) {
    if (isBackground(task.priority) && backgroundInFlight >= MAX_BACKGROUND_IN_FLIGHT) {
      continue;
    }
    queue.splice(index, 1);
    return task;
  }
  return null;
}

function pumpQueue() {
  while (inFlight < MAX_IN_FLIGHT) {
    const task = pickNextTask();
    if (!task) return;
    runTask(task);
  }
}

function runTask(task) {
  inFlight += 1;
  if (isBackground(task.priority)) backgroundInFlight += 1;

  const controller = new AbortController();
  const timeoutMs =
    task.timeoutMs ??
    (isBackground(task.priority) ? BACKGROUND_TIMEOUT_MS : DEFAULT_TIMEOUT_MS);
  let timeoutId = null;
  let signalAbortHandler = null;

  if (task.init.signal) {
    if (task.init.signal.aborted) {
      controller.abort(task.init.signal.reason);
    } else {
      signalAbortHandler = () => controller.abort(task.init.signal.reason);
      task.init.signal.addEventListener("abort", signalAbortHandler, { once: true });
    }
  }

  if (timeoutMs > 0) {
    timeoutId = setTimeout(() => {
      task.timedOut = true;
      controller.abort(makeAbortError(`Rivus request timed out after ${timeoutMs}ms`));
    }, timeoutMs);
  }

  const init = { ...task.init, signal: controller.signal };
  fetch(task.input, init)
    .then((res) => {
      clearBackoff(task.dedupeKey);
      task.resolve(res);
    }, (err) => {
      if (task.timedOut) noteBackoff(task.dedupeKey, task.backoff);
      task.reject(err);
    })
    .finally(() => {
      if (timeoutId !== null) clearTimeout(timeoutId);
      if (task.init.signal && signalAbortHandler) {
        task.init.signal.removeEventListener("abort", signalAbortHandler);
      }
      inFlight -= 1;
      if (isBackground(task.priority)) backgroundInFlight -= 1;
      pumpQueue();
    });
}

export function scheduleFetch(input, init = {}, options = {}) {
  const priority = options.priority || "normal";
  const dedupeKey = normalizeDedupeKey(input, { ...options, method: init.method });
  if (dedupeKey) {
    const current = keyedRequests.get(dedupeKey);
    if (current) return current.then(cloneResponse);
    if (isBackedOff(dedupeKey)) {
      return Promise.reject(
        makeAbortError(`Rivus poll is backing off for ${dedupeKey}`),
      );
    }
  }
  if (queue.length >= MAX_QUEUE) {
    return Promise.reject(makeAbortError("Rivus request queue is full"));
  }
  if (isBackground(priority) && queuedBackgroundCount() >= MAX_BACKGROUND_QUEUE) {
    return Promise.reject(makeAbortError("Rivus background request queue is full"));
  }

  const request = new Promise((resolve, reject) => {
    queue.push({
      input,
      init,
      priority,
      timeoutMs: options.timeoutMs,
      dedupeKey,
      backoff: backoffConfig(options),
      timedOut: false,
      resolve,
      reject,
      seq: nextSeq++,
    });
    pumpQueue();
  });
  if (!dedupeKey) return request;
  keyedRequests.set(dedupeKey, request);
  const cleanup = () => {
    if (keyedRequests.get(dedupeKey) === request) {
      keyedRequests.delete(dedupeKey);
    }
  };
  request.then(cleanup, cleanup);
  return request.then(cloneResponse);
}

export function getRequestSchedulerSnapshot() {
  return {
    inFlight,
    backgroundInFlight,
    queued: queue.length,
    queuedBackground: queuedBackgroundCount(),
    maxInFlight: MAX_IN_FLIGHT,
    maxBackgroundInFlight: MAX_BACKGROUND_IN_FLIGHT,
    maxQueue: MAX_QUEUE,
    maxBackgroundQueue: MAX_BACKGROUND_QUEUE,
    keyedRequests: keyedRequests.size,
    backedOffKeys: keyBackoff.size,
  };
}

export function __resetRequestSchedulerForTests() {
  queue.splice(0, queue.length);
  keyedRequests.clear();
  keyBackoff.clear();
  inFlight = 0;
  backgroundInFlight = 0;
  nextSeq = 1;
}
