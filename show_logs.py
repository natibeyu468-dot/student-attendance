"""Prints what the Lambda function wrote to CloudWatch Logs."""
from botocore.exceptions import ClientError

from setup_aws import FUNCTION, aws

try:
    events = aws("logs").filter_log_events(logGroupName=f"/aws/lambda/{FUNCTION}")["events"]
except ClientError:
    events = []
for event in events:
    print(event["message"].rstrip())
if not events:
    print("No logs yet. Upload a note or open the API address, wait a moment, and try again.")
