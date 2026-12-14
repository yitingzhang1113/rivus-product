import React, { useCallback, useState } from "react";
import { RivusLogo } from "./components/atoms";
import { approveDevice } from "./api";

/**
 * Terminal device-approval confirmation.
 *
 * Reached from the OAuth device flow's verification URI
 * ({app}/#/device?user_code=XXXX). The user is already signed into the app, so
 * approving binds the pending device to their existing session — no username or
 * password is ever typed. Modeled on McpAuthCompleteView: it renders pre-shell
 * with no nav chrome.
 */
export default function DeviceApproveView({ userCode }) {
  const [status, setStatus] = useState("idle");
  const [errorMessage, setErrorMessage] = useState("");

  const handleApprove = useCallback(async () => {
    setStatus("approving");
    setErrorMessage("");
    try {
      await approveDevice(userCode);
      setStatus("approved");
    } catch (error) {
      setErrorMessage(error?.message || String(error));
      setStatus("error");
    }
  }, [userCode]);

  if (!userCode) {
    return (
      <div className="login" data-testid="device-approve">
        <div className="login-card">
          <div className="login-brand">
            <RivusLogo size={24} />
            <span className="brand-name">Rivus</span>
          </div>
          <div className="login-eyebrow accent">Device authorization</div>
          <h1 className="login-title">Missing device code</h1>
          <p className="login-sub">
            This link is missing its device code. Restart the connection from
            your MCP client to get a fresh code.
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="login" data-testid="device-approve">
      <div className="login-card">
        <div className="login-brand">
          <RivusLogo size={24} />
          <span className="brand-name">Rivus</span>
        </div>
        <div className="login-eyebrow accent">Device authorization</div>
        <h1 className="login-title">
          Approve device <span data-testid="device-user-code">{userCode}</span>?
        </h1>
        <p className="login-sub">
          A local MCP client is requesting access to your Rivus account. Approve
          only if you started this connection.
        </p>

        {status === "approved" ? (
          <div
            className="login-success"
            role="status"
            data-testid="device-approve-success"
          >
            Device {userCode} approved. You can return to your MCP client — it
            will finish connecting automatically.
          </div>
        ) : (
          <>
            {status === "error" ? (
              <div
                className="login-error"
                role="alert"
                data-testid="device-approve-error"
              >
                Approval failed: {errorMessage}
              </div>
            ) : null}
            <button
              type="button"
              className="btn btn-primary login-btn"
              onClick={handleApprove}
              disabled={status === "approving"}
              data-testid="device-approve-button"
            >
              {status === "approving"
                ? "Approving…"
                : `Approve device ${userCode}`}
            </button>
          </>
        )}
      </div>
    </div>
  );
}
