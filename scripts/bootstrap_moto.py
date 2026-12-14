#!/usr/bin/env python3
"""Create Product's local moto DynamoDB tables and S3 bucket.

Schema matches Private ``scripts/seed_dynamodb.py`` / ``infra/aws/prod/dynamodb.tf``.
Idempotent: a second run is a no-op if the tables already exist (including when
Private already seeded the shared moto server on :4566).
"""

from __future__ import annotations

import os
from typing import Any

import boto3
from botocore.exceptions import ClientError

STORE_TABLE = os.environ.get("RIVUS_DYNAMO_TABLE", "rivus-store")
SIGNALS_TABLE = os.environ.get("RIVUS_SIGNALS_TABLE", "rivus-signals")
BUCKET = os.environ.get("RIVUS_S3_BUCKET", "rivus-297195401577-artifacts")
REGION = os.environ.get("AWS_REGION", "us-east-1")
ENDPOINT = os.environ.get("AWS_ENDPOINT_URL", "http://localhost:4566")

_STORE_TABLE_SCHEMA: dict[str, Any] = {
    "KeySchema": [
        {"AttributeName": "pk", "KeyType": "HASH"},
        {"AttributeName": "sk", "KeyType": "RANGE"},
    ],
    "AttributeDefinitions": [
        {"AttributeName": "pk", "AttributeType": "S"},
        {"AttributeName": "sk", "AttributeType": "S"},
        {"AttributeName": "gsi_job_pk", "AttributeType": "S"},
        {"AttributeName": "gsi_job_sk", "AttributeType": "S"},
        {"AttributeName": "gsi_scan_pk", "AttributeType": "S"},
        {"AttributeName": "gsi_scan_sk", "AttributeType": "S"},
    ],
    "BillingMode": "PAY_PER_REQUEST",
    "GlobalSecondaryIndexes": [
        {
            "IndexName": "gsi_job_owner",
            "KeySchema": [
                {"AttributeName": "gsi_job_pk", "KeyType": "HASH"},
                {"AttributeName": "gsi_job_sk", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        },
        {
            "IndexName": "gsi_job_scan",
            "KeySchema": [
                {"AttributeName": "gsi_scan_pk", "KeyType": "HASH"},
                {"AttributeName": "gsi_scan_sk", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        },
    ],
}

_SIGNALS_TABLE_SCHEMA: dict[str, Any] = {
    "KeySchema": [
        {"AttributeName": "worldview_id", "KeyType": "HASH"},
        {"AttributeName": "alpha_id", "KeyType": "RANGE"},
    ],
    "AttributeDefinitions": [
        {"AttributeName": "worldview_id", "AttributeType": "S"},
        {"AttributeName": "alpha_id", "AttributeType": "S"},
        {"AttributeName": "pool_status", "AttributeType": "S"},
        {"AttributeName": "peak_ic", "AttributeType": "N"},
    ],
    "GlobalSecondaryIndexes": [
        {
            "IndexName": "gsi_pool_status",
            "KeySchema": [
                {"AttributeName": "pool_status", "KeyType": "HASH"},
                {"AttributeName": "peak_ic", "KeyType": "RANGE"},
            ],
            "Projection": {"ProjectionType": "ALL"},
        }
    ],
    "BillingMode": "PAY_PER_REQUEST",
}


def _client(service: str) -> Any:
    return boto3.client(
        service,
        region_name=REGION,
        endpoint_url=ENDPOINT,
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.environ.get("AWS_SECRET_ACCESS_KEY", "test"),
    )


def ensure_table(client: Any, table_name: str, schema: dict[str, Any]) -> str:
    try:
        client.describe_table(TableName=table_name)
        return f"exists {table_name}"
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ResourceNotFoundException":
            raise
    client.create_table(TableName=table_name, **schema)
    client.get_waiter("table_exists").wait(TableName=table_name)
    return f"created {table_name}"


def ensure_bucket(client: Any, bucket_name: str) -> str:
    try:
        client.head_bucket(Bucket=bucket_name)
        return f"exists s3://{bucket_name}"
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", ""))
        status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 0) or 0)
        if code not in {"404", "NoSuchBucket", "NotFound"} and status != 404:
            raise
    kwargs: dict[str, Any] = {"Bucket": bucket_name}
    if REGION and REGION != "us-east-1":
        kwargs["CreateBucketConfiguration"] = {"LocationConstraint": REGION}
    client.create_bucket(**kwargs)
    return f"created s3://{bucket_name}"


def main() -> int:
    os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
    os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")
    ddb = _client("dynamodb")
    s3 = _client("s3")
    print(ensure_table(ddb, STORE_TABLE, _STORE_TABLE_SCHEMA))
    print(ensure_table(ddb, SIGNALS_TABLE, _SIGNALS_TABLE_SCHEMA))
    print(ensure_bucket(s3, BUCKET))
    print(f"moto bootstrap ok endpoint={ENDPOINT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
