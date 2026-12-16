# Sourced by deploy.sh from the release root. The file lives outside releases.
compose_files=(-f compose.ec2.yaml)
private_ip=
if [[ -e runtime/api-private-ip ]]; then
  private_ip=$(<runtime/api-private-ip)
  if [[ ! "$private_ip" =~ ^(10\.[0-9]{1,3}|172\.(1[6-9]|2[0-9]|3[01])|192\.168)\.[0-9]{1,3}\.[0-9]{1,3}$ ]]; then
    echo 'Expected one private IPv4 in runtime/api-private-ip' >&2
    exit 1
  fi
  compose_files+=(-f ops/compose.vpc.yaml)
fi
