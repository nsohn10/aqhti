#!/usr/bin/env bash
# Terminate the AQHTI instance (and its disk, including all GraphDB data).
# Run on your Mac. Asks you to type the instance ID before doing anything.
#   ./teardown.sh            # terminate instance
#   ./teardown.sh --all      # also delete the security group
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
STATE="$HERE/.aqhti-instance"
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

[ -f "$STATE" ] || die "no $STATE; nothing to tear down"
# shellcheck disable=SC1090
. "$STATE"

printf 'This permanently terminates %s (%s) and deletes its disk and GraphDB data.\nType the instance ID to confirm: ' "$INSTANCE_ID" "$PUBLIC_IP"
read -r answer
[ "$answer" = "$INSTANCE_ID" ] || die "not confirmed, nothing changed"

aws ec2 terminate-instances --region "$REGION" --instance-ids "$INSTANCE_ID" >/dev/null
echo "Terminating $INSTANCE_ID..."
aws ec2 wait instance-terminated --region "$REGION" --instance-ids "$INSTANCE_ID"
echo "Terminated."

if [ "${1:-}" = "--all" ]; then
  aws ec2 delete-security-group --region "$REGION" --group-id "$SG_ID" && echo "Deleted security group $SG_ID."
fi
rm -f "$STATE"
echo "The SSH key pair and $KEY_FILE were kept for reuse."
