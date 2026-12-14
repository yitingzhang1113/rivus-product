"""Entry point: python -m rivus"""

import argparse
import datetime
import logging
import logging.handlers
import os
import re
import signal
import sys
from pathlib import Path

import uvicorn

from common.env import ensure_localhost_no_proxy, load_env
from rivus.config import DEFAULT_PORT, INTERNAL_API_URL_ENV
from rivus.lifecycle_metrics import record_lifecycle_event, record_shutdown_signal
from rivus.logging_format import _StructuredFormatter

# Detailed format: timestamp with ms, logger name (padded), level, pid, message.
_LOG_FORMAT = "%(asctime)s.%(msecs)03d %(name)-30s %(levelname)-8s [pid=%(process)d] %(message)s"
_LOG_DATEFMT = "%Y-%m-%d %H:%M:%S"

_VALID_LEVELS = ("debug", "info", "warning", "error", "critical")

# ``python -m rivus <command>`` dispatches to the user-facing CLI; a bare
# ``python -m rivus`` (optionally with server flags) still starts the server.
_CLI_COMMANDS = frozenset({"login", "logout", "whoami", "token"})

_RIVUS_APP_URL_ENV = "RIVUS_APP_URL"
_RIVUS_MCP_PUBLIC_URL_ENV = "RIVUS_MCP_PUBLIC_URL"
_LOCAL_RIVUS_APP_URL = "http://localhost:5173"

# Rotating-file handler: 10 MB per file, keep 3 backups per session.
_LOG_FILE_MAX_BYTES = 10 * 1024 * 1024
_LOG_FILE_BACKUP_COUNT = 3

_LOG_DIR = Path(__file__).resolve().parent.parent / "logs"

# Scrub ?token=<jwt> (and &token=<jwt>) from uvicorn access-log URIs so JWTs
# are never written to log files. Applied to the uvicorn.access logger.
_TOKEN_RE = re.compile(r"([?&])token=[^& \"]+")


class _ScrubTokenFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        record.args = tuple(
            _TOKEN_RE.sub(r"\1token=[REDACTED]", a) if isinstance(a, str) else a
            for a in (record.args or ())
        )
        return True


def _resolve_log_file_path() -> Path:
    """Return the log file path for this server start.

    Priority: ``RIVUS_LOG_FILE`` env var (set in rivus.env for a fixed path) >
    auto-generated ``logs/rivus_YYYYMMDD_HHMMSS.log`` so each server start
    gets its own file. Parent directories are created on demand.
    """
    raw = os.environ.get("RIVUS_LOG_FILE")
    if raw and raw.strip():
        path = Path(raw.strip()).expanduser()
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        path = _LOG_DIR / f"rivus_{stamp}.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _configure_logging(level_name: str) -> None:
    """Wire the root logger with a console StreamHandler + RotatingFileHandler.

    Both handlers share the same formatter. The rotating file handler caps
    at 10 MB per file with 5 backups (~50 MB total). Existing handlers are
    closed and removed first to keep main() idempotent without leaking file
    descriptors.
    """
    level = getattr(logging, level_name.upper(), logging.DEBUG)

    root = logging.getLogger()
    root.setLevel(level)

    for handler in list(root.handlers):
        handler.close()
        root.removeHandler(handler)

    formatter = _StructuredFormatter(_LOG_FORMAT, datefmt=_LOG_DATEFMT)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    root.addHandler(console_handler)

    log_path = _resolve_log_file_path()
    file_handler = logging.handlers.RotatingFileHandler(
        filename=str(log_path),
        maxBytes=_LOG_FILE_MAX_BYTES,
        backupCount=_LOG_FILE_BACKUP_COUNT,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    # Keep noisy third-party libs at WARNING so DEBUG output stays readable.
    for noisy in (
        "httpx",
        "urllib3",
        "asyncio",
        "websockets",
        "hpack",
        "botocore",
        "boto3",
        "httpcore",
        "markdown_it",
    ):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def _resolve_log_level(cli_level: str | None) -> str:
    """CLI arg > RIVUS_LOG_LEVEL env var > default DEBUG."""
    if cli_level:
        return cli_level.lower()
    raw = os.environ.get("RIVUS_LOG_LEVEL", "debug")
    normalized = raw.lower()
    if normalized not in _VALID_LEVELS:
        print(
            f"WARNING: RIVUS_LOG_LEVEL={raw!r} is not a valid level "
            f"({'/'.join(_VALID_LEVELS)}); defaulting to debug",
            file=sys.stderr,
        )
        return "debug"
    return normalized


def _validate_local_backtest_bind_host(bind_host: str) -> None:
    """Fail closed if scoped local-backtest mode would expose the API remotely."""
    if os.environ.get("RIVUS_LOCAL_BACKTEST_MODE", "").strip() != "1":
        return
    if bind_host not in {"127.0.0.1", "::1"}:
        raise RuntimeError(
            "RIVUS_LOCAL_BACKTEST_MODE=1 requires RIVUS_BIND_HOST to be " "127.0.0.1 or ::1."
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Rivus proxy server")
    parser.add_argument(
        "--log-level",
        "-l",
        default=None,
        choices=list(_VALID_LEVELS),
        metavar="LEVEL",
        help=f"Log level ({'/'.join(_VALID_LEVELS)}). Overrides RIVUS_LOG_LEVEL env var. Default: debug",
    )
    parser.add_argument(
        "--port",
        "-p",
        type=int,
        default=DEFAULT_PORT,
        help=f"Port to listen on (default: {DEFAULT_PORT})",
    )
    args = parser.parse_args()

    # ~/.env then project .env; already-set env vars win (override=False).
    load_env()

    # Localhost worker/internal-API dispatch must never go through a system
    # HTTP proxy (it returns a silent 503). Declares loopback in NO_PROXY.
    ensure_localhost_no_proxy()

    # Auto-configure the loopback URL so in-process Rivus action helpers can
    # call back into this server without requiring manual env var setup. Uses
    # setdefault so an explicit RIVUS_INTERNAL_API_URL in .env or the shell env
    # takes priority for distributed deployments.
    os.environ.setdefault(INTERNAL_API_URL_ENV, f"http://127.0.0.1:{args.port}")

    # Same treatment for RIVUS_BASE_URL so in-process subsystems that hit the
    # API via httpx (e.g. paper_trading.scanner) pick up the correct port when
    # the server is started on a non-default port. setdefault preserves any
    # explicit override from .env or the shell.
    os.environ.setdefault("RIVUS_BASE_URL", f"http://localhost:{args.port}")
    os.environ.setdefault(_RIVUS_MCP_PUBLIC_URL_ENV, f"http://localhost:{args.port}/mcp")
    os.environ.setdefault(_RIVUS_APP_URL_ENV, _LOCAL_RIVUS_APP_URL)

    level_name = _resolve_log_level(args.log_level)
    _configure_logging(level_name)
    logging.getLogger("uvicorn.access").addFilter(_ScrubTokenFilter())

    logger = logging.getLogger("rivus")
    launch_id = os.environ.get("RIVUS_LAUNCH_ID", "")
    parent_pid = os.environ.get("RIVUS_PARENT_PID", "")
    logger.info(
        "rivus_process_start",
        extra={
            "log_level": level_name.upper(),
            "port": args.port,
            "pid": os.getpid(),
            "ppid": os.getppid(),
            "parent_pid": parent_pid,
            "launch_id": launch_id,
        },
    )
    record_lifecycle_event("process_start", "main")
    logger.debug("%s=%s", INTERNAL_API_URL_ENV, os.environ[INTERNAL_API_URL_ENV])

    bind_host = os.environ.get("RIVUS_BIND_HOST", "0.0.0.0").strip()
    if not bind_host:
        raise RuntimeError("RIVUS_BIND_HOST must not be empty")
    _validate_local_backtest_bind_host(bind_host)
    config = uvicorn.Config(
        "rivus.server:app",
        host=bind_host,
        port=args.port,
        reload=False,
        log_config=None,
        log_level=level_name,
    )
    server = uvicorn.Server(config)
    original_handle_exit = server.handle_exit

    def _handle_exit(sig: int, frame) -> None:  # noqa: ANN001
        signal_name = signal.Signals(sig).name if sig else "UNKNOWN"
        logger.warning(
            "rivus_shutdown_signal_received",
            extra={
                "signal": signal_name,
                "signal_number": sig,
                "pid": os.getpid(),
                "ppid": os.getppid(),
                "parent_pid": parent_pid,
                "launch_id": launch_id,
            },
        )
        record_shutdown_signal(signal_name)
        original_handle_exit(sig, frame)

    server.handle_exit = _handle_exit
    try:
        server.run()
    finally:
        logger.info(
            "rivus_process_exit",
            extra={
                "should_exit": server.should_exit,
                "force_exit": server.force_exit,
                "pid": os.getpid(),
                "ppid": os.getppid(),
                "parent_pid": parent_pid,
                "launch_id": launch_id,
            },
        )
        record_lifecycle_event("process_exit", "server_run_returned")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in _CLI_COMMANDS:
        from rivus.cli.login import run_cli

        raise SystemExit(run_cli(sys.argv[1:]))
    main()
