#!/usr/bin/env bash
# Create Trabot's server inside the Always Free limits. Run it in Oracle Cloud Shell:
#   curl -fsSL https://raw.githubusercontent.com/Rahul9715/Trabot/main/deploy/oracle/create-server.sh | bash
# Safe to run again: it reuses what exists, so repeat it if Oracle is out of capacity.
set -euo pipefail

NAME=trabot
KEY=$HOME/.ssh/trabot
: "${OCI_TENANCY:?Run this in Oracle Cloud Shell}"
C=$OCI_TENANCY
export OCI_CLI_REGION=${OCI_REGION:?}

die() { echo "Error: $*" >&2; exit 1; }
# First OCID in a list, or nothing. The OCI CLI prints nothing at all for an empty list.
first() { jq -r '.data[0].id // empty' 2>/dev/null || true; }

home=$(oci iam region-subscription list | jq -r '.data[] | select(."is-home-region") | ."region-name"')
[ "$home" = "$OCI_CLI_REGION" ] || die "Free servers only run in your home region, $home. Switch Cloud Shell to it."

servers=$(oci compute instance list -c "$C" --all | jq -r '.data[]? | select(."lifecycle-state" | test("TERMINAT") | not) | ."display-name"')
if grep -qx "$NAME" <<<"$servers"; then
  echo "A server called $NAME already exists."
elif [ -n "$servers" ]; then
  die "Other servers exist ($(tr '\n' ' ' <<<"$servers")), so this one might not be free. Nothing was created."
else
  [ -f "$KEY" ] || ssh-keygen -q -t rsa -b 4096 -N '' -C trabot-cloud-shell -f "$KEY"

  vcn=$(oci network vcn list -c "$C" --display-name "$NAME" --lifecycle-state AVAILABLE | first)
  if [ -z "$vcn" ]; then
    echo "Creating the network"
    vcn=$(oci network vcn create -c "$C" --display-name "$NAME" --dns-label "$NAME" \
      --cidr-blocks '["10.0.0.0/16"]' --wait-for-state AVAILABLE 2>/dev/null | jq -r .data.id)
  fi
  gateway=$(oci network internet-gateway list -c "$C" --vcn-id "$vcn" | first)
  [ -n "$gateway" ] || gateway=$(oci network internet-gateway create -c "$C" --vcn-id "$vcn" --is-enabled true \
    --display-name "$NAME" --wait-for-state AVAILABLE 2>/dev/null | jq -r .data.id)
  routes=$(oci network vcn get --vcn-id "$vcn" | jq -r '.data."default-route-table-id"')
  oci network route-table update --rt-id "$routes" --force --route-rules \
    "[{\"destination\":\"0.0.0.0/0\",\"destinationType\":\"CIDR_BLOCK\",\"networkEntityId\":\"$gateway\"}]" >/dev/null
  subnet=$(oci network subnet list -c "$C" --vcn-id "$vcn" --display-name "$NAME" | first)
  [ -n "$subnet" ] || subnet=$(oci network subnet create -c "$C" --vcn-id "$vcn" --display-name "$NAME" \
    --dns-label "$NAME" --cidr-block 10.0.0.0/24 --wait-for-state AVAILABLE 2>/dev/null | jq -r .data.id)

  # Only these two shapes are Always Free. Arm is tried first; the AMD one has 1 GB of memory.
  created=
  for shape in VM.Standard.A1.Flex VM.Standard.E2.1.Micro; do
    size=()
    [ "$shape" != VM.Standard.A1.Flex ] || size=(--shape-config '{"ocpus":1,"memoryInGBs":2}')
    image=$(oci compute image list -c "$C" --operating-system 'Canonical Ubuntu' --operating-system-version 24.04 \
      --shape "$shape" --sort-by TIMECREATED --sort-order DESC | first)
    [ -n "$image" ] || { echo "No Ubuntu 24.04 image was found for $shape."; continue; }
    for zone in $(oci iam availability-domain list -c "$C" | jq -r '.data[].name'); do
      echo "Asking for $shape in $zone"
      if out=$(oci compute instance launch -c "$C" --availability-domain "$zone" --display-name "$NAME" \
          --shape "$shape" "${size[@]}" --image-id "$image" \
          --subnet-id "$subnet" --assign-public-ip true --ssh-authorized-keys-file "$KEY.pub" --no-retry \
          --wait-for-state RUNNING --max-wait-seconds 600 2>&1); then created=yes; break 2; fi
      if grep -qi 'out of host capacity' <<<"$out"; then echo "Oracle has none free there right now."; continue; fi
      die "Oracle refused: $out"
    done
  done
  [ -n "$created" ] || die "No free server is available right now. Nothing is running. Try again later."
fi

id=$(oci compute instance list -c "$C" --display-name "$NAME" --lifecycle-state RUNNING | first)
[ -n "$id" ] || die "The server exists but is not running yet. Try again in a minute."
oci compute instance get --instance-id "$id" \
  | jq -r '.data | "Server: \(.shape), \(."shape-config".ocpus) CPU, \(."shape-config"."memory-in-gbs") GB, \(."lifecycle-state")"'
ip=$(oci compute instance list-vnics --instance-id "$id" | jq -r '.data[0]."public-ip"')
echo "Address: $ip"
echo "Next: ssh -i ~/.ssh/trabot ubuntu@$ip"
