#!/usr/bin/env bash
# Deploys the latest main to the VPS; rolls back if the app is not healthy.
# Installed at /usr/local/sbin/aimusic-deploy as the forced command of the
# GitHub Actions SSH key. Editing this copy does not change the installed one.
set -euo pipefail

main() {
  exec 9>/var/lock/aimusic-deploy.lock
  flock -w 600 9

  cd /opt/aimusic
  local compose=(docker compose -f docker-compose.yml -f deploy/docker-compose.traefik.yml)
  local container=aimusic-aimusic-1 previous
  previous=$(git rev-parse HEAD)

  docker tag "$(docker inspect "$container" --format '{{.Image}}')" ai-music-studio:rollback
  git fetch --quiet origin main
  git reset --quiet --hard origin/main
  echo "Deploying $(git log -1 --format='%h %s') (was ${previous:0:7})"

  # --wait fails if the container's health check does not pass
  if "${compose[@]}" up -d --build --wait --wait-timeout 120; then
    echo "Deployed and healthy."
    return 0
  fi

  echo "Deploy FAILED; rolling back to ${previous:0:7}" >&2
  docker logs --tail 30 "$container" >&2 || true
  git reset --quiet --hard "$previous"
  docker tag ai-music-studio:rollback ai-music-studio:latest
  "${compose[@]}" up -d --no-build --wait --wait-timeout 120 >&2
  echo "Rolled back." >&2
  return 1
}

main
exit
