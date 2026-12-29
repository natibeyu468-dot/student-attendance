"""Runs in AWS Lambda. It is started by an S3 upload or by an API Gateway request."""
import json
import os
from urllib.parse import unquote_plus

import boto3

BUCKET = os.environ["BUCKET"]


def lambda_handler(event, context):
    # 1. S3 upload: write a notice to the log.
    if "Records" in event:
        for record in event["Records"]:
            key = unquote_plus(record["s3"]["object"]["key"])
            size = record["s3"]["object"].get("size", 0)
            print(f"NOTICE: new excuse note uploaded: {key} ({size} bytes)")
        return {"notices": len(event["Records"])}

    # 2. API Gateway request: report how many files are stored.
    s3 = boto3.client("s3", endpoint_url=os.getenv("AWS_ENDPOINT_URL"))
    files = s3.list_objects_v2(Bucket=BUCKET).get("Contents", [])
    print(f"Summary requested: {len(files)} file(s)")
    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps({"bucket": BUCKET, "excuse_note_files": len(files)}),
    }
