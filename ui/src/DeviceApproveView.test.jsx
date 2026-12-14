/**
 * DeviceApproveView tests.
 *
 * Verifies:
 *   1. The pending user_code is shown and approval calls approveDevice(userCode)
 *      then renders a terminal success state.
 *   2. A failing approveDevice surfaces a loud error and keeps the button.
 *   3. A missing user_code renders the "missing code" terminal state and never
 *      calls approveDevice.
 */

import React from "react";
import { render, screen, fireEvent, waitFor, cleanup } from "@testing-library/react";
import { describe, it, expect, beforeEach, afterEach, vi } from "vitest";

vi.mock("./api", () => ({
  approveDevice: vi.fn(),
}));

import { approveDevice } from "./api";
import DeviceApproveView from "./DeviceApproveView";

describe("DeviceApproveView", () => {
  beforeEach(() => {
    approveDevice.mockReset();
  });
  afterEach(() => cleanup());

  it("approves the shown user_code and renders success", async () => {
    approveDevice.mockResolvedValue({ status: "approved", user_code: "AB12CD34" });
    render(<DeviceApproveView userCode="AB12CD34" />);

    expect(screen.getByTestId("device-user-code").textContent).toBe("AB12CD34");
    fireEvent.click(screen.getByTestId("device-approve-button"));

    await waitFor(() =>
      expect(screen.getByTestId("device-approve-success")).toBeTruthy(),
    );
    expect(approveDevice).toHaveBeenCalledTimes(1);
    expect(approveDevice).toHaveBeenCalledWith("AB12CD34");
    expect(screen.queryByTestId("device-approve-button")).toBeNull();
  });

  it("surfaces a loud error when approval fails", async () => {
    approveDevice.mockRejectedValue(new Error("Failed to approve device: 401"));
    render(<DeviceApproveView userCode="AB12CD34" />);

    fireEvent.click(screen.getByTestId("device-approve-button"));

    await waitFor(() =>
      expect(screen.getByTestId("device-approve-error").textContent).toContain(
        "Failed to approve device: 401",
      ),
    );
    expect(screen.getByTestId("device-approve-button")).toBeTruthy();
    expect(screen.queryByTestId("device-approve-success")).toBeNull();
  });

  it("renders the missing-code state without calling approveDevice", () => {
    render(<DeviceApproveView userCode="" />);

    expect(screen.getByText("Missing device code")).toBeTruthy();
    expect(screen.queryByTestId("device-approve-button")).toBeNull();
    expect(approveDevice).not.toHaveBeenCalled();
  });
});
