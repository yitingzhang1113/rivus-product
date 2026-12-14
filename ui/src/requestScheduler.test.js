import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  __resetRequestSchedulerForTests,
  scheduleFetch,
} from "./requestScheduler";

describe("requestScheduler", () => {
  beforeEach(() => {
    __resetRequestSchedulerForTests();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    __resetRequestSchedulerForTests();
  });

  it("lets foreground requests run while background slots are saturated", async () => {
    const pending = [];
    const fetchSpy = vi.spyOn(global, "fetch").mockImplementation(() => {
      return new Promise((resolve) => pending.push(resolve));
    });

    scheduleFetch("/background-a", {}, { priority: "background" });
    scheduleFetch("/background-b", {}, { priority: "background" });
    scheduleFetch("/foreground", {}, { priority: "foreground" });

    expect(fetchSpy).toHaveBeenCalledTimes(2);
    expect(fetchSpy.mock.calls[1][0]).toBe("/foreground");
  });

  it("rejects excessive background queue work instead of growing unbounded", async () => {
    vi.spyOn(global, "fetch").mockImplementation(() => new Promise(() => {}));

    const requests = Array.from({ length: 35 }, (_, index) => {
      const request = scheduleFetch(`/background-${index}`, {}, { priority: "background" });
      if (index !== 34) request.catch(() => {});
      return request;
    });

    await expect(requests.at(-1)).rejects.toMatchObject({ name: "AbortError" });
  });

  it("coalesces duplicate keyed poll requests while one is in flight", async () => {
    const pending = [];
    const fetchSpy = vi.spyOn(global, "fetch").mockImplementation(() => {
      return new Promise((resolve) => pending.push(resolve));
    });

    const first = scheduleFetch("/api/backtests", {}, { dedupeKey: "poll:/api/backtests" });
    const second = scheduleFetch("/api/backtests", {}, { dedupeKey: "poll:/api/backtests" });

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    pending[0](
      new Response(JSON.stringify({ backtests: [{ job_id: "bt-1" }] }), {
        headers: { "Content-Type": "application/json" },
      }),
    );

    await expect(first.then((res) => res.json())).resolves.toEqual({
      backtests: [{ job_id: "bt-1" }],
    });
    await expect(second.then((res) => res.json())).resolves.toEqual({
      backtests: [{ job_id: "bt-1" }],
    });
  });

  it("backs off keyed poll requests after a scheduler timeout", async () => {
    vi.useFakeTimers();
    const fetchSpy = vi.spyOn(global, "fetch").mockImplementation((_url, init) => {
      return new Promise((_resolve, reject) => {
        init.signal.addEventListener("abort", () => {
          reject(init.signal.reason);
        });
      });
    });

    const options = {
      dedupeKey: "poll:/api/ml/jobs",
      timeoutMs: 50,
      backoff: { initialMs: 1000, maxMs: 1000 },
    };
    const first = scheduleFetch("/api/ml/jobs", {}, options);
    const firstExpectation = expect(first).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(50);
    await firstExpectation;
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    await expect(scheduleFetch("/api/ml/jobs", {}, options)).rejects.toMatchObject({
      name: "AbortError",
    });
    expect(fetchSpy).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(1000);
    scheduleFetch("/api/ml/jobs", {}, options).catch(() => {});
    expect(fetchSpy).toHaveBeenCalledTimes(2);
    vi.useRealTimers();
  });
});
