#!/usr/bin/env python3
# seed-secrets.sh — push ~/.env vars to AWS/GCP Secret Manager + k8s secret.
# Usage:
#   ./infra/scripts/seed-secrets.sh [--env-file <path>] [--dry-run] [--region <r>] [--provider aws|gcp|both]
#
# Both clouds use the same logical contract as rivus/secrets_loader.py:
#   rivus/<env>/<group> with group-specific JSON fields.
# AWS physical names keep slashes, e.g. rivus/prod/smtp.
# GCP Secret Manager IDs cannot contain slashes, so they use e.g. rivus-prod-smtp.

import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ENV_FIELD_MAP = {
    "ANTHROPIC_API_KEY": ("anthropic", "api_key"),
    "ROBINHOOD_USERNAME": ("robinhood", "username"),
    "ROBINHOOD_PASSWORD": ("robinhood", "password"),
    "ROBINHOOD_MFA_SECRET": ("robinhood", "mfa_secret"),
    "ROBINHOOD_AGENT_TOKEN": ("robinhood", "agent_token"),
    "COINBASE_API_KEY": ("coinbase", "api_key"),
    "COINBASE_API_SECRET": ("coinbase", "api_secret"),
    "COINBASE_URL": ("coinbase", "url"),
    "OKX_API_KEY": ("okx", "api_key"),
    "OKX_SECRET_KEY": ("okx", "secret_key"),
    "OKX_PASSPHRASE": ("okx", "passphrase"),
    "POLY_API_KEY": ("polymarket", "api_key"),
    "POLY_SECRET": ("polymarket", "secret"),
    "POLY_PASSPHRASE": ("polymarket", "passphrase"),
    "POLY_PRIVATE_KEY": ("polymarket", "private_key"),
    "POLY_FUNDER_ADDRESS": ("polymarket", "funder_address"),
    "POLYMARKET_API_KEY": ("polymarket", "api_key"),
    "POLYMARKET_SECRET": ("polymarket", "secret"),
    "POLYMARKET_PASSPHRASE": ("polymarket", "passphrase"),
    "POLYMARKET_PRIVATE_KEY": ("polymarket", "private_key"),
    "POLYMARKET_FUNDER_ADDRESS": ("polymarket", "funder_address"),
    "KALSHI_API_KEY": ("kalshi", "api_key"),
    "KALSHI_PRIVATE_KEY_PEM": ("kalshi", "private_key_pem"),
    "RIVUS_SMTP_HOST": ("smtp", "host"),
    "RIVUS_SMTP_PORT": ("smtp", "port"),
    "RIVUS_SMTP_USER": ("smtp", "user"),
    "RIVUS_SMTP_PASSWORD": ("smtp", "password"),
    "RIVUS_SMTP_FROM": ("smtp", "from"),
    "SMTP_HOST": ("smtp", "host"),
    "SMTP_PORT": ("smtp", "port"),
    "SMTP_USERNAME": ("smtp", "user"),
    "SMTP_USER": ("smtp", "user"),
    "SMTP_PASSWORD": ("smtp", "password"),
    "SMTP_FROM": ("smtp", "from"),
    "RIVUS_ADMIN_TOKEN": ("rivus", "admin_token"),
    "RIVUS_SERVER_SECRET": ("rivus", "server_secret"),
}

PLAIN_SECRET_MAP = {
    "POSTGRES_DSN": "postgres_dsn",
}


def parse_env(path: Path) -> dict:
    vars_ = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export").strip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        val = val.strip().strip('"').strip("'")
        vars_[key.strip()] = val
    return vars_


def logical_secret_id(env: str, group: str) -> str:
    return f"rivus/{env}/{group}"


def gcp_secret_id(env: str, group: str) -> str:
    return logical_secret_id(env, group).replace("/", "-").replace("_", "-")


def write_payload_file(payload: str) -> str:
    fd, path = tempfile.mkstemp(prefix="rivus_secret_payload_")
    try:
        os.write(fd, payload.encode())
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    return path


def aws(args, dry_run=False):
    cmd = ["aws", "--profile", os.environ.get("AWS_PROFILE", "admin")] + args
    if dry_run:
        print(f"    (dry-run) {' '.join(cmd)}")
        return
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"    ERROR: {result.stderr.strip()}", file=sys.stderr)
    else:
        print(f"    ok: {result.stdout.strip()}")


def gcloud(args, dry_run=False, input_text=None):
    cmd = ["gcloud"] + args
    if dry_run:
        print(f"    (dry-run) {' '.join(cmd)}")
        return
    result = subprocess.run(cmd, input=input_text, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"    ERROR: {result.stderr.strip()}", file=sys.stderr)
    else:
        print(f"    ok: {result.stdout.strip()}")


def kubectl(args, dry_run=False):
    cmd = ["kubectl"] + args
    if dry_run:
        print(f"    (dry-run) {' '.join(cmd[:6])} ...")
        return
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"    ERROR: {result.stderr.strip()}", file=sys.stderr)
    else:
        print(f"    ok: {result.stdout.strip()}")

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--env-file", default=str(Path.home() / ".env"))
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--region", default="us-east-1")
    p.add_argument(
        "--env",
        default=os.environ.get("RIVUS_SECRETS_ENV") or os.environ.get("AWS_SECRETS_ENV", "prod"),
    )
    p.add_argument("--provider", choices=("aws", "gcp", "both"), default="aws")
    p.add_argument("--gcp-project", default=os.environ.get("GCP_PROJECT_ID", ""))
    args = p.parse_args()

    env_file = Path(args.env_file)
    print(f"==> Reading {env_file}")
    print(f"==> AWS region: {args.region}")
    print(f"==> Secret env: {args.env}")
    print(f"==> Provider: {args.provider}")
    print(f"==> Dry run: {args.dry_run}")
    print()

    if not env_file.exists():
        sys.exit(f"ERROR: {env_file} not found")

    vars_ = parse_env(env_file)
    print(f"==> Found {len(vars_)} variables")
    print()

    # Group by logical Rivus secret contract.
    groups: dict[str, dict] = {}
    plain_groups: dict[str, str] = {}
    skipped = []
    for key, val in vars_.items():
        mapped = ENV_FIELD_MAP.get(key)
        if mapped:
            group, field = mapped
            groups.setdefault(group, {})[field] = val
        elif key in PLAIN_SECRET_MAP:
            plain_groups[PLAIN_SECRET_MAP[key]] = val
        else:
            skipped.append(key)

    if skipped:
        print(f"  SKIP (no prefix match): {', '.join(skipped)}")
        print()

    aws_enabled = args.provider in {"aws", "both"}
    gcp_enabled = args.provider in {"gcp", "both"}
    all_groups = [(group, json.dumps(payload)) for group, payload in groups.items()]
    all_groups.extend((group, value) for group, value in plain_groups.items())

    for group, payload in all_groups:
        print(f"==> Secret group: {logical_secret_id(args.env, group)}")
        payload_file = ""
        if not args.dry_run:
            payload_file = write_payload_file(payload)
        try:
            if aws_enabled:
                secret_id = logical_secret_id(args.env, group)
                print(f"  AWS Secrets Manager: {secret_id}")
                if not args.dry_run:
                    check = subprocess.run(
                        ["aws", "--profile", os.environ.get("AWS_PROFILE", "admin"),
                         "secretsmanager", "describe-secret",
                         "--secret-id", secret_id, "--region", args.region],
                        capture_output=True, text=True,
                    )
                    if check.returncode != 0:
                        create = subprocess.run(
                            ["aws", "--profile", os.environ.get("AWS_PROFILE", "admin"),
                             "secretsmanager", "create-secret",
                             "--name", secret_id, "--region", args.region,
                             "--output", "text", "--query", "ARN"],
                            capture_output=True, text=True,
                        )
                        print(f"    created: {create.stdout.strip() or create.stderr.strip()}")
                aws([
                    "secretsmanager", "put-secret-value",
                    "--secret-id", secret_id,
                    "--region", args.region,
                    "--secret-string", f"file://{payload_file}" if payload_file else "file://<payload>",
                    "--output", "text", "--query", "VersionId",
                ], dry_run=args.dry_run)

            if gcp_enabled:
                secret_id = gcp_secret_id(args.env, group)
                project_args = ["--project", args.gcp_project] if args.gcp_project else []
                print(f"  GCP Secret Manager: {secret_id}")
                if not args.dry_run:
                    check = subprocess.run(
                        ["gcloud", "secrets", "describe", secret_id, *project_args],
                        capture_output=True, text=True,
                    )
                    if check.returncode != 0:
                        gcloud(
                            ["secrets", "create", secret_id, "--replication-policy", "automatic", *project_args],
                            dry_run=args.dry_run,
                        )
                gcloud(
                    ["secrets", "versions", "add", secret_id, "--data-file", payload_file or "<payload>", *project_args],
                    dry_run=args.dry_run,
                )
        finally:
            if payload_file:
                Path(payload_file).unlink(missing_ok=True)

    print()

    # Create/update k8s secret
    api_key = vars_.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        print("WARNING: ANTHROPIC_API_KEY not in .env — skipping k8s secret")
    else:
        print("==> k8s secret: rivus/rivus-server-secrets")
        kubectl([
            "-n", "rivus", "create", "secret", "generic", "rivus-server-secrets",
            f"--from-literal=ANTHROPIC_API_KEY={api_key}",
            "--dry-run=client", "-o", "yaml",
        ], dry_run=args.dry_run)
        if not args.dry_run:
            # pipe dry-run yaml into apply
            gen = subprocess.run([
                "kubectl", "-n", "rivus", "create", "secret", "generic", "rivus-server-secrets",
                f"--from-literal=ANTHROPIC_API_KEY={api_key}",
                "--dry-run=client", "-o", "yaml",
            ], capture_output=True, text=True)
            apply = subprocess.run(
                ["kubectl", "apply", "-f", "-"],
                input=gen.stdout, capture_output=True, text=True,
            )
            print(f"    {apply.stdout.strip() or apply.stderr.strip()}")

    print()
    print("Seeding complete.")

if __name__ == "__main__":
    main()
