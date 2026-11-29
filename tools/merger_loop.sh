#!/usr/bin/env bash
# The hosted cron calls a finite reconciliation pass. Restore an archived worker with OPA_ARCHIVE_LEAN=1.
if [[ "${OPA_ARCHIVE_LEAN:-0}" != 1 ]]; then
  export GITHUB_TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
  exec node "$(dirname "$0")/physics-ci.mjs" merge-ready
fi
# The merger: one long-running trusted job that gives every finished check-proof run its verdict (tools/verdict_one.sh)
# and runs the backlog pass (tools/backlog_pass.sh) when the API budget allows. One runner slot instead of one queued
# verdict job per proof. Never checks out or runs pull request code.
# GitHub's API budget for GITHUB_TOKEN is shared by every job of the repository, so polling is kept cheap: the runs
# in progress are listed every loop (1-2 calls) and a run that leaves that list is read once; a full scan of the last
# three hours runs every 10 minutes, in bounded time slices (GitHub returns at most 1,000 runs per query: a single query
# over hours silently dropped the oldest runs, whose proofs then waited for hours without a verdict).
# v3: a green check run means accepted and its title carries the PR number, so accepted runs need no artifact
# download; the loop also restarts itself on a new version of this script pushed to main (state kept in done/).
# v4: verdicts go oldest pull request first (the filing order decides who solves a problem first), slots fed without a barrier,
# loop so polling never pauses for long; runs listed in base/tools/requeue.tsv (lost by earlier versions) are given
# their verdict once; an accepted run whose merge was refused is retried even after a restart; credits that the site
# did not record are retried every 10 minutes.
# Needs: GH_TOKEN REPO [OMA_SITE]; base/ (a checkout of main) in the current directory.
set -uo pipefail
export MERGER_V2=1 MERGER_V3=1
# Requests above this tested ceiling cannot grant extra admissions.
MAX_TRIAL_SLOTS=56
# Every GitHub call has a time limit: one call that never answers must not stall all verdicts.
GH_BIN="$(type -P gh)"; export GH_BIN
ROOT="$PWD"; mkdir -p "$ROOT/done" "$ROOT/remerge"
# API calls use the GitHub App's installation token when the App is set up (secrets OMA_APP_ID and
# OMA_APP_PRIVATE_KEY: its own budget, 15,000 calls an hour, apart from GITHUB_TOKEN's, which check-proof and the
# batch checker share), else GITHUB_TOKEN. Git pushes always use the checkout's GITHUB_TOKEN (a push made with an App
# token would start the push workflows on main). The token lasts an hour; app_token() mints a new one every 45 minutes.
export GH_TOKEN_BASE="$GH_TOKEN" OMA_TOKEN_FILE="$ROOT/.app_token"
gh() { local T=""; [ -s "$OMA_TOKEN_FILE" ] && T=$(cat "$OMA_TOKEN_FILE"); GH_TOKEN="${T:-$GH_TOKEN_BASE}" timeout 90 "$GH_BIN" "$@"; }
export -f gh
app_token() {  # mint an installation token for this repository from the App's key; on any failure, GITHUB_TOKEN
  [ -n "${OMA_APP_ID:-}" ] && [ -n "${OMA_APP_KEY:-}" ] || return 0
  [ -s "$OMA_TOKEN_FILE" ] && [ $(( $(date -u +%s) - $(stat -c %Y "$OMA_TOKEN_FILE") )) -lt 2700 ] && return 0
  local K NOW H P S J INST TOK; K=$(umask 077; mktemp); printf '%s\n' "$OMA_APP_KEY" > "$K"; NOW=$(date -u +%s)
  b64u() { openssl base64 -A | tr '+/' '-_' | tr -d '='; }
  H=$(printf '{"alg":"RS256","typ":"JWT"}' | b64u)
  P=$(printf '{"iat":%d,"exp":%d,"iss":"%s"}' $((NOW - 60)) $((NOW + 540)) "$OMA_APP_ID" | b64u)
  S=$(printf '%s.%s' "$H" "$P" | openssl dgst -sha256 -sign "$K" 2>/dev/null | b64u); rm -f "$K"
  J="$H.$P.$S"
  INST=$(curl -sS -m 30 -H "Authorization: Bearer $J" -H "Accept: application/vnd.github+json" "https://api.github.com/repos/$REPO/installation" | jq -r '.id // empty' 2>/dev/null)
  [ -n "$INST" ] && TOK=$(curl -sS -m 30 -X POST -H "Authorization: Bearer $J" -H "Accept: application/vnd.github+json" "https://api.github.com/app/installations/$INST/access_tokens" | jq -r '.token // empty' 2>/dev/null)
  if [ -n "${TOK:-}" ]; then
    echo "::add-mask::$TOK"; (umask 077; printf '%s' "$TOK" > "$OMA_TOKEN_FILE.tmp") && mv "$OMA_TOKEN_FILE.tmp" "$OMA_TOKEN_FILE"
    echo "merger: GitHub App token minted (installation $INST)"
  else
    echo "merger: GitHub App token not minted, using GITHUB_TOKEN"
    # an expired token must not stay in use: drop it once it is older than 55 minutes
    [ -s "$OMA_TOKEN_FILE" ] && [ $(( NOW - $(stat -c %Y "$OMA_TOKEN_FILE") )) -ge 3300 ] && rm -f "$OMA_TOKEN_FILE"
  fi
  return 0
}
app_token
# GitHub's job timeout includes standby. The shell keeps its PID across an exec
# reload, including a reload from a version that did not export the job start.
if [ -z "${MERGER_JOB_START:-}" ]; then
  MERGER_JOB_START=$(date -u +%s)
  STEP_AGE=$(ps -o etimes= -p "$$" 2>/dev/null | tr -d ' ')
  if [[ "$STEP_AGE" =~ ^[0-9]+$ ]]; then MERGER_JOB_START=$(( MERGER_JOB_START - STEP_AGE )); fi
  if [[ ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]]; then
    # The run's creation time can precede runner assignment by hours. Use this
    # attempt's merge job, including checkout. One read for the life of the job.
    JOB_STARTED=$(gh api "repos/$REPO/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT/jobs" \
      --jq '[.jobs[] | select(.name == "merge") | .started_at] | if length == 1 then .[0] else empty end' 2>/dev/null) || JOB_STARTED=""
    if [ -n "$JOB_STARTED" ]; then
      JOB_EPOCH=$(date -u -d "$JOB_STARTED" +%s 2>/dev/null) || JOB_EPOCH=""
      if [[ "$JOB_EPOCH" =~ ^[1-9][0-9]*$ ]] && (( JOB_EPOCH <= MERGER_JOB_START )); then MERGER_JOB_START=$JOB_EPOCH; fi
    fi
  fi
  export MERGER_JOB_START
fi
export CREDIT_RETRY_FILE="$ROOT/credit_retry.txt"; touch "$CREDIT_RETRY_FILE"
# Credit ledger: credit.sh appends a line per merge (tools/ledger_entry.py), tools/ledger_post.sh sends them to the site.
export LEDGER_FILE="$ROOT/ledger.jsonl"; touch "$LEDGER_FILE"
SELF="$ROOT/base/tools/merger_loop.sh"; SELF_SHA=$(sha1sum "$SELF" | cut -d' ' -f1)
# Hand-over without a gap: a job lasts at most 6 hours and a new one waits in GitHub's runner queue (behind hundreds of
# proof checks) before it starts, so the next merger is started early (every 20 minutes, no concurrency group) and
# waits on standby until the running merger ends. A job that finds a merger with more than 75 minutes left, or another
# standby, stops at once (a few seconds of a runner).
INITIAL_BACK=10800
if [ -z "${MERGER_RESUME:-}" ] && [ -n "${GITHUB_RUN_ID:-}" ]; then
  TOOK_OVER=0
  SB_FAIL=0
  while :; do
    # a standby can wait over an hour: renew the App token here too (it lasts 1 h; an expired one made every call
    # below fail and the standby loop spin silently on 28 Nov, 20:57-21:51, after its merger had ended)
    app_token
    if ! gh api "repos/$REPO/actions/workflows/backlog.yml/runs?status=in_progress&per_page=30" \
      --jq '.workflow_runs[] | [.id, (.run_started_at // .created_at)] | @tsv' > mergers.tsv 2>/dev/null; then
      SB_FAIL=$((SB_FAIL + 1)); echo "merger: standby check failed ($SB_FAIL in a row)"
      # after 5 failures in a row, drop the App token: the next try mints a new one or falls back to GITHUB_TOKEN
      [ "$SB_FAIL" -ge 5 ] && rm -f "$OMA_TOKEN_FILE"
      sleep 30; continue
    fi
    SB_FAIL=0
    MINE=$(awk -F'\t' -v me="$GITHUB_RUN_ID" '$1 == me {print $2}' mergers.tsv); MINE=${MINE:-$(date -u +%FT%TZ)}
    OLDEST=$(awk -F'\t' -v me="$GITHUB_RUN_ID" '$1 != me' mergers.tsv | sort -t$'\t' -k2 | head -n 1)
    [ -n "$OLDEST" ] || break                                   # no other merger: this one works
    TKO=$(cat base/tools/merger_takeover 2>/dev/null | tr -cd '0-9'); TKO=${TKO:-0}
    OSTART=$(printf '%s' "$OLDEST" | cut -f2)
    [[ "$OSTART" > "$MINE" ]] && break                          # the others started after this one: this one works
    LEFT=$(( $(date -u -d "$OSTART" +%s) + ${MERGER_SECONDS:-20400} + 300 - $(date -u +%s) ))
    OTHERS=$(awk -F'\t' -v me="$GITHUB_RUN_ID" -v o="$OSTART" -v m="$MINE" '$1 != me && $2 > o && $2 < m' mergers.tsv | wc -l)
    # a takeover asked on main (tools/merger_takeover, a unix time): a merger started before it stops at its next
    # pass, and a job started after it waits on standby for that instead of leaving
    [ "$(date -u -d "$OSTART" +%s)" -lt "$TKO" ] && [ "$(date -u -d "$MINE" +%s)" -ge "$TKO" ] && [ "$OTHERS" = 0 ] && LEFT=1
    if [ "$OTHERS" -gt 0 ] || [ "$LEFT" -gt 4500 ]; then
      echo "merger: another merger is running (${LEFT}s left, $OTHERS on standby): nothing to do"; exit 0
    fi
    echo "merger: standby, the running merger ends in about ${LEFT}s"; TOOK_OVER=1; sleep 60
  done
  # taking over from a merger that just ended: it handled everything but the last minutes
  [ "$TOOK_OVER" = 1 ] && INITIAL_BACK=2400
fi
if [ -n "${MERGER_RESUME:-}" ]; then
  # restarted by an older version of this loop after an update: same job, same deadline, same state
  START=$MERGER_START; END=$MERGER_END; BPID=${MERGER_BPID:-}; LAST_BACKLOG=${MERGER_LAST_BACKLOG:-0}; LAST_SCAN=0
  INITIAL_BACK=${MERGER_INITIAL_BACK:-10800}
  touch "$ROOT/watch.txt" "$ROOT/prev_inprog.tsv"
  echo "merger: resumed on version $SELF_SHA"
else
  : > "$ROOT/watch.txt"; : > "$ROOT/prev_inprog.tsv"
  START=$(date -u +%s); END=$(( START + ${MERGER_SECONDS:-20400} ))   # 5 h 40 min, under the 6 h job limit
  BPID=""; LAST_BACKLOG=0; LAST_SCAN=0
fi
# START stays the actual takeover time for the discovery window. Cap only the
# shutdown deadline, including one inherited from an older dispatcher.
JOB_END=$(( MERGER_JOB_START + ${MERGER_SECONDS:-20400} ))
if (( END > JOB_END )); then END=$JOB_END; fi
echo "merger: job deadline $(date -u -d "@$END" +%FT%TZ)"
touch "$ROOT/queue.tsv"
SLOTS=${SLOTS:-32}; declare -A SPID; LAST_REFRESH=0; LAST_OLD=0; OLDJOBS=1; LAST_CREDIT=0; REQ_SHA=""; CPID=""
source "$ROOT/base/tools/merger_workers.sh" || exit 1
source "$ROOT/base/tools/merger_order.sh" || exit 1
source "$ROOT/base/tools/merger_pick.sh" || exit 1
ORDER_DIR=$(mktemp -d "$ROOT/merger-order.XXXXXXXX") || ORDER_DIR=""
ORDER_ROWS="$ROOT/review-rows"; mkdir -p "$ORDER_ROWS" || ORDER_DIR=""
ORDER_SEQ=0; ORDER_BROKEN=0; LAST_ORDER_RETRY=0
declare -A SLOT_HEADS=() SLOT_TICKET=() SLOT_ROW=() SLOT_FAST=()
wait_slots() {
  local i
  for i in "${!SPID[@]}"; do
    [ -n "${SPID[$i]:-}" ] && wait "${SPID[$i]}" 2>/dev/null
    SPID[$i]=""
  done
  finish_slot_sync wait
}
iso() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }
nap() { local S=$1 L=$(( END - $(date -u +%s) )); [ "$S" -gt "$L" ] && S=$L; [ "$S" -gt 0 ] && sleep "$S"; return 0; }
# The merger's state (the queue, what was given, refused merges to retry, credits to resend) is pushed every 5 minutes
# to the branch merger-state, as one commit that replaces the previous one, and read back by the next merger: a
# hand-over used to drop the whole queue (2,805 items on 28 November). Git, not the API: no budget. Never main.
state_save() {
  local D="$ROOT/state_out" G="git -C $ROOT/base" T C F; rm -rf "$D" && mkdir -p "$D" || return 1
  # An unreadable queue or receipt directory must leave the previous checkpoint in place.
  cp "$ROOT/queue.tsv" "$D/queue.tsv" && ls "$ROOT/done" > "$D/done.list" || return 1
  if compgen -G "$ORDER_ROWS/[!.]*" >/dev/null; then
    python3 -I "$ROOT/base/tools/merger_turn.py" checkpoint "$ORDER_ROWS" "$D" || return 1
  fi
  (cd "$ROOT/remerge" || exit 1
   shopt -s nullglob
   for F in *; do
     [ -f "$F" ] || continue
     N=$(cat "$F") || { [[ ! -e $F ]] && continue; exit 1; }
     printf '%s\t%s\n' "$F" "$N" || exit 1
   done; exit 0) > "$D/remerge.tsv" || return 1
  if [[ -e "$ROOT/rejected.txt" ]]; then cp "$ROOT/rejected.txt" "$D/rejected.txt" || return 1
  else : > "$D/rejected.txt" || return 1; fi
  # Save every unconfirmed credit, including the one currently being retried.
  python3 -I "$ROOT/base/tools/credit_retries.py" snapshot > "$D/credit_retry.txt" || return 1
  date -u +%s > "$D/saved" || return 1
  tail -n 400 "$ROOT/vlog.txt" > "$D/vlog.txt" 2>/dev/null || : > "$D/vlog.txt"
  { tail -n 40 "$ROOT/merger_out.txt" 2>/dev/null; } > "$D/status.txt"
  T=$(for F in queue.tsv done.list remerge.tsv rejected.txt credit_retry.txt saved vlog.txt status.txt; do
        printf '100644 blob %s\t%s\n' "$($G hash-object -w "$D/$F")" "$F"; done | $G mktree) || return 0
  C=$($G -c user.name=oma-merger -c user.email=oma-merger@users.noreply.github.com commit-tree "$T" -m "merger state") || return 0
  timeout 60 $G push -q --force origin "$C:refs/heads/merger-state" 2>/dev/null && echo "merger: state saved ($(wc -l < "$D/queue.tsv") queued)"
  LAST_STATE=$(date -u +%s)
}
state_load() {  # a new merger (not a restart in place): what the previous one left, if it is less than 12 hours old
  local G="git -C $ROOT/base" S
  local rc ref files F D N delay=5
  while ! timeout 60 $G fetch -q --depth 1 origin refs/heads/merger-state; do
    # ls-remote exits 2 only when the server answered and the branch is absent.
    # A network failure must not allow a cold runner to publish an empty queue.
    rc=0; timeout 30 $G ls-remote --exit-code --refs origin refs/heads/merger-state >/dev/null || rc=$?
    if (( rc == 2 )); then echo "merger: no saved state"; return 0; fi
    (( $(date -u +%s) + delay < END )) || return 1
    echo "merger: cannot fetch checkpoint, retrying in ${delay}s" >&2
    sleep "$delay"; (( delay >= 30 )) || delay=$(( delay * 2 > 30 ? 30 : delay * 2 ))
  done
  ref=$($G rev-parse --verify 'FETCH_HEAD^{commit}') && S=$($G show "$ref:saved") || return 1
  [[ $S =~ ^[1-9][0-9]{0,9}$ ]] || return 1
  [ $(( $(date -u +%s) - S )) -lt 43200 ] || { echo "merger: saved state too old, ignored"; return 0; }
  D=$(mktemp -d "$ROOT/state-load.XXXXXXXX") || return 1
  files=$($G ls-tree --name-only "$ref") || return 1
  for F in queue.tsv done.list remerge.tsv rejected.txt credit_retry.txt; do
    if grep -Fqx "$F" <<< "$files"; then $G show "$ref:$F" > "$D/$F" || return 1
    elif [[ $F == queue.tsv || $F == done.list ]]; then return 1
    else : > "$D/$F" || return 1; fi   # older checkpoints predate some of the retry files
  done
  cat "$D/queue.tsv" >> "$ROOT/queue.tsv" || return 1
  (cd "$ROOT/done" && awk '/^[A-Za-z0-9._-]+$/' "$D/done.list" | xargs -r touch --) || return 1
  while IFS=$'\t' read -r F N; do
    if [[ "$F" =~ ^[0-9]+$ && "$N" =~ ^[0-9]+$ ]]; then echo "$N" > "$ROOT/remerge/$F" || return 1; fi
  done < "$D/remerge.tsv"
  cat "$D/rejected.txt" >> "$ROOT/rejected.txt" && cat "$D/credit_retry.txt" >> "$CREDIT_RETRY_FILE" || return 1
  rm -rf "$D"
  echo "merger: resumed the saved state of $(iso "$S"): $(wc -l < "$ROOT/queue.tsv") queued, $(ls "$ROOT/done" | wc -l) given"
}
LAST_STATE=0
JQ_RUN='[.id, .head_sha, .run_attempt, .html_url, .updated_at, (.conclusion // ""), (.display_title // "")] | @tsv'
remaining() { gh api rate_limit --jq '"\(.resources.core.remaining) \(.resources.core.reset)"' 2>/dev/null || echo "999 0"; }
budget() {  # never let the repository run dry: other jobs (checks, deploys) need the API too; GraphQL is checked too
  local rem reset grem greset limit glimit gused; read -r rem reset grem greset limit glimit gused < <(gh api rate_limit --jq '"\(.resources.core.remaining) \(.resources.core.reset) \(.resources.graphql.remaining) \(.resources.graphql.reset) \(.resources.core.limit) \(.resources.graphql.limit) \(.resources.graphql.used)"' 2>/dev/null || echo "999 0 999 0 0")
  local NOWB TARGET_SLOTS CAP=$SLOTS disk_ok=0 free
  NOWB=$(date -u +%s); review_worker_target "$NOWB"
  echo "$(date -u +%H:%M:%S) budget ($([ -s "$OMA_TOKEN_FILE" ] && echo "App token" || echo GITHUB_TOKEN), limit ${limit:-0}): core $rem, graphql $grem, queue $(wc -l < "$ROOT/queue.tsv"), busy $(cat "$ROOT/busy" 2>/dev/null || echo ?)/$TARGET_SLOTS" >> "$ROOT/merger_out.txt"
  if (( TARGET_SLOTS > SLOTS )); then
    free=$(df -Pm "$ROOT" | awk 'NR == 2 {print $4}') || free=""
    # Fetched objects accumulate even in already allocated slots. Leave room
    # for a checkout refresh and the 3 GiB reserve before issuing extra work.
    if [[ $free =~ ^[0-9]+$ ]] && (( free >= SZ + 3072 )); then disk_ok=1; fi
    echo "$(date -u +%H:%M:%S) review disk: ${free:-unknown} MB free, checkout budget $MAXS" >> "$ROOT/merger_out.txt"
  fi
  echo "budget: core $rem, graphql $grem, queue $(wc -l < "$ROOT/queue.tsv"), busy slots $(cat "$ROOT/busy" 2>/dev/null || echo ?)/$TARGET_SLOTS, verdicts in 10 min $(awk -v t=$(( $(date -u +%s) - 600 )) '$1 >= t' "$ROOT/verdicts.log" 2>/dev/null | wc -l)"
  # the wait never runs past the end of this job, and the queue is saved first (the next merger resumes it)
  if [ "${rem:-999}" -lt 300 ]; then echo "API budget low ($rem left), waiting for the reset"; touch "$ROOT/budget_low"; nap $(( reset - $(date -u +%s) + 5 )); fi
  if [ "${grem:-999}" -lt 60 ]; then echo "GraphQL budget low ($grem left), waiting for the reset"; touch "$ROOT/budget_low"; nap $(( greset - $(date -u +%s) + 5 )); fi
  rm -f "$ROOT/budget_low"
  # Spread the budget over the hour: from the burn since the last look, the slots the dispatcher may use until the
  # reset (all of them while the budget lasts at the current pace; fewer, down to 2, when it would run out first).
  local WINDOW_KEY="" policy="$ROOT/base/.github/merger-budget-windows" mode="" until="" extra="" generation="" idle_graphql=0
  if (( TARGET_SLOTS > SLOTS )) && [[ -r "$policy" ]] &&
      read -r mode until extra < "$policy" && [[ ( $mode == use || $mode == warm || $mode == idle ) && -z $extra && $until =~ ^[1-9][0-9]{9}$ ]] &&
      (( NOWB < until )); then
    # Never use an older credential's readings or keep a grant across an API error.
    if [[ -s "$OMA_TOKEN_FILE" ]]; then generation=$(stat -c %i "$OMA_TOKEN_FILE" 2>/dev/null) || generation=""; fi
    if [[ $mode == idle ]] &&
        { ! [[ $glimit =~ ^[1-9][0-9]*$ && $gused =~ ^(0|[1-9][0-9]*)$ && $grem =~ ^(0|[1-9][0-9]*)$ ]] ||
          (( grem + gused != glimit )); }; then generation=""; fi
    if [[ -n $generation && ${limit:-} =~ ^[1-9][0-9]*$ ]] &&
        (( reset > NOWB && greset > NOWB && rem <= limit )); then
      WINDOW_KEY="$generation.$limit.$reset.$greset"
      # GitHub reports roughly now + 1 hour on each read of an unused
      # GraphQL bucket. The REST reset still identifies the spending window.
      if [[ $mode == idle && $gused == 0 && $glimit == "$grem" && $glimit =~ ^[1-9][0-9]*$ ]] &&
          (( grem >= 60 && greset - NOWB >= 3585 && greset - NOWB <= 3615 )); then
        WINDOW_KEY="$generation.$limit.$reset.idle.$glimit"
        idle_graphql=1
      fi
      restore_budget_window
    else
      WINDOW_TIME=(); WINDOW_REM=(); WINDOW_BURN=(); WINDOW_CAP=()
      PREV_REM=""; unset BURN_AVG
    fi
  elif [[ -n ${LAST_WINDOW_KEY:-} ]]; then
    WINDOW_TIME=(); WINDOW_REM=(); WINDOW_BURN=(); WINDOW_CAP=()
    PREV_REM=""; unset BURN_AVG
  fi
  if [ -n "${PREV_REM:-}" ] && [ "$NOWB" -gt "${PREV_T:-0}" ] && [ "${reset:-0}" = "${PREV_RESET:-}" ] && [ "${rem:-0}" -le "$PREV_REM" ] && [ "${reset:-0}" -gt "$NOWB" ]; then
    local comparable=1 BURN=$(( (PREV_REM - rem) * 60 / (NOWB - PREV_T) )) MINS=$(( (reset - NOWB) / 60 + 1 ))
    local raw_burn=$BURN
    [ "$BURN" -gt 3000 ] && { BURN=0; comparable=0; }   # not one bucket's burn (two buckets answered in turn): ignored
    BURN_AVG=$(( (${BURN_AVG:-$BURN} * 2 + BURN) / 3 )); BURN=$BURN_AVG
    # Scale from observed capacity. On a missing or incomparable budget sample
    # the default cap above applies, even when a larger trial is requested.
    local measured=$SLOTS
    if (( comparable && disk_ok && TARGET_SLOTS > SLOTS && rem > 500 && grem >= 60 && greset > NOWB )); then
      # Pollers spend requests even while checkouts warm. Charging all that
      # traffic to the first few workers can keep the queue at two workers.
      # Use ordinary budget pacing until a sample shows baseline occupancy.
      local occupied="" warm_key="$generation.$TRIAL_END.$until"
      if [[ -s "$ROOT/busy" ]] && read -r occupied < "$ROOT/busy" &&
          [[ "$occupied" =~ ^[1-9][0-9]*$ ]]; then
        if (( occupied >= SLOTS )); then
          measured=$(( occupied < TARGET_SLOTS ? occupied : TARGET_SLOTS ))
          CAP=$TARGET_SLOTS
          if [[ ( $mode == warm || $mode == idle ) && -n $WINDOW_KEY ]]; then
            WARM_POOL=$warm_key; WARM_SEEN=$NOWB
          fi
        elif [[ ( $mode == warm || $mode == idle ) && -n $WINDOW_KEY && ${WARM_POOL:-} == "$warm_key" ]] &&
            (( NOWB - WARM_SEEN <= 120 && 4 * occupied >= 3 * SLOTS && raw_burn > 0 )); then
          # A completed group frees several workers together. Only extend from
          # their lower actual occupancy if both burn rates fund the full target.
          local high_burn=$(( raw_burn > BURN ? raw_burn : BURN ))
          if (( occupied * (rem - 500) >= TARGET_SLOTS * high_burn * MINS )); then
            measured=$occupied; CAP=$TARGET_SLOTS
          fi
        fi
      fi
    fi
    # A nonadjacent pair may authorize more work only on a measured decrement.
    # Use the higher of its immediate and smoothed rates for this grant.
    if [[ -n $WINDOW_KEY && ( $WINDOW_KEY != "${LAST_WINDOW_KEY:-}" || $idle_graphql == 1 ) ]]; then
      (( raw_burn > 0 )) || CAP=$SLOTS
      (( raw_burn <= BURN )) || BURN=$raw_burn
    fi
    local ceiling=$CAP
    [ "$BURN" -gt 0 ] && CAP=$(( measured * (rem - 500) / (BURN * MINS) ))
    [ "$CAP" -gt "$ceiling" ] && CAP=$ceiling; [ "$CAP" -lt 2 ] && CAP=2
    echo "$(date -u +%H:%M:%S) budget pace: $BURN calls/min, $MINS min to reset, slots allowed $CAP" >> "$ROOT/merger_out.txt"
  fi
  if [[ -n "$WINDOW_KEY" ]]; then record_budget_window; fi
  LAST_WINDOW_KEY=$WINDOW_KEY
  if (( CAP > SLOTS )); then
    printf '%s\n' "$(( NOWB + 45 ))" > "$ROOT/extra_slots_until.new" && mv "$ROOT/extra_slots_until.new" "$ROOT/extra_slots_until"
  else
    rm -f "$ROOT/extra_slots_until"
  fi
  printf '%s\n' "$CAP" > "$ROOT/slots_cap.new" && mv "$ROOT/slots_cap.new" "$ROOT/slots_cap"; PREV_REM=$rem; PREV_T=$NOWB; PREV_RESET=$reset
}
refresh() {  # main moved on (merges): pull it; each verdict slot's copy is synced when the slot next starts (sync_slot)
  ( flock -w 300 7 || exit 1
    git -C "$ROOT/base" fetch -q --depth 1 origin main && git -C "$ROOT/base" reset -q --hard FETCH_HEAD; git -C "$ROOT/base" clean -fdq
  ) 7> "$ROOT/base.lock"
  BASE_REV=$(git -C "$ROOT/base" rev-parse HEAD 2>/dev/null || date +%s%N)
  TOOLS_REV=$(git -C "$ROOT/base" rev-parse HEAD:tools 2>/dev/null || echo "$BASE_REV")
}
declare -A SYNCED=() SYNCED_AT=() SYNC_RETRY=() SYNC_PIDS=() SYNC_REVS=()
COLD_SYNC=""
sync_slot() {
  ( flock -s -w 300 7 || exit 1
    copy_review_checkout "$1"
  ) 7> "$ROOT/base.lock" || return 1
}
# GitHub limits a filtered Actions listing to 1,000 runs even when it
# reports a larger total. Read page one once and subdivide a saturated
# interval before requesting the rest. The endpoints include both seconds.
scan_window() {
  local lo=$1 hi=$2 mid url first count rows
  [[ ! -e "$ROOT/budget_low" ]] || return 1
  url="repos/$REPO/actions/workflows/check-proof.yml/runs?status=completed&per_page=100&created=$(iso "$lo")..$(iso "$hi")"
  rows=".workflow_runs[] | select(.conclusion != \"cancelled\") | $JQ_RUN"
  first=$(gh api "$url" --jq ".total_count, ($rows)") || return 1
  count=${first%%$'\n'*}
  [[ "$count" =~ ^[0-9]+$ ]] || return 1
  if (( count >= 1000 && lo < hi )); then
    mid=$(( (lo + hi) / 2 ))
    scan_window "$lo" "$mid" && scan_window "$(( mid + 1 ))" "$hi"
    return
  fi
  if [[ "$first" == *$'\n'* ]]; then printf '%s\n' "${first#*$'\n'}"; fi
  if (( count > 100 )); then
    [[ ! -e "$ROOT/budget_low" ]] || return 1
    gh api --paginate "$url&page=2" --jq "$rows" || return 1
  fi
  if (( count > 1000 )); then
    echo "merger: more than 1,000 completed checks created in second $lo; batch recovery also needed" >&2
  fi
}
scan() {
  local now lo hi floor
  now=$(date -u +%s); floor=$(( START - INITIAL_BACK )); lo=$(( now - $1 ))
  (( lo >= floor )) || lo=$floor
  while (( lo <= now )); do
    hi=$(( lo + 599 )); (( hi <= now )) || hi=$now
    scan_window "$lo" "$hi" || return 1
    lo=$(( hi + 1 ))
  done
}
list_pending_pulls() {
  if [[ -f "$ROOT/base/.github/pending-incremental" ]]; then
    local rc=0
    python3 -I "$ROOT/base/tools/pending_index.py" "$REPO" "$ROOT" open_all.jsonl || rc=$?
    case $rc in
      0) return 0 ;;
      75) return 1 ;; # A budget pause or an unfinished cold census. Keep the last published feed.
      *) echo "pending: index unavailable, using the full GitHub listing" >&2 ;;
    esac
  fi
  local started=$SECONDS cursor="" next query retry
  local -a page_args
  query='query($owner:String!, $repo:String!, $after:String) {
    repository(owner:$owner,name:$repo) {
      pullRequests(first:100,states:OPEN,orderBy:{field:CREATED_AT,direction:DESC},after:$after) {
        nodes {number title headRefOid createdAt author{login __typename} labels(first:100){nodes{name} pageInfo{hasNextPage}}}
        pageInfo {hasNextPage endCursor}
      }
    }
    rateLimit {remaining}
  }'
  : > open_all.jsonl
  while [[ ! -e "$ROOT/budget_low" ]] && (( SECONDS - started < 480 )); do
    # A creation-order cursor keeps its place as PRs open and merge. Ask only
    # for fields used by the feed. One page costs one GraphQL point.
    page_args=(-f "query=$query" -f "owner=${REPO%/*}" -f "repo=${REPO#*/}")
    [[ -z $cursor ]] || page_args+=(-f "after=$cursor")
    for retry in 0 1; do
      if gh api graphql "${page_args[@]}" > open_page.json 2> page_error; then break; fi
      [[ $retry == 0 && ! -e "$ROOT/budget_low" ]] && grep -Eiq 'HTTP 5[0-9]{2}|server error|timed out' page_error || return 1
      sleep 5
    done
    jq -e '(.errors | length) == 0 and (.data.rateLimit.remaining >= 120) and
      (.data.repository.pullRequests | (.nodes | type) == "array" and
       (.pageInfo.hasNextPage | type) == "boolean")' open_page.json >/dev/null || return 1
    jq -c '.data.repository.pullRequests.nodes[] |
      {number, title, head: .headRefOid, created_at: .createdAt, by: (if .author.__typename == "Bot" and
       (.author.login | endswith("[bot]") | not) then (.author.login + "[bot]") else .author.login end),
       review: any(.labels.nodes[]; .name == "needs-human-review"),
       moreLabels: .labels.pageInfo.hasNextPage}' open_page.json > open_page.jsonl || return 1
    # A heavily labelled PR is rare. Resolve its complete label list via REST.
    local n review
    while read -r n; do
      [[ ! -e "$ROOT/budget_low" && $n =~ ^[0-9]+$ ]] || return 1
      review=$(gh api "repos/$REPO/pulls/$n" --jq 'any(.labels[]; .name == "needs-human-review")') || return 1
      [[ $review == true || $review == false ]] || return 1
      jq -c --argjson n "$n" --argjson review "$review" 'if .number == $n then .review=$review else . end' \
        open_page.jsonl > resolved.jsonl && mv resolved.jsonl open_page.jsonl || return 1
    done < <(jq -r 'select(.moreLabels and (.review|not)) | .number' open_page.jsonl)
    cat open_page.jsonl >> open_all.jsonl || return 1
    jq -e '.data.repository.pullRequests.pageInfo.hasNextPage' open_page.json >/dev/null || return 0
    next=$(jq -er '.data.repository.pullRequests.pageInfo.endCursor | select(type == "string" and length > 0)' open_page.json) || return 1
    [[ $next != "$cursor" ]] || return 1
    cursor=$next
  done
  return 1
}
publish_pending() {  # the open pull requests, by problem id (their title), to the site: the desk stops handing them out
  # only those opened in the last 12 hours and not rejected by this merger: an abandoned or rejected pull request must
  # not keep a problem away from everyone
  # Also (prs, queue) every open pull request with its author and what this merger knows of it (check running, checked
  # and waiting for its verdict, rejected with the reason, labelled needs-human-review) and the size of GitHub's queue:
  # the site shows each contributor where their submissions stand (/a/<handle>, /api/pending?handle=). Same single
  # listing of the open pull requests as before, plus one call for the number of queued checks.
  local CUT PID reply; CUT=$(iso $(( $(date -u +%s) - 43200 )))
  PID='def pid: .title | sub("^(proof|disproof|statement|reduction|reduce|step|formalize|Proof)\\s*:\\s*"; "") | gsub("^\\s+|\\s+$"; "");'
  list_pending_pulls || { echo "$(date -u +%H:%M:%S) pending: incomplete GitHub listing, retaining published snapshot" >> "$ROOT/merger_out.txt"; return 1; }
  python3 -I "$ROOT/base/tools/pending_states.py" "$ROOT" open_all.jsonl || return 1
  jq -c --arg cut "$CUT" --slurpfile rej st_rejected.json "$PID"' select(.created_at > $cut and ($rej[0][.number|tostring] | not)) | {id: pid, pr: .number, since: .created_at}' \
    open_all.jsonl | jq -s '.' > open_prs.json || return 1
  local QUEUED RUNNING PERHOUR
  jq -cs 'map({key: (.pr | tostring), value: .reason}) | from_entries' "$ROOT/reasons.jsonl" > st_reasons.json 2>/dev/null || echo '{}' > st_reasons.json
  jq -c --slurpfile rej st_rejected.json --slurpfile chk st_checking.json --slurpfile ver st_verdict.json --slurpfile why st_reasons.json "$PID"'
    (.number|tostring) as $key | {pr: .number, id: pid, by: .by, since: .created_at} +
    (if $chk[0][$key] then {st: "checking"} elif $ver[0][$key] then {st: "verdict"}
     elif $rej[0][$key] then {st: "rejected"} + (if $why[0][$key] then {reason: $why[0][$key]} else {} end)
     elif .review then {st: "review"} else {} end)' open_all.jsonl | jq -s '.' > open_states.json || return 1
  QUEUED=$(gh api "repos/$REPO/actions/workflows/check-proof.yml/runs?status=queued&per_page=1" --jq '.total_count' 2>/dev/null)
  [[ "$QUEUED" =~ ^[0-9]+$ ]] || QUEUED=null
  RUNNING=$(awk 'END { print NR }' "$ROOT/prev_inprog.tsv" 2>/dev/null); [[ "$RUNNING" =~ ^[0-9]+$ ]] || RUNNING=0
  # verdicts given in the last hour (one done/pr.<n>.<head> per verdict): the pace that the site's wait estimates use
  PERHOUR=$(awk -v t=$(( $(date -u +%s) - 3600 )) '$1 >= t' "$ROOT/verdicts.log" 2>/dev/null | wc -l); [[ "$PERHOUR" =~ ^[0-9]+$ ]] || PERHOUR=0
  local OIDC=""
  if [ -n "${ACTIONS_ID_TOKEN_REQUEST_URL:-}" ]; then
    OIDC=$(curl -sS -m 30 -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=lefttosolve.com" | jq -r '.value // ""')
  fi
  jq -n --slurpfile items open_prs.json --slurpfile prs open_states.json --arg oidc "$OIDC" --argjson running "$RUNNING" --argjson queued "$QUEUED" --argjson perhour "$PERHOUR" \
    '{oidc: $oidc, items: $items[0], prs: ($prs[0] // []), queue: {running: $running, queued: $queued, perHour: $perhour}}' > pending_post.json || return 1
  reply=$(curl -fsS -m 60 -X POST "${OMA_SITE:-https://lefttosolve.com}/api/pending" \
    -H 'Content-Type: application/json' --data-binary @pending_post.json) || return 1
  jq -e '.ok == true' <<< "$reply" >/dev/null || return 1
  echo "$(date -u +%H:%M:%S) pending: published $(jq -c '{items,prs}' <<< "$reply")" >> "$ROOT/merger_out.txt"
}
verdict() {  # $1 run id, $2 head sha, $3 attempt, $4 url, $5 old (1/0), $6 slot, $7 conclusion, $8 title, $9 mode
  local ID="$1" SHA="$2" ATT="$3" URL="$4" OLD="$5" B="$ROOT/base_$6" W="$ROOT/work_$6" CONC="$7" TITLE="$8" MODE="${9:-}" PR
  rm -rf "$W"; mkdir -p "$W"; ln -s "$B" "$W/base"
  # green = accepted, but only for a run of the current check-proof (it ends with the step "Fail unless accepted"):
  # an old copy of the workflow on another branch is green whatever the verdict and is titled with the PR title, so
  # its title must never be trusted; those runs (and anything unusual) go through the artifact, whose pr.txt is the
  # run's own pull request number. Kind and polarity come from the trusted re-lint either way.
  local GREEN_PR=""
  if [ "$CONC" = success ] && [[ "$TITLE" =~ ^check-proof\ \#([0-9]+)$ ]]; then
    GREEN_PR="${BASH_REMATCH[1]}"
    [ "$(gh api "repos/$REPO/actions/runs/$ID/jobs" --jq '[.jobs[].steps[]? | select(.name == "Fail unless accepted" and .conclusion == "success")] | length' 2>/dev/null)" -ge 1 ] 2>/dev/null || GREEN_PR=""
  fi
  if [ -n "$GREEN_PR" ]; then
    mkdir -p "$W/artifact"; echo "$GREEN_PR" > "$W/artifact/pr.txt"; echo '{"verdict":"accepted","reason":""}' > "$W/artifact/verdict.json"
  elif [ "$MODE" = batch ]; then
    # a batch checker verdict, read from a trusted batch-check run by tools/batch_verdicts.sh (attempt 3: never re-run)
    if [ ! -s "$ROOT/batch/$ID/verdict.json" ]; then
      # On a fresh runner the saved row can arrive before its trusted artifact.
      # Let the ordinary batch poll hydrate the artifact and submit the row again.
      rm -f "$ROOT/done/$ID.$ATT"
      if [[ -n ${ORDER_ROW:-} ]]; then ORDER_RETRY=1; fi
      return 0
    fi
    cp -r "$ROOT/batch/$ID" "$W/artifact"
  elif ! gh run download "$ID" --repo "$REPO" -n verdict -D "$W/artifact" >/dev/null 2>&1; then
    # not finished yet (left the in-progress list for a re-run or a queue) or no artifact: look again later, twice at
    # most (an artifact that is gone stays gone; the batch checker answers that head instead)
    local NA; NA=$(( $(cat "$ROOT/noart/$ID.$ATT" 2>/dev/null || echo 0) + 1 )); [ -e "$ROOT/budget_low" ] && NA=$(( NA - 1 )); mkdir -p "$ROOT/noart"; echo "$NA" > "$ROOT/noart/$ID.$ATT"
    if [ "$NA" -ge 3 ]; then
      echo "$(date -u +%H:%M:%S) run $ID.$ATT ($TITLE): no artifact after $NA tries, left to the batch checker" >> "$ROOT/vlog.txt"; return 0
    fi
    echo "$(date -u +%H:%M:%S) run $ID.$ATT ($TITLE): no artifact yet (try $NA)" >> "$ROOT/vlog.txt"
    echo "$ID" >> "$ROOT/watch.txt"; rm -f "$ROOT/done/$ID.$ATT"; return 0
  fi
  PR=$(head -c 12 "$W/artifact/pr.txt" 2>/dev/null | tr -cd '0-9'); [ -n "$PR" ] || return 0
  [ -e "$ROOT/done/pr.$PR.$SHA" ] && return 0   # this head already has its verdict (from check-proof or the batch checker)
  # On hold (tools/merger_hold.txt on main, one pull request number per line, # comments): no verdict and no merge yet,
  # nothing posted. The run is not marked done, so the scans find it again and it gets its verdict, in its place in the
  # filing order, once its number leaves the file. For a person's review of an unexpected claim (28 Nov: three PRs that
  # together would close an open variant of Erdős #142).
  if [ -s "$B/tools/merger_hold.txt" ] && grep -qx "$PR" <(sed 's/#.*//; s/[^0-9]//g' "$B/tools/merger_hold.txt"); then
    echo "$(date -u +%H:%M:%S) #$PR run $ID.$ATT: held (tools/merger_hold.txt), no verdict yet" >> "$ROOT/vlog.txt"
    rm -f "$ROOT/done/$ID.$ATT"; return 0
  fi
  local RM; RM=$(cat "$ROOT/remerge/$PR" 2>/dev/null || echo 0)
  [ "$MODE" = remerge ] && [ "$RM" = 0 ] && RM=1               # requeued: accepted and reported before, merge again
  if [ "$OLD" = 1 ] && [ "$CONC" != success ] && gh api "repos/$REPO/issues/$PR/comments?per_page=100" --jq '.[].body' 2>/dev/null | grep -qF "$URL"; then
    # already reported (by an earlier merger): a rejection stays reported; an accepted proof still open was not merged
    # (a refused merge whose retries were lost in a restart): merge it now without repeating the verdict
    [ "$CONC" = success ] || return 0
    [ "$RM" = 0 ] && RM=1
  fi
  local VT0; VT0=$(date +%s)
  ( cd "$W" && VERDICT_MODE="$MODE" RELINT="$W/relint.json" RUN_ID="$ID" RUN_ATTEMPT="$ATT" HEAD_SHA="$SHA" RUN_URL="$URL" REMERGE="$RM" \
      timeout 900 bash "$B/tools/verdict_one.sh" ) > "$W/log.txt" 2>&1
  local RC=$? SUM VT; VT=$(( $(date +%s) - VT0 ))
  SUM="#$PR run $ID.$ATT: ${VT}s $(grep -m1 'group commit:' "$W/git_merge.log" 2>/dev/null | sed -E 's/ in one push \([0-9a-f]+\)//') $(grep -m1 -oE '^T[a-z_]+=[0-9 a-z_=]+' "$W/log.txt" 2>/dev/null)exit $RC $(grep -m1 -oiE 'merged by git|comment deferred|without a comment|skip: stale|rate limit|ACCEPTED|REJECTED|FAULT|already on main|not into main|secondary' "$W/log.txt" || true)"
  # a rejection whose comment GitHub refused (secondary rate limit on comments): the verdict is not given yet, retry
  # it later (three times at most), instead of marking it given with nobody told
  if [ "$RC" != 0 ] && [ -s "$W/reason.txt" ] && [ ! -e "$W/remerge.flag" ]; then
    local NC; NC=$(( $(cat "$ROOT/noart/c.$ID.$ATT" 2>/dev/null || echo 0) + 1 )); mkdir -p "$ROOT/noart"; echo "$NC" > "$ROOT/noart/c.$ID.$ATT"
    if [ "$NC" -lt 3 ]; then rm -f "$ROOT/done/$ID.$ATT"; echo "$ID" >> "$ROOT/watch.txt"; touch "$W/rerun.flag"; SUM="$SUM (comment refused, retried later)"; fi
  fi
  echo "$SUM"
  # readable while the job runs (the job log is not): the last lines of each verdict go to the saved state (state_save)
  { echo "$(date -u +%H:%M:%S) $SUM"; [ "$RC" = 0 ] || tail -n 4 "$W/log.txt" | cut -c1-300 | sed 's/^/    /'; } >> "$ROOT/vlog.txt"
  grep -qE 'REJECTED|already on main' "$W/log.txt" && echo "$PR" >> "$ROOT/rejected.txt"
  # A rejection: verdict_one.sh writes its reason to reason.txt (the grep above only sees what it prints; the verdict
  # itself goes to a comment). The pull request leaves the pending list and its reason is published (publish_pending).
  if [ -e "$W/order_hold.flag" ]; then rm -f "$ROOT/done/$ID.$ATT"; return 0; fi
  if [ -s "$W/reason.txt" ]; then
    echo "$PR" >> "$ROOT/rejected.txt"
    jq -nc --argjson pr "$PR" --arg r "$(head -c 300 "$W/reason.txt")" '{pr: $pr, reason: $r}' >> "$ROOT/reasons.jsonl" 2>/dev/null || true
  fi
  # a batch rejection whose comment waits for the gate: not given yet, it comes back with the next batch pass
  [ -e "$W/defer.flag" ] && { rm -f "$ROOT/done/$ID.$ATT"; git -C "$B" clean -fdq -- proofs reductions statements 2>/dev/null; return 0; }
  [ -e "$W/rerun.flag" ] && echo "$ID" >> "$ROOT/watch.txt"   # a fault re-runs the check: same run id, next attempt
  if [ -e "$W/remerge.flag" ]; then                               # merge refused: try the same verdict again later
    echo $((RM + 1)) > "$ROOT/remerge/$PR"; rm -f "$ROOT/done/$ID.$ATT"
    [ "$MODE" = batch ] || echo "$ID" >> "$ROOT/watch.txt"        # a batch verdict comes back with the next pass
  fi
  # An unexpected worker failure has no terminal decision. Keep its other green
  # check eligible instead of silently retiring that backup when it gets a slot.
  if [[ -n ${ORDER_ROW:-} && $RC != 0 && ! -s "$W/reason.txt" && ! -e "$W/remerge.flag" && ! -e "$W/rerun.flag" ]]; then
    ORDER_RETRY=1
    echo "$(date -u +%H:%M:%S) #$PR run $ID.$ATT: worker failed before a decision, retained for retry" >> "$ROOT/vlog.txt"
  else
    [ -e "$W/remerge.flag" ] || [ -e "$W/rerun.flag" ] || touch "$ROOT/done/pr.$PR.$SHA"
  fi
  echo "$(date -u +%s) $PR" >> "$ROOT/verdicts.log"
  git -C "$B" clean -fdq -- proofs reductions statements 2>/dev/null || true
}
refresh
[ -n "${MERGER_RESUME:-}" ] || state_load || { echo "merger: checkpoint restore failed, leaving saved state intact" >&2; exit 1; }
# As many slots as the disk holds (each has a full copy of main), keeping 3 GB free.
SZ=$(du -sm "$ROOT/base" 2>/dev/null | cut -f1); SZ=$(( ${SZ:-500} + 20 ))
HAVE=$(ls -d "$ROOT"/base_* 2>/dev/null | wc -l); FREE=$(df -Pm "$ROOT" | awk 'NR == 2 {print $4}')
MAXS=$(( (${FREE:-0} + HAVE * SZ - 3072) / SZ )); [ "$MAXS" -lt 1 ] && MAXS=1
[ "$SLOTS" -gt "$MAXS" ] && { echo "merger: disk for $MAXS slots only (copy of main ${SZ} MB, ${FREE} MB free)"; SLOTS=$MAXS; }
echo "merger: $SLOTS slots"
LLID="$$-$(date +%s%N)"; echo "$LLID" > "$ROOT/ledger_loop.id"; bash "$ROOT/base/tools/ledger_post.sh" loop "$LLID" & LLOOP=$!
SPOOL="$ROOT/spool"; mkdir -p "$SPOOL"; touch watch.txt pending.txt
spool() { local F="$SPOOL/.c.$BASHPID.$(date +%s%N)"; cat > "$F"; [ -s "$F" ] && mv "$F" "${F/\/.c./\/c.}" || rm -f "$F"; }
# The work is split in three processes, so that polling never leaves a slot idle:
# - fast_poll: the check-proof runs that left the in-progress list, and the watched ones (every ~15 s);
# - slow_poll: the 10-minute scan, the batch checker's verdicts, old verdict jobs, requeued runs, credits to resend,
#   the pending list for the site, the backlog pass and the saved state;
# - the dispatcher (this shell): merges what the pollers found into the queue (oldest pull request first) and keeps
#   every slot busy; it also refreshes main and restarts in place on a new version of this script.
poll_finished_runs() {
  local id row sha attempt rest page
  local -a departed=()
  mapfile -t departed < <(comm -23 prev_ids now_ids)
  local -A listed=() expected=()
  # Most departures are successful proof checks. A single page can serve many
  # of these reads. Match the run, head and attempt observed in progress;
  # slow checks, retries and failed reads use the usual individual lookup.
  if (( ${#departed[@]} >= 4 )) && page=$(gh api \
      "repos/$REPO/actions/workflows/check-proof.yml/runs?status=success&per_page=100" \
      --jq ".workflow_runs[] | select(.status == \"completed\" and .conclusion == \"success\") | $JQ_RUN" 2>/dev/null); then
    while IFS=$'\t' read -r id sha attempt rest; do
      [[ -n "$id" ]] && expected[$id]="$sha.$attempt"
    done < prev_inprog.tsv
    while IFS= read -r row; do
      IFS=$'\t' read -r id sha attempt rest <<< "$row"
      if [[ "$id" =~ ^[0-9]+$ && ${expected[$id]:-} == "$sha.$attempt" ]]; then
        listed[$id]=$row
      fi
    done <<< "$page"
  fi
  for id in "${departed[@]}"; do
    if [[ -n ${listed[$id]:-} ]]; then
      printf '%s\n' "${listed[$id]}"
    else
      gh api "repos/$REPO/actions/runs/$id" --jq "select(.status == \"completed\" and .conclusion != \"cancelled\") | $JQ_RUN" 2>/dev/null \
        || echo "$id" >> watch.txt
    fi
  done
}
fast_poll() {
  while [ "$(date -u +%s)" -lt "$END" ]; do
    local T=$(date -u +%s); app_token; budget
    { gh api --paginate "repos/$REPO/actions/workflows/check-proof.yml/runs?status=in_progress&per_page=100" --jq ".workflow_runs[] | $JQ_RUN" > inprog.tsv 2>/dev/null || cp prev_inprog.tsv inprog.tsv
      # A changing Actions listing can repeat a run across its page boundary.
      cut -f1 inprog.tsv | sort -u > now_ids; cut -f1 prev_inprog.tsv | sort -u > prev_ids
      poll_finished_runs
      mv inprog.tsv prev_inprog.tsv
      mv watch.txt watch.cur 2>/dev/null || : > watch.cur; touch watch.txt
      for WID in $(sort -u watch.cur); do
        gh api "repos/$REPO/actions/runs/$WID" --jq "select(.status == \"completed\" and .conclusion != \"cancelled\") | $JQ_RUN" 2>/dev/null || true
      done
    } | spool
    local L=$(( 15 - $(date -u +%s) + T )); [ "$L" -gt 0 ] && sleep "$L"
  done
}
slow_poll() {
  local LAST_SCAN=0 LAST_BATCH=0 LAST_OLD=0 OLDJOBS=1 LAST_CREDIT=0 LAST_SUCC=0 SUCC_N="" LAST_LAT=0 LAT="" LATS="" LATC="" REQ_SHA="" CPID="" NOW REM B LAST_PROP=0
  while [ "$(date -u +%s)" -lt "$END" ]; do
    NOW=$(date -u +%s)
    if [ $(( NOW - LAST_SCAN )) -ge 600 ]; then LAST_SCAN=$NOW; scan 10800 | spool; fi
    # Latency watch (28 Nov: /solved was slow again): every 30 minutes one cold render of /solved (a random _lat
    # parameter bypasses the page cache). Over 3 s: a line in the vlog and one GitHub issue "Slow page: /solved" (a new
    # one only when none is open). No paging, no retry storm: one GET per half hour.
    if [ -n "${GITHUB_RUN_ID:-}" ] && [ $(( NOW - LAST_LAT )) -ge 1800 ]; then
      LAST_LAT=$NOW
      LAT=$(curl -s -o /dev/null -m 30 -w '%{http_code} %{time_total}' "${OMA_SITE:-https://lefttosolve.com}/solved?_lat=$RANDOM$RANDOM" 2>/dev/null || echo "000 30")
      LATS=${LAT#* }; LATC=${LAT%% *}
      if [ "$LATC" != 200 ] || awk -v t="$LATS" 'BEGIN { exit !(t > 3) }'; then
        echo "$(date -u +%H:%M:%S) latency watch: /solved cold render $LATS s (HTTP $LATC)" >> "$ROOT/vlog.txt"
        SUCC_N=$(GH_TOKEN="$GH_TOKEN_BASE" timeout 60 "$GH_BIN" api "repos/$REPO/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100" \
          --jq '[.[] | select(.pull_request == null and .title == "Slow page: /solved")] | length' 2>/dev/null)
        [ "$SUCC_N" = 0 ] && GH_TOKEN="$GH_TOKEN_BASE" timeout 60 "$GH_BIN" api -X POST "repos/$REPO/issues" -f title="Slow page: /solved" \
          -f body="The merger's latency watch measured a cold render of https://lefttosolve.com/solved (page cache bypassed) at ${LATS} s, HTTP ${LATC}, at $(date -u +%FT%TZ) (threshold 3 s). It checks every 30 minutes and opens no new issue while this one is open." >/dev/null 2>&1 || true
      fi
    fi
    # The successor: GitHub's schedule (*/20) can stay silent for hours under load (none from 10:35 to 15:20 on
    # 28 November, so the merger that ended at 15:08 had no successor and nothing merged until one was started by hand).
    # In its last 65 minutes this merger asks for one itself (workflow_dispatch, with the workflow's own token), every 15
    # minutes while no other merger job is queued or running; the new job waits on standby as usual.
    if [ -n "${GITHUB_RUN_ID:-}" ] && [ $(( END - NOW )) -lt 3900 ] && [ $(( NOW - LAST_SUCC )) -ge 900 ]; then
      LAST_SUCC=$NOW
      SUCC_N=$(GH_TOKEN="$GH_TOKEN_BASE" timeout 60 "$GH_BIN" api "repos/$REPO/actions/workflows/backlog.yml/runs?per_page=30" \
        --jq "[.workflow_runs[] | select(.id != $GITHUB_RUN_ID and .status != \"completed\")] | length" 2>/dev/null)
      if [ "$SUCC_N" = 0 ]; then
        GH_TOKEN="$GH_TOKEN_BASE" timeout 60 "$GH_BIN" api -X POST "repos/$REPO/actions/workflows/backlog.yml/dispatches" -f ref=main >/dev/null 2>&1 \
          && echo "merger: successor requested ($(( (END - NOW) / 60 )) min left)" || echo "merger: successor request refused"
      fi
    fi
    if [ -f base/tools/batch_verdicts.sh ] && [ $(( NOW - LAST_BATCH )) -ge 90 ]; then
      # three hours back even after a hand-over: a queue lost with the previous merger is found again (cheaply: verdicts
      # of pull requests merged or closed since are dropped without an API call)
      LAST_BATCH=$NOW; ROOT="$ROOT" START="$START" FLOOR=$(( START - 10800 )) timeout 240 bash base/tools/batch_verdicts.sh 2>> batchv.log | spool || true
    fi
    # verdict jobs queued by the old per-proof trigger still run: leave their commits to them (no double report)
    if [ "$OLDJOBS" = 1 ] && [ $(( NOW - LAST_OLD )) -ge 300 ]; then
      LAST_OLD=$NOW
      gh api --paginate "repos/$REPO/actions/workflows/verdict.yml/runs?status=queued&per_page=100" \
        --jq '.workflow_runs[] | select(.event == "workflow_run") | .head_sha' > pending.new 2>/dev/null || echo x >> pending.new
      mv pending.new pending.txt; [ -s pending.txt ] || OLDJOBS=0
    fi
    # runs that earlier versions lost (base/tools/requeue.tsv, same columns plus a mode): queued once per version of it
    if [ -s base/tools/requeue.tsv ] && [ "$(sha1sum base/tools/requeue.tsv | cut -d' ' -f1)" != "$REQ_SHA" ]; then
      REQ_SHA=$(sha1sum base/tools/requeue.tsv | cut -d' ' -f1); grep -v '^#' base/tools/requeue.tsv | spool
      echo "merger: requeued $(grep -vc '^#' base/tools/requeue.tsv) runs"
    fi
    # credits the site did not record (it answered an error): retry every 10 minutes, at most 5 minutes per pass
    if { [ -s "$CREDIT_RETRY_FILE" ] || [ -s "$ROOT/credit_todo.txt" ]; } &&
       [ $(( NOW - LAST_CREDIT )) -ge 600 ] && { [ -z "$CPID" ] || ! kill -0 "$CPID" 2>/dev/null; }; then
      LAST_CREDIT=$NOW
      timeout 300 flock -n "$ROOT/credit-retry.lock" python3 -I "$ROOT/base/tools/credit_retries.py" retry &
      CPID=$!
    fi
    # community problem proposals (tools/proposal_vote.py): the tally runs here every 30 minutes, because the separate
    # proposals.yml schedule waits behind the proof checks in the runner queue and its scheduled runs were never started
    # (29 Nov). Same trusted rules: it reads the proposed file through the API and never runs pull request code.
    if [ -n "${GITHUB_RUN_ID:-}" ] && [ -f "$ROOT/base/tools/proposal_vote.py" ] && [ $(( NOW - LAST_PROP )) -ge 1800 ]; then
      LAST_PROP=$NOW
      ( GH_TOKEN="$GH_TOKEN_BASE" REPO="$REPO" timeout 600 flock -n "$ROOT/proposals.lock" python3 -I "$ROOT/base/tools/proposal_vote.py" 2>&1 | sed 's/^/proposals: /' ) &
    fi
    # backlog: only when no pass is running, at most every 15 minutes, and with budget to spare for the verdicts
    read -r REM _ < <(remaining)
    if { [ -z "$BPID" ] || ! kill -0 "$BPID" 2>/dev/null; } && [ $(( NOW - LAST_BACKLOG )) -ge 900 ] && [ "${REM:-0}" -gt 1500 ] && [ ! -s queue.tsv ]; then
      LAST_BACKLOG=$NOW; B="$ROOT/backlog"; rm -rf "$B"; mkdir -p "$B"
      ( flock -w 300 7; cp -a "$ROOT/base" "$B/base" ) 7> "$ROOT/base.lock"
      ( cd "$B" && LANES=1 BACKLOG_MIN_BUDGET=800 timeout 3000 bash "$B/base/tools/backlog_pass.sh" 2>&1 | grep -E "merged|batch|done:|budget" | sed 's/^/backlog: /' ) &
      BPID=$!
    fi
    [ $(( NOW - LAST_STATE )) -ge 120 ] && state_save
    sleep 10
  done
}
pending_poll() {
  # Keep slow listings off the checkpoint and artifact poller. On restart the
  # poller is stopped with its peers. Its temporary files belong to this run.
  umask 077
  PENDING_WORK=$(mktemp -d "$ROOT/pending-publish.XXXXXXXX") || return
  trap 'rm -rf -- "$PENDING_WORK"' EXIT
  cd "$PENDING_WORK" || return
  while (( $(date -u +%s) < END )); do
    if publish_pending; then sleep 900; else sleep 180; fi
  done
}
pending_poll & PNPID=$!
fast_poll & FPID=$!
slow_poll & SPPID=$!
stop_pollers() { kill "$FPID" "$SPPID" "$PNPID" 2>/dev/null; wait "$FPID" "$SPPID" "$PNPID" 2>/dev/null; }
mapfile -t QL < <(awk 'NF' queue.tsv); QI=0; LAST_MERGE=0; LAST_QSAVE=0
while [ "$(date -u +%s)" -lt "$END" ]; do
  NOW=$(date -u +%s)
  if [ $(( NOW - LAST_REFRESH )) -ge 120 ]; then
    LAST_REFRESH=$NOW; refresh
    TKO=$(cat base/tools/merger_takeover 2>/dev/null | tr -cd '0-9')
    if [ -n "$TKO" ] && [ "$START" -lt "$TKO" ] && [ -n "${GITHUB_RUN_ID:-}" ]; then
      echo "merger: takeover asked on main: handing over to the newer job"; break
    fi
    if [ "$(sha1sum "$SELF" | cut -d' ' -f1)" != "$SELF_SHA" ]; then
      echo "merger: new version on main, restarting in place"; stop_pollers; wait_slots
      printf '%s\n' "${QL[@]:$QI}" | awk 'NF' > queue.tsv
      export MERGER_RESUME=1 MERGER_START=$START MERGER_END=$END MERGER_BPID="" MERGER_LAST_BACKLOG=$NOW MERGER_INITIAL_BACK=$INITIAL_BACK
      exec bash "$SELF"
    fi
  fi
  # what the pollers found joins the queue, oldest pull request first (every 5 s at most: the sort reads the whole queue)
  if [ $(( NOW - LAST_MERGE )) -ge 5 ] && ls "$SPOOL"/c.* >/dev/null 2>&1; then
    LAST_MERGE=$NOW; ls "$SPOOL"/c.* > spool.list
    { printf '%s\n' "${QL[@]:$QI}"; xargs -r cat < spool.list; } | awk -F'\t' 'NF >= 6 && !seen[$1]++' > all.tsv
    xargs -r rm -f < spool.list
    # A paginated list of open PRs can omit an open head while other PRs
    # merge between pages. The verdict worker reads its PR directly.
    DROPPED=0
    : > next.tsv
    while IFS=$'\t' read -r ID SHA ATT URL UPD CONC TITLE MODE; do
      [ -n "$ID" ] || continue
      [ -n "$CONC" ] || { echo "$ID" >> watch.txt; continue; }   # not finished yet
      [ "$CONC" = skipped ] && continue   # check-proof switched off (vars.OMA_CHECK_PROOF): the batch checker answers
      # a fork's first run waiting for approval never runs (no artifact, no verdict): the batch checker answers it
      [ "$CONC" = action_required ] && { touch "done/$ID.$ATT"; continue; }
      [ -e "done/$ID.$ATT" ] && continue
      [ -s pending.txt ] && grep -qx "$SHA" pending.txt 2>/dev/null && { touch "done/$ID.$ATT"; continue; }   # an old verdict job reports it
      N=999999; [[ "$TITLE" =~ ([0-9]+)$ ]] && N=${BASH_REMATCH[1]}
      # rejections and faults first: they merge nothing, so the filing order does not apply to them, and their authors
      # should hear at once; accepted runs stay oldest pull request first
      P=1; [ "$CONC" = success ] || [ -n "${MODE:-}" ] || P=0
      printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$P" "$N" "$ID" "$SHA" "$ATT" "$URL" "$UPD" "$CONC" "$TITLE" "${MODE:-}" >> next.tsv
    done < all.tsv
    # one check-proof run per pull request: the newest (an older run is of an older head, which verdict_one.sh would
    # only find stale after an API call); runs of the batch checker and requeued runs are kept
    sort -t$'\t' -k2,2n -k3,3nr next.tsv | awk -F'\t' -v D="$ROOT/done" '$10 != "" || $2 == 999999 || !seen[$2]++ {print; next} {print D "/" $3 "." $5 > "dupes.txt"}' > next_u.tsv
    [ -s dupes.txt ] && { xargs -r touch < dupes.txt; DROPPED=$((DROPPED + $(wc -l < dupes.txt))); rm -f dupes.txt; }
    mapfile -t QL < <(sort -t$'\t' -k1,1n -k2,2n -k3,3n next_u.tsv | cut -f3-); QI=0
    [ "$DROPPED" -gt 0 ] && echo "$(date -u +%H:%M:%S) queue: dropped $DROPPED superseded check runs, ${#QL[@]} left" >> "$ROOT/merger_out.txt"
  fi
  # every free slot takes the next item at once
  review_order_mode; finish_trial_mode
  if (( NOW - LAST_ORDER_RETRY >= 60 )) && [[ "$ORDER_BROKEN" = 0 && ! -e "$ROOT/budget_low" ]]; then
    LAST_ORDER_RETRY=$NOW
    if compgen -G "$ORDER_ROWS/[!.]*" >/dev/null; then
      python3 -I "$ROOT/base/tools/merger_turn.py" recover "$ROOT" "$NOW" "${SLOT_ROW[@]}"
    fi
  fi
  review_worker_target "$NOW"
  HIGH_SLOT=$(( ${HIGH_SLOT:-0} > TARGET_SLOTS ? HIGH_SLOT : TARGET_SLOTS ))
  finish_slot_sync
  running_reviews
  BUSY=0; NEW_CHECKOUT=0
  for (( i=1; i<=HIGH_SLOT; i++ )); do
    if [ -n "${SPID[$i]:-}" ] && kill -0 "${SPID[$i]}" 2>/dev/null; then BUSY=$((BUSY + 1)); continue; fi
    [ -n "${SPID[$i]:-}" ] && wait "${SPID[$i]}" 2>/dev/null; SPID[$i]=""
    if [[ -n ${SLOT_TICKET[$i]:-} ]]; then
      rm -f -- "${SLOT_TICKET[$i]}" "${SLOT_TICKET[$i]}.path" "${SLOT_TICKET[$i]}.path.tmp"
    fi
    unset "SLOT_HEADS[$i]" "SLOT_TICKET[$i]" "SLOT_ROW[$i]" "SLOT_FAST[$i]"
    (( QI < ${#QL[@]} )) && can_admit_review_slot "$i" || continue
    ready_review_slot "$i" || continue
    PICKED_HEAD=""
    if [[ "$OMA_ORDER_MODE" = use ]]; then pick_merger_row || continue; fi
    ROW=${QL[$QI]}
    IFS=$'\t' read -r ID SHA ATT URL UPD CONC TITLE MODE <<< "$ROW"; QI=$((QI + 1))
    [ -e "done/$ID.$ATT" ] && continue
    if ! can_admit_review_slot "$i"; then QI=$(( QI - 1 )); break; fi
    TRACK=0
    if [[ "$OMA_ORDER_MODE" != off || ( "$ORDER_BROKEN" = 0 && -f "$ORDER_ROWS/$ID.$ATT" ) ]]; then TRACK=1; fi
    if [[ "$TRACK" = 1 ]] && ! reserve_merger_turn "$ROW" "$ID.$ATT"; then
      # Return the row to the cursor. Finish prior admissions before resuming
      # classic dispatch. Queue and checkpoints keep all deferred row metadata.
      QI=$((QI - 1)); wait_slots; ORDER_BROKEN=1; OMA_ORDER_MODE=off
      echo "$(date -u +%H:%M:%S) review-order disabled: unable to reserve a worker" >> "$ROOT/merger_out.txt"
      break
    fi
    touch "done/$ID.$ATT"
    OLD=0; [ "$(date -u -d "$UPD" +%s 2>/dev/null || echo 0)" -lt "$START" ] && OLD=1
    [ -n "${MODE:-}" ] && OLD=0   # requeued runs: checked by hand to have no verdict (or a refused merge)
    SLOT_ROW[$i]="$ID.$ATT"
    if [[ "$TRACK" = 1 ]]; then
      SLOT_TICKET[$i]=$OMA_ORDER_TICKET
      if [[ "$OMA_ORDER_MODE" = use ]]; then SLOT_FAST[$i]=1; fi
      if [[ -n "$PICKED_HEAD" ]]; then SLOT_HEADS[$i]=$PICKED_HEAD; fi
      ordered_verdict "$ID" "$SHA" "$ATT" "$URL" "$OLD" "$i" "$CONC" "$TITLE" "${MODE:-}" & SPID[$i]=$!
      exec {ORDER_FD}>&-
    else
      verdict "$ID" "$SHA" "$ATT" "$URL" "$OLD" "$i" "$CONC" "$TITLE" "${MODE:-}" & SPID[$i]=$!
    fi
    BUSY=$((BUSY + 1)); RUNNING_REVIEWS=$(( RUNNING_REVIEWS + 1 ))
  done
  echo "$BUSY" > "$ROOT/busy"
  # the queue on disk, for the saved state and the pending list (written by the pollers' side)
  if [ $(( NOW - LAST_QSAVE )) -ge 30 ]; then LAST_QSAVE=$NOW; printf '%s\n' "${QL[@]:$QI}" | awk 'NF' > queue.tmp && mv queue.tmp queue.tsv; fi
  sleep 1
done
stop_pollers; wait_slots; printf '%s\n' "${QL[@]:$QI}" | awk 'NF' > queue.tsv; state_save
echo stop > "$ROOT/ledger_loop.id"; kill "$LLOOP" 2>/dev/null; bash "$ROOT/base/tools/ledger_post.sh" once   # last lines
wait
echo "merger: time is up; the next scheduled run takes over"
