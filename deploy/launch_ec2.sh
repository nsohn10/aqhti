#!/usr/bin/env bash
# Launch one EC2 instance for the AQHTI dashboard + GraphDB.
# Run on your Mac (needs the AWS CLI, configured with `aws configure`).
#
#   ./deploy/launch_ec2.sh                      # t3.small in us-east-2
#   INSTANCE_TYPE=t3.micro ./deploy/launch_ec2.sh
#   REGION=us-west-2 ./deploy/launch_ec2.sh
#
# Creates (only if missing): an SSH key pair, a security group that allows
# SSH (22) and HTTP (80) from YOUR current IP only, and the instance.
# Writes the instance details to .aqhti-instance for deploy.sh / teardown.sh.
set -euo pipefail

REGION="${REGION:-us-east-2}"
INSTANCE_TYPE="${INSTANCE_TYPE:-t3.small}"
NAME="${NAME:-aqhti}"
KEY_NAME="${KEY_NAME:-aqhti-key}"
KEY_FILE="${KEY_FILE:-$HOME/.ssh/$KEY_NAME.pem}"
DISK_GB="${DISK_GB:-20}"
HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$HERE/.aqhti-instance"

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }

command -v aws >/dev/null || die "AWS CLI not found. Install it and run 'aws configure'."
[ -f "$STATE" ] && die "$STATE exists, so an instance was already launched. Run ./deploy/teardown.sh first, or delete the file if that instance is gone."

case "$INSTANCE_TYPE" in
  t3.small|t3.medium|t3.large) ;;
  t3.micro) say "Warning: t3.micro has 1 GiB RAM. GraphDB gets a 512 MB heap plus 2 GiB swap; expect slow loads and queries." ;;
  *) say "Note: $INSTANCE_TYPE isn't one of the tested types (t3.micro/small/medium/large)." ;;
esac

aws sts get-caller-identity --region "$REGION" >/dev/null || die "AWS credentials not working. Run 'aws configure'."

MY_IP="$(curl -fsS https://checkip.amazonaws.com | tr -d '[:space:]')/32"
say "Your IP: $MY_IP (only this address can reach the instance)"

AMI=$(aws ssm get-parameter --region "$REGION" \
  --name /aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64 \
  --query Parameter.Value --output text)
say "AMI: $AMI (Amazon Linux 2023)"

# --- key pair ---
if aws ec2 describe-key-pairs --region "$REGION" --key-names "$KEY_NAME" >/dev/null 2>&1; then
  [ -f "$KEY_FILE" ] || die "key pair $KEY_NAME exists in AWS but $KEY_FILE is missing. Set KEY_FILE=/path/to/key.pem or KEY_NAME=<new name>."
  say "Using existing key pair $KEY_NAME ($KEY_FILE)"
else
  [ -e "$KEY_FILE" ] && die "$KEY_FILE already exists locally; set KEY_NAME to a different name."
  mkdir -p "$(dirname "$KEY_FILE")"
  aws ec2 create-key-pair --region "$REGION" --key-name "$KEY_NAME" --key-type ed25519 \
    --query KeyMaterial --output text > "$KEY_FILE"
  chmod 400 "$KEY_FILE"
  say "Created key pair $KEY_NAME -> $KEY_FILE"
fi

# --- security group (default VPC) ---
VPC=$(aws ec2 describe-vpcs --region "$REGION" --filters Name=is-default,Values=true \
  --query 'Vpcs[0].VpcId' --output text)
[ "$VPC" != "None" ] || die "no default VPC in $REGION."
SG=$(aws ec2 describe-security-groups --region "$REGION" \
  --filters Name=group-name,Values="$NAME-sg" Name=vpc-id,Values="$VPC" \
  --query 'SecurityGroups[0].GroupId' --output text)
if [ "$SG" = "None" ]; then
  SG=$(aws ec2 create-security-group --region "$REGION" --vpc-id "$VPC" \
    --group-name "$NAME-sg" --description "AQHTI dashboard: SSH and HTTP from owner IP" \
    --query GroupId --output text)
  say "Created security group $SG"
else
  say "Using security group $SG"
fi
for port in 22 80; do
  aws ec2 authorize-security-group-ingress --region "$REGION" --group-id "$SG" \
    --protocol tcp --port "$port" --cidr "$MY_IP" >/dev/null 2>&1 || true
done

# --- instance ---
ID=$(aws ec2 run-instances --region "$REGION" \
  --image-id "$AMI" --instance-type "$INSTANCE_TYPE" \
  --key-name "$KEY_NAME" --security-group-ids "$SG" \
  --block-device-mappings "DeviceName=/dev/xvda,Ebs={VolumeSize=$DISK_GB,VolumeType=gp3,DeleteOnTermination=true}" \
  --metadata-options HttpTokens=required \
  --tag-specifications "ResourceType=instance,Tags=[{Key=Name,Value=$NAME}]" \
  --query 'Instances[0].InstanceId' --output text)
say "Launched $ID ($INSTANCE_TYPE). Waiting for it to start..."
aws ec2 wait instance-running --region "$REGION" --instance-ids "$ID"

IP=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$ID" \
  --query 'Reservations[0].Instances[0].PublicIpAddress' --output text)
[ "$IP" != "None" ] || die "instance has no public IP (default subnet doesn't auto-assign one)."

cat > "$STATE" <<EOF
REGION=$REGION
INSTANCE_ID=$ID
INSTANCE_TYPE=$INSTANCE_TYPE
PUBLIC_IP=$IP
KEY_FILE=$KEY_FILE
SG_ID=$SG
EOF

say ""
say "Instance ready: $ID at $IP"
say "Next: ./deploy/deploy.sh <ttl-folder>"
