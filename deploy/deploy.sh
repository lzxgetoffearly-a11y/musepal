#!/bin/bash
# MusePal deploy/ops client for authorised developers (Zhixiang, Shilin, ...). No SSH, no server keys:
# everything goes through AWS SSM documents MusePal-* with your own short-lived AWS credentials.
# Setup and rules: docs/DEPLOY.md.
#
#   deploy/deploy.sh status
#   deploy/deploy.sh logs     prod|staging [lines]
#   deploy/deploy.sh jobs     prod|staging [count]
#   deploy/deploy.sh deploy   staging <branch|commit>      # any pushed branch, for testing
#   deploy/deploy.sh release  <commit|main>                # production: must be on main with green CI
#   deploy/deploy.sh rollback prod|staging
#   deploy/deploy.sh tunnel   [local_port]                 # staging API at http://localhost:<port>
#
# Env: AWS_PROFILE (default musepal), MUSEPAL_INSTANCE (default: the EC2 instance tagged Name=musepal-server)
set -euo pipefail
export AWS_PROFILE=${AWS_PROFILE:-musepal} AWS_REGION=${AWS_REGION:-us-east-1} AWS_PAGER=""
usage() { sed -n '2,13p' "$0"; exit 2; }
[ $# -ge 1 ] || usage
INSTANCE=${MUSEPAL_INSTANCE:-$(aws ec2 describe-instances --filters Name=tag:Name,Values=musepal-server \
  Name=instance-state-name,Values=running --query 'Reservations[0].Instances[0].InstanceId' --output text)}
[[ "$INSTANCE" == i-* ]] || { echo "server not found (check AWS_PROFILE / login)"; exit 1; }

run() { # run <document> [json-parameters]
  local doc=$1 params=${2:-"{}"} id status
  id=$(aws ssm send-command --instance-ids "$INSTANCE" --document-name "$doc" --parameters "$params" \
       --comment "$(whoami)@$(hostname -s) $doc" --query Command.CommandId --output text)
  echo "command $id ($doc) sent; waiting..." >&2
  while :; do
    status=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$INSTANCE" --query Status --output text 2>/dev/null || echo Pending)
    case "$status" in Pending|InProgress|Delayed) sleep 3 ;; *) break ;; esac
  done
  aws ssm get-command-invocation --command-id "$id" --instance-id "$INSTANCE" --query StandardOutputContent --output text
  local err; err=$(aws ssm get-command-invocation --command-id "$id" --instance-id "$INSTANCE" --query StandardErrorContent --output text)
  [ -n "$err" ] && [ "$err" != None ] && echo "$err" >&2
  echo "result: $status" >&2
  [ "$status" = Success ]
}
envarg() { case "${1:-}" in prod|staging) ;; *) echo "say prod or staging"; exit 2 ;; esac; }

case "$1" in
  status)   run MusePal-Status ;;
  logs)     envarg "${2:-}"; run MusePal-Logs "{\"env\":[\"$2\"],\"lines\":[\"${3:-200}\"]}" ;;
  jobs)     envarg "${2:-}"; run MusePal-Jobs "{\"env\":[\"$2\"],\"count\":[\"${3:-10}\"]}" ;;
  deploy)   [ "${2:-}" = staging ] || { echo "deploy is for staging; use 'release <commit>' for production"; exit 2; }
            [ -n "${3:-}" ] || usage
            run MusePal-Deploy "{\"env\":[\"staging\"],\"ref\":[\"$3\"]}" ;;
  release)  [ -n "${2:-}" ] || usage
            echo "Releasing '$2' to PRODUCTION (the real board and parents use this)."
            read -r -p "Type 'release' to continue: " ok; [ "$ok" = release ] || exit 1
            run MusePal-Deploy "{\"env\":[\"prod\"],\"ref\":[\"$2\"]}" ;;
  rollback) envarg "${2:-}"; run MusePal-Rollback "{\"env\":[\"$2\"]}" ;;
  tunnel)   p=${2:-8080}
            echo "staging API -> http://localhost:$p  (docs: /docs, parent web: /app/). Ctrl-C to stop."
            aws ssm start-session --target "$INSTANCE" --document-name MusePal-StagingTunnel \
              --parameters "{\"localPortNumber\":[\"$p\"]}" ;;
  *) usage ;;
esac
