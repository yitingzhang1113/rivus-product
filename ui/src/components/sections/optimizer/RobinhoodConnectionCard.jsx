import React, { useEffect, useRef, useState } from "react";
import {
  getRobinhoodStatus,
  connectRobinhood,
  getRobinhoodMfaStatus,
} from "../../../api";
import Card from "../../atoms/Card";
import Kicker from "../../atoms/Kicker";
import Button from "../../atoms/Button";

// Poll interval for device-approval detection. Robinhood frequently uses an
// on-device push prompt rather than a numeric MFA code; while the user is
// looking at their phone we poll /api/robinhood/mfa_status so the UI can
// transition to "connected" automatically without the user having to click
// anything once they tap Approve. (RV-bug-8dd757b2.)
const MFA_POLL_INTERVAL_MS = 5000; // 5s > server timeout (4s) so ticks don't stack
const MFA_MAX_POLL_MS = 5 * 60 * 1000; // stop after 5 min (matches server TTL)

// onBrokerStatus({ label, connected, username }) — called whenever broker
// connection state is known, so the parent can update its broker label.
export default function RobinhoodConnectionCard({ onBrokerStatus } = {}) {
  const [status, setStatus] = useState(null); // null | {connected, username}
  const [phase, setPhase] = useState("idle"); // idle | connecting | mfa | error | connected
  const [mfaCode, setMfaCode] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  // Tracks the active poll-loop interval and per-tick in-flight guard.
  const mfaPollRef = useRef(null);
  const mfaInFlightRef = useRef(false); // prevents concurrent overlapping tick calls
  const mfaPollStartRef = useRef(null); // start time for max-duration timeout

  useEffect(() => {
    getRobinhoodStatus()
      .then((s) => {
        setStatus(s);
        setPhase(s.connected ? "connected" : "idle");
        onBrokerStatus?.({ label: "Robinhood", connected: s.connected, username: s.username });
      })
      .catch(() => setPhase("idle"));
  }, []);

  // Cleanup any pending MFA poll timer on unmount.
  useEffect(() => {
    return () => {
      if (mfaPollRef.current) {
        clearInterval(mfaPollRef.current);
        mfaPollRef.current = null;
      }
      mfaInFlightRef.current = false;
    };
  }, []);

  function stopMfaPolling() {
    if (mfaPollRef.current) {
      clearInterval(mfaPollRef.current);
      mfaPollRef.current = null;
    }
    mfaInFlightRef.current = false;
    mfaPollStartRef.current = null;
  }

  // While ``phase === "mfa"`` we periodically ask the server whether the
  // user has approved the push prompt on their phone. The server's
  // /api/robinhood/mfa_status endpoint retries the login (without an MFA
  // code) and returns ``connected`` if Robinhood has cached the device
  // approval. Once we see that, we move to the connected phase and clear
  // any leftover MFA-code input.
  useEffect(() => {
    if (phase !== "mfa") {
      stopMfaPolling();
      return undefined;
    }
    if (mfaPollRef.current) return undefined;
    mfaPollStartRef.current = Date.now();
    const tick = async () => {
      // In-flight guard: skip if previous tick hasn't returned yet.
      if (mfaInFlightRef.current) return;
      // Max-duration guard: stop polling after server TTL expires.
      if (Date.now() - mfaPollStartRef.current > MFA_MAX_POLL_MS) {
        stopMfaPolling();
        setErrorMsg("Device approval timed out. Please retry the connection.");
        setPhase("error");
        return;
      }
      mfaInFlightRef.current = true;
      try {
        const result = await getRobinhoodMfaStatus();
        if (result.status === "connected") {
          stopMfaPolling();
          setStatus({ connected: true, username: result.username });
          setPhase("connected");
          onBrokerStatus?.({ label: "Robinhood", connected: true, username: result.username });
          setMfaCode("");
          setErrorMsg("");
        } else if (result.status === "error") {
          stopMfaPolling();
          setErrorMsg("Device approval failed. Please retry.");
          setPhase("error");
        }
        // status === "waiting" / "idle" → keep polling
      } catch {
        // Transient network errors are non-fatal; the next tick will retry.
      } finally {
        mfaInFlightRef.current = false;
      }
    };
    mfaPollRef.current = setInterval(tick, MFA_POLL_INTERVAL_MS);
    return () => stopMfaPolling();
  }, [phase]);

  async function handleConnect() {
    setPhase("connecting");
    setErrorMsg("");
    try {
      const result = await connectRobinhood("");
      if (result.status === "mfa_required") {
        setPhase("mfa");
      } else if (result.status === "connected") {
        setStatus({ connected: true, username: result.username });
        setPhase("connected");
        onBrokerStatus?.({ label: "Robinhood", connected: true, username: result.username });
      }
    } catch (err) {
      setErrorMsg(err.message);
      setPhase("error");
    }
  }

  async function handleMfaSubmit() {
    stopMfaPolling();
    setPhase("connecting");
    setErrorMsg("");
    try {
      const result = await connectRobinhood(mfaCode);
      if (result.status === "connected") {
        setStatus({ connected: true, username: result.username });
        setPhase("connected");
        onBrokerStatus?.({ label: "Robinhood", connected: true, username: result.username });
        setMfaCode("");
      } else {
        setErrorMsg("Login failed — unexpected response.");
        setPhase("error");
      }
    } catch (err) {
      setErrorMsg(err.message);
      setPhase("error");
    }
  }

  const connectedStyle = { color: "var(--accent)" };
  const offlineStyle = { color: "var(--amber)" };

  return (
    <Card padding="sm" style={{ marginBottom: 8 }}>
      <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
        <div style={{ flex: 1 }}>
          <Kicker style={phase === "connected" ? connectedStyle : offlineStyle}>
            ROBINHOOD — {phase === "connected" ? "CONNECTED" : "DISCONNECTED"}
          </Kicker>
          {phase === "connected" && status?.username && (
            <div
              style={{
                fontFamily: "var(--mono)",
                fontSize: 11,
                color: "var(--ink-fade)",
                marginTop: 2,
              }}
            >
              {status.username}
            </div>
          )}
          {phase === "idle" && (
            <div style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-fade)", marginTop: 2 }}>
              Connect your Robinhood account to enable portfolio optimization.
            </div>
          )}
          {(phase === "error") && (
            <div style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--red)", marginTop: 2 }}>
              {errorMsg}
            </div>
          )}
        </div>

        {(phase === "idle" || phase === "error") && (
          <Button variant="ghost" size="sm" onClick={handleConnect}>
            Connect
          </Button>
        )}
        {phase === "connecting" && (
          <span style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--ink-fade)" }}>
            Connecting…
          </span>
        )}
      </div>

      {phase === "mfa" && (
        <div style={{ marginTop: 10, display: "flex", flexDirection: "column", gap: 6 }}>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <input
              type="text"
              placeholder="MFA code"
              value={mfaCode}
              onChange={(e) => setMfaCode(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleMfaSubmit()}
              style={{
                fontFamily: "var(--mono)",
                fontSize: 13,
                background: "var(--bg-3)",
                border: "1px solid var(--stroke-ghost)",
                color: "var(--ink)",
                borderRadius: 4,
                padding: "4px 8px",
                width: 120,
                outline: "none",
              }}
              autoFocus
            />
            <Button variant="primary" size="sm" onClick={handleMfaSubmit} disabled={!mfaCode.trim()}>
              Submit
            </Button>
            <span
              style={{
                fontFamily: "var(--mono)",
                fontSize: 11,
                color: "var(--ink-fade)",
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
              }}
            >
              <span
                aria-hidden="true"
                style={{
                  display: "inline-block",
                  width: 10,
                  height: 10,
                  borderRadius: "50%",
                  border: "2px solid var(--ink-fade)",
                  borderTopColor: "transparent",
                  animation: "rw-spin 1s linear infinite",
                }}
              />
              Waiting for device approval…
            </span>
          </div>
          <div style={{ fontFamily: "var(--mono)", fontSize: 10, color: "var(--ink-fade)" }}>
            Approve the prompt on your Robinhood mobile app, or enter the SMS/email code above. The
            page will continue automatically once the approval is received.
          </div>
        </div>
      )}
    </Card>
  );
}
