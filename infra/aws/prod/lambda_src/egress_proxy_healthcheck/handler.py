"""Synthetic health check for the JP broker-egress forward proxy.

Runs from inside the primary VPC's private subnet (behind the same NAT
gateway the proxy's security group allows), sends a CONNECT request with
deliberately WRONG basic-auth credentials, and asserts the proxy answers a
fast HTTP 407 with a Proxy-Authenticate header. That is what a human did by
hand to diagnose the incident this check exists to catch: the proxy's ASG
only ran an EC2 (hypervisor-reachability) health check, so a hung or
non-responding squid process behind a healthy instance went undetected.

A healthy proxy answers in a few hundred ms. Anything else — wrong status,
missing Proxy-Authenticate, or a timeout/connection error — is a health
failure and is reported as such, not raised as a Lambda error: this function
succeeding while recording a failed check is the whole point of a synthetic
probe. Only a genuine bug in this function (an unexpected exception) should
show up as a Lambda invocation error.
"""

from __future__ import annotations

import base64
import logging
import os
import socket
import time
from typing import Any

import boto3

logger = logging.getLogger()
logger.setLevel(logging.INFO)

METRIC_NAMESPACE = os.environ.get("METRIC_NAMESPACE", "Rivus/EgressProxy")
PROXY_HOST = os.environ["PROXY_HOST"]
PROXY_PORT = int(os.environ["PROXY_PORT"])
# Arbitrary CONNECT target: squid's auth check runs before it ever tries to
# reach this host, so it does not need to be reachable or real.
CONNECT_TARGET = os.environ.get("PROXY_HEALTHCHECK_CONNECT_TARGET", "rivus-healthcheck.invalid:443")
CONNECT_TIMEOUT_SECONDS = float(os.environ.get("CONNECT_TIMEOUT_SECONDS", "3"))
METRIC_DIMENSIONS = [{"Name": "ProxyHost", "Value": PROXY_HOST}]

_BAD_CREDENTIALS = base64.b64encode(b"healthcheck-probe:definitely-wrong").decode("ascii")


def _probe() -> tuple[bool, float, str]:
    """Return (success, latency_ms, detail)."""
    start = time.monotonic()
    request = (
        f"CONNECT {CONNECT_TARGET} HTTP/1.1\r\n"
        f"Host: {CONNECT_TARGET}\r\n"
        f"Proxy-Authorization: Basic {_BAD_CREDENTIALS}\r\n"
        "Proxy-Connection: close\r\n"
        "\r\n"
    ).encode("ascii")

    with socket.create_connection((PROXY_HOST, PROXY_PORT), timeout=CONNECT_TIMEOUT_SECONDS) as sock:
        sock.settimeout(CONNECT_TIMEOUT_SECONDS)
        sock.sendall(request)
        response = b""
        # A 407 response (status line + headers, no body) is well under 4KB;
        # one bounded read loop is enough and avoids hanging on a proxy that
        # accepts the connection but never replies.
        while b"\r\n\r\n" not in response and len(response) < 4096:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk

    latency_ms = (time.monotonic() - start) * 1000
    text = response.decode("iso-8859-1", errors="replace")
    status_line = text.split("\r\n", 1)[0]
    is_407 = status_line.startswith("HTTP/1.1 407") or status_line.startswith("HTTP/1.0 407")
    has_challenge_header = "proxy-authenticate" in text.lower()
    success = is_407 and has_challenge_header
    detail = status_line if status_line else "empty response"
    return success, latency_ms, detail


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    cloudwatch = boto3.client("cloudwatch")

    try:
        success, latency_ms, detail = _probe()
    except (TimeoutError, socket.timeout, ConnectionError, OSError) as exc:
        success, latency_ms, detail = False, CONNECT_TIMEOUT_SECONDS * 1000, f"{type(exc).__name__}: {exc}"

    cloudwatch.put_metric_data(
        Namespace=METRIC_NAMESPACE,
        MetricData=[
            {
                "MetricName": "AuthChallengeSuccess",
                "Dimensions": METRIC_DIMENSIONS,
                "Value": 1.0 if success else 0.0,
                "Unit": "None",
            },
            {
                "MetricName": "AuthChallengeLatencyMs",
                "Dimensions": METRIC_DIMENSIONS,
                "Value": latency_ms,
                "Unit": "Milliseconds",
            },
        ],
    )

    result = {"success": success, "latency_ms": latency_ms, "detail": detail}
    logger.info("egress_proxy_healthcheck", extra=result)
    return result
