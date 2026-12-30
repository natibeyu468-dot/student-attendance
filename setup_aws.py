
"""Creates or updates the AWS resources in LocalStack.

Run this script after LocalStack starts.
This script is intended for local development and simulation.
"""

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

SERVER = "attendance-server"
SERVER_ROLE = "attendance-ec2-role"

GROUP = "attendance-web-sg"
KEY = "attendance-key"

ACCOUNT = "000000000000"
REGION = "us-east-1"

# Amazon Linux 2023 image checked in this LocalStack environment.
EC2_IMAGE_ID = "ami-07518cc94bb750af3"


def aws(service):
    """Create a boto3 client connected to LocalStack."""
    return boto3.client(
        service,
        endpoint_url=os.getenv(
            "S3_ENDPOINT",
            "http://localhost:4566"
        ),
        region_name=REGION,
        aws_access_key_id="test",
        aws_secret_access_key="test"
    )


def make_bucket():
    """Create the S3 bucket if necessary and block public access."""
    client = s3()

    existing = [
        bucket["Name"]
        for bucket in client.list_buckets().get("Buckets", [])
    ]

    if BUCKET not in existing:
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

    files = client.list_objects_v2(
        Bucket=BUCKET
    ).get("Contents", [])

    print(
        "S3 bucket ready:",
        BUCKET,
        "| public access blocked | files:",
        len(files)
    )


def make_role():
    """Create or update the IAM role used by Lambda."""
    iam = aws("iam")

    trust = {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {
                "Service": "lambda.amazonaws.com"
            },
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
            }
        ]
    }

    try:
        iam.create_role(
            RoleName=ROLE,
            AssumeRolePolicyDocument=json.dumps(trust)
        )
    except ClientError as error:
        if error.response["Error"]["Code"] != "EntityAlreadyExists":
            raise

    iam.put_role_policy(
        RoleName=ROLE,
        PolicyName="notes-read-and-logs",
        PolicyDocument=json.dumps(policy)
    )

    print("IAM role ready:", ROLE)

    return iam.get_role(
        RoleName=ROLE
    )["Role"]["Arn"]


def make_function(role_arn):
    """Create or update the Lambda function."""
    client = aws("lambda")
    package = io.BytesIO()

    with zipfile.ZipFile(package, "w") as archive:
        archive.write(
            "lambda/lambda_function.py",
            "lambda_function.py"
        )

    package_bytes = package.getvalue()

    try:
        client.create_function(
            FunctionName=FUNCTION,
            Runtime="python3.12",
            Role=role_arn,
            Handler="lambda_function.lambda_handler",
            Timeout=30,
            Code={"ZipFile": package_bytes},
            Environment={
                "Variables": {
                    "BUCKET": BUCKET
                }
            }
        )

        print("Creating Lambda function:", FUNCTION)

    except ClientError as error:
        if error.response["Error"]["Code"] != "ResourceConflictException":
            raise

        print("Updating existing Lambda function:", FUNCTION)

        client.update_function_code(
            FunctionName=FUNCTION,
            ZipFile=package_bytes
        )

        client.update_function_configuration(
            FunctionName=FUNCTION,
            Role=role_arn,
            Runtime="python3.12",
            Handler="lambda_function.lambda_handler",
            Timeout=30,
            Environment={
                "Variables": {
                    "BUCKET": BUCKET
                }
            }
        )

    print("Waiting for Lambda to become active...")

    client.get_waiter("function_active_v2").wait(
        FunctionName=FUNCTION,
        WaiterConfig={
            "Delay": 5,
            "MaxAttempts": 120
        }
    )

    print("Lambda function ready:", FUNCTION)

    return client.get_function(
        FunctionName=FUNCTION
    )["Configuration"]["FunctionArn"]


def allow(principal, statement):
    """Give a service permission to invoke the Lambda function."""
    try:
        aws("lambda").add_permission(
            FunctionName=FUNCTION,
            StatementId=statement,
            Action="lambda:InvokeFunction",
            Principal=principal
        )

    except ClientError as error:
        if error.response["Error"]["Code"] != "ResourceConflictException":
            raise


def make_trigger(function_arn):
    """Configure S3 uploads to trigger the Lambda function."""
    allow(
        "s3.amazonaws.com",
        "allow-s3"
    )

    s3().put_bucket_notification_configuration(
        Bucket=BUCKET,
        NotificationConfiguration={
            "LambdaFunctionConfigurations": [
                {
                    "LambdaFunctionArn": function_arn,
                    "Events": [
                        "s3:ObjectCreated:*"
                    ]
                }
            ]
        }
    )

    print("S3 trigger ready: every upload starts the Lambda")


def make_api(function_arn):
    """Create or update the API Gateway summary endpoint."""
    client = aws("apigateway")

    existing_apis = client.get_rest_apis().get("items", [])

    matching = [
        item
        for item in existing_apis
        if item["name"] == API
    ]

    if len(matching) > 1:
        raise RuntimeError(
            "More than one API named attendance-api was found. "
            "Stopping to avoid modifying the wrong API."
        )

    if matching:
        api_id = matching[0]["id"]
        print("Existing API Gateway API found:", api_id)
    else:
        api_id = client.create_rest_api(
            name=API,
            description="Student attendance summary API"
        )["id"]

        print("Created API Gateway API:", api_id)

    resources = client.get_resources(
        restApiId=api_id
    ).get("items", [])

    root_resources = [
        item
        for item in resources
        if item["path"] == "/"
    ]

    if not root_resources:
        raise RuntimeError(
            "API Gateway root resource was not found."
        )

    root_id = root_resources[0]["id"]

    summary_resources = [
        item
        for item in resources
        if item["path"] == "/summary"
    ]

    if summary_resources:
        resource_id = summary_resources[0]["id"]
    else:
        resource_id = client.create_resource(
            restApiId=api_id,
            parentId=root_id,
            pathPart="summary"
        )["id"]

    resource = client.get_resources(
        restApiId=api_id
    )["items"]

    summary_resource = next(
        item
        for item in resource
        if item["id"] == resource_id
    )

    methods = summary_resource.get(
        "resourceMethods",
        {}
    )

    if "GET" not in methods:
        client.put_method(
            restApiId=api_id,
            resourceId=resource_id,
            httpMethod="GET",
            authorizationType="NONE"
        )

    integration_uri = (
        f"arn:aws:apigateway:{REGION}:lambda:path/"
        f"2015-03-31/functions/{function_arn}/invocations"
    )

    client.put_integration(
        restApiId=api_id,
        resourceId=resource_id,
        httpMethod="GET",
        type="AWS_PROXY",
        integrationHttpMethod="POST",
        uri=integration_uri
    )

    allow(
        "apigateway.amazonaws.com",
        "allow-api"
    )

    # Deploy on every run so changes to the integration are included.
    client.create_deployment(
        restApiId=api_id,
        stageName="dev"
    )

    print("API Gateway ready. Open this address:")
    print(
        f"http://localhost:4566/_aws/execute-api/"
        f"{api_id}/dev/summary"
    )


def ignore_existing(call, **kwargs):
    """Run an AWS operation and ignore only known duplicate errors."""
    try:
        call(**kwargs)

    except ClientError as error:
        code = error.response["Error"]["Code"]

        if code not in (
            "EntityAlreadyExists",
            "LimitExceeded",
            "InvalidPermission.Duplicate",
            "ResourceAlreadyExistsException"
        ):
            raise


def make_server_role():
    """Create or update the IAM role and instance profile for EC2."""
    iam = aws("iam")

    trust = {
        "Version": "2012-10-17",
        "Statement": [{
            "Effect": "Allow",
            "Principal": {
                "Service": "ec2.amazonaws.com"
            },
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
            }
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

    profile = iam.get_instance_profile(
        InstanceProfileName=SERVER_ROLE
    )["InstanceProfile"]

    existing_roles = [
        item["RoleName"]
        for item in profile.get("Roles", [])
    ]

    if SERVER_ROLE not in existing_roles:
        ignore_existing(
            iam.add_role_to_instance_profile,
            InstanceProfileName=SERVER_ROLE,
            RoleName=SERVER_ROLE
        )

    print("IAM role for EC2 ready:", SERVER_ROLE)


def make_security_group(ec2):
    """Create or update the EC2 security group."""
    found = ec2.describe_security_groups(
        Filters=[
            {
                "Name": "group-name",
                "Values": [GROUP]
            }
        ]
    )["SecurityGroups"]

    if len(found) > 1:
        raise RuntimeError(
            "Multiple attendance security groups found."
        )

    if found:
        group_id = found[0]["GroupId"]
    else:
        group_id = ec2.create_security_group(
            GroupName=GROUP,
            Description="Attendance web server"
        )["GroupId"]

    # HTTP and HTTPS are open for the simulated web server.
    # SSH is added only when MY_IP is explicitly configured.
    rules = [
        (80, "0.0.0.0/0"),
        (443, "0.0.0.0/0")
    ]

    my_ip = os.getenv("MY_IP", "").strip()

    if my_ip:
        if "/" in my_ip:
            raise ValueError(
                "Set MY_IP to an IPv4 address without /32."
            )

        rules.append((22, my_ip + "/32"))
    else:
        print(
            "SSH rule not added: MY_IP is not configured."
        )

    for port, source in rules:
        try:
            ec2.authorize_security_group_ingress(
                GroupId=group_id,
                IpPermissions=[
                    {
                        "IpProtocol": "tcp",
                        "FromPort": port,
                        "ToPort": port,
                        "IpRanges": [
                            {
                                "CidrIp": source
                            }
                        ]
                    }
                ]
            )

        except ClientError as error:
            if error.response["Error"]["Code"] not in (
                "InvalidPermission.Duplicate",
                "InvalidPermission.DuplicateException"
            ):
                raise

        print(f"Port {port} configured for {source}")

    print("Security group ready:", GROUP)

    return group_id


def make_key(ec2):
    """Create an EC2 key pair without overwriting an existing PEM file."""
    names = [
        item["KeyName"]
        for item in ec2.describe_key_pairs().get("KeyPairs", [])
    ]

    if KEY in names:
        print("Existing EC2 key pair found:", KEY)
        return

    material = ec2.create_key_pair(
        KeyName=KEY
    )["KeyMaterial"]

    # Preserve any existing local key file.
    # The newly generated LocalStack key gets a separate filename.
    path = KEY + ".pem"

    if os.path.exists(path):
        path = KEY + ".localstack.pem"

        counter = 2
        while os.path.exists(path):
            path = f"{KEY}.localstack-{counter}.pem"
            counter += 1

    with open(path, "w", encoding="utf-8") as file:
        file.write(material)

    try:
        os.chmod(path, 0o600)
    except OSError:
        pass

    print("New EC2 key pair created:", KEY)
    print("Private key saved to:", path)


def find_server(ec2):
    """Find the project EC2 instance, including a stopped instance."""
    reservations = ec2.describe_instances(
        Filters=[
            {
                "Name": "tag:Name",
                "Values": [SERVER]
            },
            {
                "Name": "instance-state-name",
                "Values": [
                    "pending",
                    "running",
                    "stopping",
                    "stopped"
                ]
            }
        ]
    )["Reservations"]

    instances = [
        instance
        for reservation in reservations
        for instance in reservation.get("Instances", [])
    ]

    if len(instances) > 1:
        raise RuntimeError(
            "Multiple attendance-server instances were found. "
            "Stopping to avoid selecting the wrong instance."
        )

    return instances[0] if instances else None


def make_server():
    """Create or reuse the attendance EC2 instance."""
    ec2 = aws("ec2")

    make_server_role()

    group_id = make_security_group(ec2)

    make_key(ec2)

    server = find_server(ec2)

    if server:
        instance_id = server["InstanceId"]
        state = server["State"]["Name"]

        print(
            "Existing EC2 instance found:",
            instance_id,
            "| state:",
            state
        )

        if state == "stopped":
            print("Starting the existing EC2 instance...")

            ec2.start_instances(
                InstanceIds=[instance_id]
            )

        elif state == "stopping":
            ec2.get_waiter("instance_stopped").wait(
                InstanceIds=[instance_id],
                WaiterConfig={
                    "Delay": 2,
                    "MaxAttempts": 60
                }
            )

            ec2.start_instances(
                InstanceIds=[instance_id]
            )

    else:
        print("Creating a new EC2 instance...")

        images = ec2.describe_images(
            ImageIds=[EC2_IMAGE_ID]
        ).get("Images", [])

        if (
            not images
            or images[0].get("State") != "available"
        ):
            raise RuntimeError(
                f"Required EC2 image {EC2_IMAGE_ID} "
                "is unavailable."
            )

        result = ec2.run_instances(
            ImageId=EC2_IMAGE_ID,
            InstanceType="t2.micro",
            MinCount=1,
            MaxCount=1,
            KeyName=KEY,
            SecurityGroupIds=[group_id],
            IamInstanceProfile={
                "Name": SERVER_ROLE
            },
            TagSpecifications=[
                {
                    "ResourceType": "instance",
                    "Tags": [
                        {
                            "Key": "Name",
                            "Value": SERVER
                        }
                    ]
                }
            ]
        )

        instance_id = result["Instances"][0]["InstanceId"]

    # Wait for the selected instance to become running.
    ec2.get_waiter("instance_running").wait(
        InstanceIds=[instance_id],
        WaiterConfig={
            "Delay": 2,
            "MaxAttempts": 60
        }
    )

    server = ec2.describe_instances(
        InstanceIds=[instance_id]
    )["Reservations"][0]["Instances"][0]

    print(
        "EC2 instance:",
        server["InstanceId"],
        server["InstanceType"],
        server["State"]["Name"]
    )

    return ec2, server


def make_disk(ec2, server):
    """Create or safely reuse the attendance EBS volume and snapshot."""
    volume_name = "attendance-data"
    instance_id = server["InstanceId"]

    found = ec2.describe_volumes(
        Filters=[
            {
                "Name": "tag:Name",
                "Values": [volume_name]
            }
        ]
    ).get("Volumes", [])

    if len(found) > 1:
        raise RuntimeError(
            "Multiple attendance-data volumes were found. "
            "Stopping to avoid selecting the wrong volume."
        )

    if found:
        volume_id = found[0]["VolumeId"]
        print("Existing EBS volume found:", volume_id)

    else:
        volume_id = ec2.create_volume(
            AvailabilityZone=server["Placement"]["AvailabilityZone"],
            Size=8,
            VolumeType="gp3",
            TagSpecifications=[
                {
                    "ResourceType": "volume",
                    "Tags": [
                        {
                            "Key": "Name",
                            "Value": volume_name
                        }
                    ]
                }
            ]
        )["VolumeId"]

        print("New EBS volume created:", volume_id)

        ec2.get_waiter("volume_available").wait(
            VolumeIds=[volume_id],
            WaiterConfig={
                "Delay": 2,
                "MaxAttempts": 60
            }
        )

    volume = ec2.describe_volumes(
        VolumeIds=[volume_id]
    )["Volumes"][0]

    # A volume must be in the same Availability Zone as its instance.
    server_zone = server["Placement"]["AvailabilityZone"]

    if volume["AvailabilityZone"] != server_zone:
        raise RuntimeError(
            f"Volume {volume_id} is in "
            f"{volume['AvailabilityZone']}, but the EC2 instance "
            f"is in {server_zone}. Stopping safely."
        )

    attachments = volume.get("Attachments", [])

    if attachments:
        attached_instances = {
            item["InstanceId"]
            for item in attachments
        }

        if attached_instances != {instance_id}:
            raise RuntimeError(
                f"Volume {volume_id} is attached to "
                f"{attached_instances}, not exclusively to "
                f"{instance_id}. Stopping to protect existing data."
            )

        print("Volume is already attached to the correct instance.")

    else:
        if volume["State"] != "available":
            raise RuntimeError(
                f"Volume {volume_id} is not available. "
                f"Current state: {volume['State']}. "
                "Stopping safely."
            )

        print("Attaching the EBS volume...")

        ec2.attach_volume(
            VolumeId=volume_id,
            InstanceId=instance_id,
            Device="/dev/sdf"
        )

        ec2.get_waiter("volume_in_use").wait(
            VolumeIds=[volume_id],
            WaiterConfig={
                "Delay": 2,
                "MaxAttempts": 60
            }
        )

    # Verify the attachment after the operation.
    volume = ec2.describe_volumes(
        VolumeIds=[volume_id]
    )["Volumes"][0]

    attached_correctly = any(
        item["InstanceId"] == instance_id
        for item in volume.get("Attachments", [])
    )

    if not attached_correctly:
        raise RuntimeError(
            "EBS volume attachment verification failed."
        )

    print(
        "EBS volume:",
        volume_id,
        f"{volume['Size']} GiB",
        volume["State"]
    )

    # Reuse a completed snapshot when available.
    snapshots = ec2.describe_snapshots(
        Filters=[
            {
                "Name": "volume-id",
                "Values": [volume_id]
            }
        ]
    ).get("Snapshots", [])

    completed = [
        item
        for item in snapshots
        if item.get("State") == "completed"
    ]

    if completed:
        snapshot_id = completed[0]["SnapshotId"]
        print("Existing completed EBS snapshot:", snapshot_id)

    else:
        pending = [
            item
            for item in snapshots
            if item.get("State") == "pending"
        ]

        if pending:
            snapshot_id = pending[0]["SnapshotId"]

            print(
                "Existing snapshot is pending:",
                snapshot_id
            )

        else:
            snapshot_id = ec2.create_snapshot(
                VolumeId=volume_id,
                Description="Attendance server backup"
            )["SnapshotId"]

            print("New EBS snapshot created:", snapshot_id)

    print("EBS snapshot:", snapshot_id)


class Tee:
    """Display output and append a copy to the output file."""

    def __init__(self, path):
        self.screen = sys.stdout
        self.file = open(
            path,
            "a",
            encoding="utf-8"
        )

    def write(self, content):
        self.screen.write(content)
        self.file.write(content)

    def flush(self):
        self.screen.flush()
        self.file.flush()

    def close(self):
        self.file.close()


if __name__ == "__main__":
    original_stdout = sys.stdout
    output = Tee("simulation_output.txt")

    try:
        sys.stdout = output

        print("\n========== ATTENDANCE CLOUD SETUP ==========")

        make_bucket()

        role_arn = make_role()
        function_arn = make_function(role_arn)

        make_trigger(function_arn)
        make_api(function_arn)

        ec2, server = make_server()
        make_disk(ec2, server)

        print("\nAll setup operations completed successfully.")
        print("Output saved to simulation_output.txt")

    except Exception as error:
        print("\nSETUP STOPPED:", str(error))
        raise

    finally:
        sys.stdout = original_stdout
        output.close()
