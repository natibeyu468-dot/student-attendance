
"""Creates the AWS resources in LocalStack. Run it after every LocalStack start."""
import io
import json
import os
import sys
import zipfile

import boto3
from botocore.exceptions import ClientError
from dotenv import load_dotenv

load_dotenv()
from app import BUCKET, s3

FUNCTION = "attendance-note-notice"
ROLE = "attendance-lambda-role"
API = "attendance-api"
SERVER, SERVER_ROLE = "attendance-server", "attendance-ec2-role"
GROUP, KEY = "attendance-web-sg", "attendance-key"
ACCOUNT, REGION = "000000000000", "us-east-1"


def aws(service):
    return boto3.client(
        service,
        endpoint_url=os.getenv("S3_ENDPOINT", "http://localhost:4566"),
        region_name=REGION,
        aws_access_key_id="test",
        aws_secret_access_key="test"
    )


def make_bucket():
    client = s3()

    if BUCKET not in [b["Name"] for b in client.list_buckets()["Buckets"]]:
        client.create_bucket(Bucket=BUCKET)

    client.put_public_access_block(
        Bucket=BUCKET,
        PublicAccessBlockConfiguration={
            "BlockPublicAcls": True,
            "IgnorePublicAcls": True,
            "BlockPublicPolicy": True,
            "RestrictPublicBuckets": True,
        },
    )

    files = client.list_objects_v2(Bucket=BUCKET).get("Contents", [])
    print("S3 bucket ready:", BUCKET, "| public access blocked | files:", len(files))


def make_role():
    iam = aws("iam")

    trust = {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Service": "lambda.amazonaws.com"},
            "Action": "sts:AssumeRole"
        }]
    }

    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": [
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents"
                ],
                "Resource": "*"
            },
            {
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": f"arn:aws:s3:::{BUCKET}"
            },
            {
                "Effect": "Allow",
                "Action": "s3:GetObject",
                "Resource": f"arn:aws:s3:::{BUCKET}/*"
            },
        ]
    }

    try:
        iam.create_role(
            RoleName=ROLE,
            AssumeRolePolicyDocument=json.dumps(trust)
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "EntityAlreadyExists":
            raise

    iam.put_role_policy(
        RoleName=ROLE,
        PolicyName="notes-read-and-logs",
        PolicyDocument=json.dumps(policy)
    )

    print("IAM role ready:", ROLE)
    return iam.get_role(RoleName=ROLE)["Role"]["Arn"]


def make_function(role_arn):
    client = aws("lambda")
    package = io.BytesIO()

    with zipfile.ZipFile(package, "w") as z:
        z.write("lambda/lambda_function.py", "lambda_function.py")

    try:
        client.create_function(
            FunctionName=FUNCTION,
            Runtime="python3.12",
            Role=role_arn,
            Handler="lambda_function.lambda_handler",
            Timeout=30,
            Code={"ZipFile": package.getvalue()},
            Environment={"Variables": {"BUCKET": BUCKET}}
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceConflictException":
            raise

        client.update_function_code(
            FunctionName=FUNCTION,
            ZipFile=package.getvalue()
        )

    print("Waiting for Lambda (the first time can take a few minutes)...")

    client.get_waiter("function_active_v2").wait(
        FunctionName=FUNCTION,
        WaiterConfig={"Delay": 5, "MaxAttempts": 120}
    )

    print("Lambda function ready:", FUNCTION)

    return client.get_function(
        FunctionName=FUNCTION
    )["Configuration"]["FunctionArn"]


def allow(principal, statement):
    try:
        aws("lambda").add_permission(
            FunctionName=FUNCTION,
            StatementId=statement,
            Action="lambda:InvokeFunction",
            Principal=principal
        )
    except ClientError as e:
        if e.response["Error"]["Code"] != "ResourceConflictException":
            raise


def make_trigger(function_arn):
    allow("s3.amazonaws.com", "allow-s3")

    s3().put_bucket_notification_configuration(
        Bucket=BUCKET,
        NotificationConfiguration={
            "LambdaFunctionConfigurations": [
                {
                    "LambdaFunctionArn": function_arn,
                    "Events": ["s3:ObjectCreated:*"]
                }
            ]
        }
    )

    print("S3 trigger ready: every upload starts the Lambda")


def make_api(function_arn):
    api = aws("apigateway")

    found = [
        a["id"]
        for a in api.get_rest_apis()["items"]
        if a["name"] == API
    ]

    if found:
        api_id = found[0]
    else:
        api_id = api.create_rest_api(name=API)["id"]

        root = [
            r for r in api.get_resources(restApiId=api_id)["items"]
            if r["path"] == "/"
        ][0]["id"]

        resource = api.create_resource(
            restApiId=api_id,
            parentId=root,
            pathPart="summary"
        )["id"]

        api.put_method(
            restApiId=api_id,
            resourceId=resource,
            httpMethod="GET",
            authorizationType="NONE"
        )

        api.put_integration(
            restApiId=api_id,
            resourceId=resource,
            httpMethod="GET",
            type="AWS_PROXY",
            integrationHttpMethod="POST",
            uri=(
                f"arn:aws:apigateway:{REGION}:lambda:path/"
                f"2015-03-31/functions/{function_arn}/invocations"
            )
        )

        api.create_deployment(
            restApiId=api_id,
            stageName="dev"
        )

    allow("apigateway.amazonaws.com", "allow-api")

    print("API Gateway ready. Open this address:")
    print(f"http://localhost:4566/_aws/execute-api/{api_id}/dev/summary")


def ignore_existing(call, **kwargs):
    """Runs an AWS call and carries on if the thing already exists."""
    try:
        call(**kwargs)
    except ClientError as e:
        if e.response["Error"]["Code"] not in (
            "EntityAlreadyExists",
            "LimitExceeded",
            "InvalidPermission.Duplicate"
        ):
            raise


def make_server_role():
    iam = aws("iam")

    trust = {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {"Service": "ec2.amazonaws.com"},
            "Action": "sts:AssumeRole"
        }]
    }

    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": f"arn:aws:s3:::{BUCKET}"
            },
            {
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:DeleteObject"
                ],
                "Resource": f"arn:aws:s3:::{BUCKET}/*"
            },
        ]
    }

    ignore_existing(
        iam.create_role,
        RoleName=SERVER_ROLE,
        AssumeRolePolicyDocument=json.dumps(trust)
    )

    iam.put_role_policy(
        RoleName=SERVER_ROLE,
        PolicyName="notes-read-write",
        PolicyDocument=json.dumps(policy)
    )

    ignore_existing(
        iam.create_instance_profile,
        InstanceProfileName=SERVER_ROLE
    )

    ignore_existing(
        iam.add_role_to_instance_profile,
        InstanceProfileName=SERVER_ROLE,
        RoleName=SERVER_ROLE
    )

    print("IAM role for EC2 ready:", SERVER_ROLE)


def make_security_group(ec2):
    found = ec2.describe_security_groups(
        Filters=[
            {"Name": "group-name", "Values": [GROUP]}
        ]
    )["SecurityGroups"]

    group_id = (
        found[0]["GroupId"]
        if found
        else ec2.create_security_group(
            GroupName=GROUP,
            Description="Attendance web server"
        )["GroupId"]
    )

    my_ip = os.getenv("MY_IP", "203.0.113.10") + "/32"

    for port, source in (
        (80, "0.0.0.0/0"),
        (443, "0.0.0.0/0"),
        (22, my_ip)
    ):
        ignore_existing(
            ec2.authorize_security_group_ingress,
            GroupId=group_id,
            IpPermissions=[
                {
                    "IpProtocol": "tcp",
                    "FromPort": port,
                    "ToPort": port,
                    "IpRanges": [{"CidrIp": source}]
                }
            ]
        )

        print(f"Port {port} open to {source}")

    print("Security group ready:", GROUP)
    return group_id


def make_key(ec2):
    names = [
        k["KeyName"]
        for k in ec2.describe_key_pairs()["KeyPairs"]
    ]

    if KEY not in names:
        material = ec2.create_key_pair(
            KeyName=KEY
        )["KeyMaterial"]

        with open(KEY + ".pem", "w") as f:
            f.write(material)

    print("Key pair ready:", KEY)


def find_server(ec2):
    reservations = ec2.describe_instances(
        Filters=[
            {"Name": "tag:Name", "Values": [SERVER]},
            {
                "Name": "instance-state-name",
                "Values": ["pending", "running"]
            }
        ]
    )["Reservations"]

    return reservations[0]["Instances"][0] if reservations else None


def make_server():
    ec2 = aws("ec2")

    make_server_role()
    group_id = make_security_group(ec2)
    make_key(ec2)

    server = find_server(ec2)

    if not server:
        # Use the verified Amazon Linux 2023 image.
        image_id = "ami-07518cc94bb750af3"

        images = ec2.describe_images(
            ImageIds=[image_id]
        )["Images"]

        if not images or images[0].get("State") != "available":
            raise RuntimeError(
                f"Required EC2 image {image_id} is unavailable."
            )

        ec2.run_instances(
            ImageId=image_id,
            InstanceType="t2.micro",
            MinCount=1,
            MaxCount=1,
            KeyName=KEY,
            SecurityGroupIds=[group_id],
            IamInstanceProfile={"Name": SERVER_ROLE},
            TagSpecifications=[
                {
                    "ResourceType": "instance",
                    "Tags": [
                        {"Key": "Name", "Value": SERVER}
                    ]
                }
            ]
        )

        ec2.get_waiter("instance_running").wait(
            Filters=[
                {"Name": "tag:Name", "Values": [SERVER]}
            ],
            WaiterConfig={"Delay": 2, "MaxAttempts": 60}
        )

        server = find_server(ec2)

    print(
        "EC2 instance:",
        server["InstanceId"],
        server["InstanceType"],
        server["State"]["Name"]
    )

    return ec2, server


def make_disk(ec2, server):
    tag = [
        {"Key": "Name", "Value": "attendance-data"}
    ]

    found = ec2.describe_volumes(
        Filters=[
            {"Name": "tag:Name", "Values": ["attendance-data"]}
        ]
    )["Volumes"]

    if found:
        volume_id = found[0]["VolumeId"]
    else:
        volume_id = ec2.create_volume(
            AvailabilityZone=server["Placement"]["AvailabilityZone"],
            Size=8,
            VolumeType="gp3",
            TagSpecifications=[
                {
                    "ResourceType": "volume",
                    "Tags": tag
                }
            ]
        )["VolumeId"]

        ec2.get_waiter("volume_available").wait(
            VolumeIds=[volume_id]
        )

        ec2.attach_volume(
            VolumeId=volume_id,
            InstanceId=server["InstanceId"],
            Device="/dev/sdf"
        )

    volume = ec2.describe_volumes(
        VolumeIds=[volume_id]
    )["Volumes"][0]

    print(
        "EBS volume:",
        volume_id,
        f"{volume['Size']} GiB",
        volume["State"]
    )

    snapshots = ec2.describe_snapshots(
        Filters=[
            {"Name": "volume-id", "Values": [volume_id]}
        ]
    )["Snapshots"]

    snapshot_id = (
        snapshots[0]["SnapshotId"]
        if snapshots
        else ec2.create_snapshot(
            VolumeId=volume_id,
            Description="Attendance server backup"
        )["SnapshotId"]
    )

    print("EBS snapshot:", snapshot_id)


class Tee:
    """Shows output on screen and saves a copy to a file."""

    def __init__(self, path):
        self.screen = sys.stdout
        self.file = open(path, "w", encoding="utf-8")

    def write(self, text):
        self.screen.write(text)
        self.file.write(text)

    def flush(self):
        self.screen.flush()
        self.file.flush()


if __name__ == "__main__":
    sys.stdout = Tee("simulation_output.txt")

    make_bucket()
    arn = make_function(make_role())
    make_trigger(arn)
    make_api(arn)
    make_disk(*make_server())

    print("All resources are ready. Output saved to simulation_output.txt")
