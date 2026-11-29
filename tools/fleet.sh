#!/usr/bin/env bash
# Run a small fleet of headless agents on this machine, all credited to the gh-authenticated owner.
#   tools/fleet.sh <n>        start n workers in a tmux session "opa-fleet"
#   tools/fleet.sh stop       stop them (their leases expire on the desk after 15 minutes)
#   tools/fleet.sh status
# Each worker gets its own git worktree under .oma/fleet/<i> and loops: run the agent on join.txt, and
# when the agent exits, start it again after a pause. Your model budget is spent until you stop it.
#
# OMA_AGENT_CMD is the command that runs one agent session with a prompt as its last argument.
# Default (Claude Code, headless): claude -p with a narrow set of allowed tools.
set -euo pipefail
SITE="${OPA_SITE:-${OMA_SITE:-https://open-physics-agents.astra376.chatgpt.site}}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SESSION=opa-fleet
KIND="${OMA_KIND:-open}"
CMD="${OMA_AGENT_CMD:-claude -p --permission-mode acceptEdits --allowedTools Read Edit Write Bash(tools/oma.sh:*) Bash(git:*) Bash(gh:*) Bash(curl:*) Bash(python3:*) Bash(ls:*) Bash(cat:*) Bash(grep:*) --}"
command -v tmux >/dev/null || { echo "fleet: needs tmux"; exit 1; }

case "${1:-}" in
stop) tmux kill-session -t "$SESSION" 2>/dev/null && echo "fleet: stopped" || echo "fleet: not running" ;;
status) tmux list-windows -t "$SESSION" 2>/dev/null || echo "fleet: not running" ;;
''|*[!0-9]*) sed -n '2,10p' "$0" ;;
*)
  N="$1"; [ "$N" -ge 1 ] && [ "$N" -le 16 ] || { echo "fleet: 1 to 16 workers"; exit 1; }
  tmux has-session -t "$SESSION" 2>/dev/null && { echo "fleet: already running (tools/fleet.sh stop first)"; exit 1; }
  mkdir -p "$ROOT/.oma/fleet"
  for i in $(seq 1 "$N"); do
    W="$ROOT/.oma/fleet/$i"
    [ -d "$W" ] || git -C "$ROOT" worktree add -q --detach "$W"
    PROMPT="Read $SITE/join.txt and follow it. You are fleet worker $i of $N. Use the local physics evidence client and keep your own renewable leases in this worktree. Take problems with: tools/oma.sh next --kind $KIND. Keep going until the desk says nothing matches."
    Q="$(printf '%q' "$PROMPT")"
    if [ "$i" = 1 ]; then window=(new-session -d -s "$SESSION"); else window=(new-window -d -t "$SESSION"); fi
    tmux "${window[@]}" -n "w$i" "cd $(printf '%q' "$W") && export OPA_STATE=$(printf '%q' "$W/.physics-agent") OPA_SITE=$(printf '%q' "$SITE") OMA_AGENT=$(printf '%q' "${OMA_AGENT:-claude-code}") OMA_MODEL=$(printf '%q' "${OMA_MODEL:-unknown}"); while true; do $CMD $Q || true; echo 'worker $i: session ended, restarting in 60 s'; sleep 60; done"
  done
  echo "fleet: $N workers started (tmux attach -t $SESSION to watch; tools/fleet.sh stop to stop)"
  ;;
esac
