#!/usr/bin/env bash
# Exercise the production budget and admission paths without GitHub or a writer.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
ROOT=$(mktemp -d); export ROOT
trap 'touch "$ROOT/finish"; wait; rm -rf "$ROOT"' EXIT
mkdir -p "$ROOT/base/.github" "$ROOT/done" "$ROOT/review-rows"
cd "$ROOT"
touch queue.tsv verdicts.log
source "$repo/tools/merger_workers.sh"
source "$repo/tools/merger_order.sh"
source "$repo/tools/merger_pick.sh"
sed -n '/^budget() {/,/^}/p' "$repo/tools/merger_loop.sh" > budget.sh
source budget.sh
sed -n '/^  # every free slot takes/,/^  sleep 1/{ /^  sleep 1/!p; }' "$repo/tools/merger_loop.sh" > admit.sh
grep -q 'can_admit_review_slot' admit.sh
control="$ROOT/base/.github/merger-workers"
SLOTS=2; MAXS=12; SZ=100; NOW=$(date +%s); expiry=$(( NOW + 300 ))
review_worker_target "$NOW"
[[ "$TARGET_SLOTS" = 2 ]]
for config in 'use 49' 'use 00' 'use 12 extra' 'other 12'; do
  echo "$config $expiry" > "$control"; review_worker_target "$NOW"; [[ "$TARGET_SLOTS" = 2 ]]
done
# The new ceiling is set by the running dispatcher. A helper loaded by an
# older dispatcher still enforces its previous bound.
MAX_TRIAL_SLOTS=56; MAXS=60
for count in 55 56; do
  echo "use $count $expiry" > "$control"; review_worker_target "$NOW"; [[ "$TARGET_SLOTS" = "$count" ]]
done
echo "use 57 $expiry" > "$control"; review_worker_target "$NOW"; [[ "$TARGET_SLOTS" = 2 ]]
MAXS=12
echo "use 40 $expiry" > "$control"
review_worker_target "$NOW"; [[ "$TARGET_SLOTS" = 12 ]]
review_worker_target "$expiry"; [[ "$TARGET_SLOTS" = 2 ]]

# A comparable sample can grant extra capacity. Unknown, low and excessively
# different readings cannot grant it, even when the control file is valid.
OMA_TOKEN_FILE=none
gh() {
  [[ "${MOCK_DOWN:-0}" = 0 ]] || return 1
  if [[ "${!#}" = .resources.core.limit ]]; then echo 15000; else echo "$rem_value $reset_value 9000 $reset_value 15000"; fi
}
nap() { :; }
rem_value=13995; reset_value=$(( NOW + 3600 ))
sample() {
  PREV_T=$(( $(date +%s) - 15 )); PREV_RESET=$reset_value; PREV_REM=$1; unset BURN_AVG
  budget
}
# Capacity checks should depend on the selected fixture, including on small CI disks.
FREE=16384
df() { printf 'heading\nvolume 1 2 %s 4 /\n' "$FREE"; }
echo 2 > busy
sample 14000; [[ $(cat slots_cap) = 12 ]]
MOCK_DOWN=1; sample 14000; [[ $(cat slots_cap) = 2 ]]; MOCK_DOWN=0
sample 14994; [[ $(cat slots_cap) = 2 ]]
rem_value=650; sample 850; [[ $(cat slots_cap) = 2 ]]
rem_value=13995; sample 14000; [[ $(cat slots_cap) = 12 ]]
(
  # Cold-start sample from the live merger: background polling used most of
  # the 252 calls/min even with just two workers. Compare with ordinary pacing.
  SLOTS=32; MAXS=48
  echo "use 48 $expiry" > "$control"
  clock=$NOW
  date() {
    if [[ "${!#}" == +%s ]]; then echo "$clock"; else command date "$@"; fi
  }
  reset_value=$(( clock + 3000 )); rem_value=13347
  for count in 2 0 unknown 31; do
    echo "$count" > busy
    sample 13410; [[ $(cat slots_cap) = 31 ]]
  done
  rm busy
  sample 13410; [[ $(cat slots_cap) = 31 ]]
  # With ample headroom a warming runner recovers to baseline; extending
  # the grant requires a real observation of a fully occupied baseline.
  echo 2 > busy; sample 13352; [[ $(cat slots_cap) = 32 ]]
  echo 32 > busy; sample 13352; [[ $(cat slots_cap) = 48 ]]
  # Reused checkouts can fill the runner while the API budget stays healthy.
  # A low or unreadable disk gauge revokes the live grant. Rate limits can
  # still reduce ordinary capacity during the same shortage.
  df() { printf 'heading\nvolume 1 2 %s 4 /\n' "$FREE"; }
  FREE=$(( SZ + 3071 )); sample 13352
  [[ $(cat slots_cap) = 32 && ! -e extra_slots_until ]]
  FREE=unknown; sample 13352
  [[ $(cat slots_cap) = 32 && ! -e extra_slots_until ]]
  FREE=$(( SZ + 3072 )); sample 13352
  [[ $(cat slots_cap) = 48 && -s extra_slots_until ]]
  FREE=0
  rem_value=650; sample 713; [[ $(cat slots_cap) = 2 ]]
)
echo "use 40 $expiry" > "$control"; echo 2 > busy; sample 14000
review_worker_target "$NOW"; RUNNING_REVIEWS=2
echo "$(( NOW - 1 ))" > extra_slots_until
if can_admit_review_slot 3; then exit 1; fi
echo "$expiry" > extra_slots_until
if can_admit_review_slot 3; then exit 1; fi
OMA_ORDER_MODE=use; ORDER_END=$(( NOW - 1 ))
if can_admit_review_slot 3; then exit 1; fi
ORDER_END=$expiry; can_admit_review_slot 3
NEW_CHECKOUT=0
df() { printf 'heading\nvolume 1 2 %s 4 /\n' "$FREE"; }
FREE=3100
if can_prepare_review_slot 3; then exit 1; fi
FREE=5000; can_prepare_review_slot 3
if can_prepare_review_slot 4; then exit 1; fi
FREE=16384

# Alternate two observed windows. A first or stale observation cannot grant
# extra slots, and a healthy window cannot lift a restriction in another one.
(
echo "use $expiry" > "$ROOT/base/.github/merger-budget-windows"
echo token-generation > "$OMA_TOKEN_FILE"
a=$(( NOW + 3500 )); b=$(( NOW + 3550 )); clock=$NOW
date() {
  if [[ "${!#}" == +%s ]]; then echo "$clock"; else command date "$@"; fi
}
observe() {
  clock=$(( clock + 12 )); reset_value=$1; rem_value=$2; budget
  [[ $(cat slots_cap) == "$3" ]]
}
observe "$a" 14000 2; observe "$b" 14000 2
observe "$a" 13996 2; observe "$b" 13996 12; observe "$a" 13992 12
observe "$b" 13100 2; observe "$a" 13988 2
clock=$(( clock + 65 )); observe "$a" 13984 2
MOCK_DOWN=1; observe "$a" 13980 2; MOCK_DOWN=0
observe "$a" 13976 2; observe "$a" 13972 12
mv "$OMA_TOKEN_FILE" old-generation; echo replacement > "$OMA_TOKEN_FILE"
observe "$a" 13968 2
rm "$ROOT/base/.github/merger-budget-windows" "$OMA_TOKEN_FILE"
)
# Replay the 06:44-06:46 production shape: a group finishes and the latest
# occupied count is below 32. Only the opt-in mode can extend at that point.
(
  ROOT="$ROOT/warm-pool"; mkdir -p "$ROOT/base/.github"; cd "$ROOT"
  touch queue.tsv verdicts.log; control="$ROOT/base/.github/merger-workers"
  SLOTS=32; MAXS=48; expiry=$(( NOW + 1200 )); echo "use 40 $expiry" > "$control"
  echo "warm $expiry" > "$ROOT/base/.github/merger-budget-windows"
  echo token > "$OMA_TOKEN_FILE"
  clock=$NOW; reset_value=$(( clock + 600 ))
  date() { if [[ "${!#}" == +%s ]]; then echo "$clock"; else command date "$@"; fi; }
  df() { printf 'heading\nvolume 1 2 9000 4 /\n'; }
  observe() {
    echo "$1" > busy; clock=$(( clock + 15 )); rem_value=$2; budget
    [[ $(cat slots_cap) == "$3" ]]
  }
  observe 31 5800 32; observe 31 5760 32
  observe 32 5720 40; observe 31 5680 40; observe 24 5640 40
  observe 23 5600 32; observe 31 5600 32
  # A high immediate rate forbids the extra grant even with a lower moving average.
  observe 31 5300 32
  clock=$(( clock + 121 )); observe 30 5260 32; observe 30 5220 32
  observe 32 5180 40
  mv "$OMA_TOKEN_FILE" first-token; echo replacement > "$OMA_TOKEN_FILE"
  observe 30 5140 32; observe 30 5100 32
  observe 32 5060 40
  echo "use $expiry" > "$ROOT/base/.github/merger-budget-windows"
  observe 30 5020 32
)
# When GraphQL is entirely unused its reset may track the wall clock.
# A positive REST decrement on the same credential and REST reset is still
# required. A used GraphQL bucket, a new REST bucket, or missing fields
# cannot borrow the history of the idle bucket.
(
  ROOT="$ROOT/idle"; mkdir -p "$ROOT/base/.github"; touch "$ROOT/queue.tsv" "$ROOT/verdicts.log"
  cd "$ROOT"; control="$ROOT/base/.github/merger-workers"; OMA_TOKEN_FILE="$ROOT/token"
  SLOTS=2; MAXS=12; echo "use 12 $expiry" > "$control"
  echo "idle $expiry" > "$ROOT/base/.github/merger-budget-windows"
  echo token > "$OMA_TOKEN_FILE"; echo 2 > busy
  clock=$NOW; reset_value=$(( NOW + 600 ))
  date() { if [[ "${!#}" == +%s ]]; then echo "$clock"; else command date "$@"; fi; }
  gh() { echo "$rem_value $reset_value $graph_left $graph_reset 15000 $graph_extra"; }
  graph_left=10000; graph_extra="10000 0"
  read_sample() {
    clock=$(( clock + 15 )); rem_value=$1; graph_reset=$(( clock + ${3:-3600} )); budget
    [[ $(cat slots_cap) == "$2" ]]
  }
  read_sample 5000 2; read_sample 4990 12; read_sample 4990 2
  read_sample 4980 12; reset_value=$(( reset_value + 100 ))
  read_sample 4900 2
  # The cap from a second observed window still governs.
  graph_left=9999; graph_extra="10000 1"
  read_sample 4890 2; read_sample 4880 2
  graph_left=10000; graph_extra=""
  read_sample 4870 2; read_sample 4860 2
  graph_extra="10000 0"; read_sample 4850 2 300; read_sample 4840 2 300
)
rem_value=13995; sample 14000; [[ $(cat slots_cap) = 12 ]]
# Run the actual dispatch loop with ordinary workers held open on a local signal.
declare -A SPID=() SLOT_TICKET=() SLOT_HEADS=() SLOT_ROW=() SLOT_FAST=()
ORDER_DIR="$ROOT/order"; mkdir -p "$ORDER_DIR"
echo "use $expiry" > "$ROOT/base/.github/merger-review-order"
ORDER_SEQ=0; ORDER_ROWS="$ROOT/review-rows"; ORDER_BROKEN=0; LAST_ORDER_RETRY=$NOW
QI=0; LAST_QSAVE=$NOW; START=0; QL=()
for (( n=1; n<=25; n++ )); do
  printf -v row '%s\t%040d\t1\turl\t2026-01-01T00:00:00Z\tsuccess\tcheck-proof #%s\t' "$n" "$n" "$n"
  QL+=("$row")
done
declare -A SYNCED=() SYNCED_AT=() SYNC_RETRY=() SYNC_PIDS=() SYNC_REVS=()
TOOLS_REV=version-one; COLD_SYNC=""; MAXS=4
sync_slot() {
  [[ ${SYNC_FAIL:-0} = 0 ]] || return 1
  while [[ -e "$ROOT/pause-copy" && ! -e "$ROOT/finish" ]]; do sleep .05; done
  mkdir -p "$ROOT/base_$1"
}
verdict() { while [[ ! -e "$ROOT/finish" ]]; do sleep .05; done; }
step() { NOW=$(date +%s); source ./admit.sh || return $?; }
touch budget_low; step; [[ "$QI" = 0 ]]; rm budget_low
SYNC_FAIL=1; step; finish_slot_sync wait
[[ "$QI" = 0 && ! -e done/1.1 && ${SYNC_RETRY[1]} -gt "$NOW" ]]; SYNC_FAIL=0
# Slot one is retrying. Slot two can prepare, then repeatedly serve eligible
# rows while another checkout is blocked. A pending copy owns no queue row.
step; finish_slot_sync wait
touch pause-copy; step
[[ "$QI" = 1 && -n ${SYNC_PIDS[3]:-} && ! -e done/2.1 ]]
kill "${SPID[2]}"; wait "${SPID[2]}" || true
step; [[ "$QI" = 2 && -n ${SYNC_PIDS[3]:-} && ! -e done/3.1 ]]
# A trusted tools update during the delayed copy invalidates its result.
TOOLS_REV=version-two; rm pause-copy; finish_slot_sync wait
[[ ${SYNCED[3]} = version-one ]]
SYNC_RETRY[1]=0
for (( k=0; k<6; k++ )); do step; finish_slot_sync wait; done
[[ "$QI" = 5 && "$BUSY" = 4 && ${SYNCED[3]} = version-two ]]
# No admissions while high slots drain after an expiry, even if low slots are vacant.
echo "use 40 $(( NOW - 1 ))" > "$control"
kill "${SPID[1]}" "${SPID[2]}"
wait "${SPID[1]}" || true; wait "${SPID[2]}" || true
step; [[ "$QI" = 5 && "$BUSY" = 2 ]]
touch finish; wait
step; finish_slot_sync wait; step; [[ "$QI" -ge 6 ]]
echo 'Timed worker capacity, disk limit, budget pause, expiry, and checkout retry passed.'

# Two existing, idle destinations can copy at once under the timed trial.
# Fresh checkouts stay serial. Expiry and low disk affect new copies only.
(
  ROOT="$ROOT/pairs"; mkdir -p "$ROOT/base/.github"
  SYNC_PIDS=(); SYNC_REVS=(); SYNCED=(); SYNCED_AT=(); SYNC_RETRY=(); COLD_SYNC=""
  NOW=$(date +%s); TOOLS_REV=first; SZ=100; SLOTS=4; NEW_CHECKOUT=0
  policy="$ROOT/base/.github/merger-warm-checkouts"
  echo "pair $(( NOW + 100 ))" > "$policy"
  for slot in 1 2 3; do mkdir -p "$ROOT/base_$slot/.git"; touch "$ROOT/base_$slot/.git/HEAD"; done
  sync_slot() { while [[ ! -e "$ROOT/go-$1" ]]; do sleep .05; done; [[ $1 != 2 ]]; }
  df() { printf 'heading\nvolume 1 2 %s 4 /\n' "$FREE"; }
  FREE=3172; ready_review_slot 1 || :; ready_review_slot 2 || :
  [[ ${#SYNC_PIDS[@]} == 1 && -n ${SYNC_PIDS[1]:-} ]]
  FREE=3400; NOW=$(( NOW + 1 )); ready_review_slot 4 || :
  [[ ${#SYNC_PIDS[@]} == 1 ]]
  ready_review_slot 2 || :; ready_review_slot 3 || :
  [[ ${#SYNC_PIDS[@]} == 2 && -n ${SYNC_PIDS[2]:-} ]]
  echo "pair $NOW" > "$policy"; TOOLS_REV=second; touch "$ROOT/go-1"
  wait "${SYNC_PIDS[1]}"; finish_slot_sync
  [[ ${SYNCED[1]} == first && -n ${SYNC_PIDS[2]:-} ]]
  NOW=$(( NOW + 1 )); ready_review_slot 3 || :; [[ ${#SYNC_PIDS[@]} == 1 ]]
  touch "$ROOT/go-2"; finish_slot_sync wait
  [[ ${#SYNC_PIDS[@]} == 0 && ${SYNC_RETRY[2]} -gt $NOW && -z ${SYNCED[2]:-} ]]
  echo "pair $(( NOW + 100 ))" > "$policy"; ready_review_slot 4 || :; ready_review_slot 3 || :
  [[ $COLD_SYNC == 4 && ${#SYNC_PIDS[@]} == 1 ]]
  touch "$ROOT/go-4"; finish_slot_sync wait; [[ -z $COLD_SYNC ]]
)

# A slot can read every pinned blob and materialize the selected submission.
# Expiry or a failed conversion reconstructs the normal checkout, including
# tracked files overwritten by a previous review.
(
  ROOT="$ROOT/copies"; mkdir -p "$ROOT/base"/{proofs,statements,reductions,tools,.github}
  git -C "$ROOT/base" init -q
  echo archived > "$ROOT/base/proofs/prior.lean"
  echo trusted > "$ROOT/base/statements/existing.lean"
  echo code > "$ROOT/base/tools/example"
  git -C "$ROOT/base" add .
  git -C "$ROOT/base" -c user.name=test -c user.email=test@example.org commit -qm fixture
  echo 'use 1 4102444800' > "$ROOT/base/.github/merger-sparse-slots"
  copy_review_checkout 2
  [[ -f "$ROOT/base_2/proofs/prior.lean" ]]
  if command -v rsync >/dev/null; then
    copy_review_checkout 1
    [[ ! -e "$ROOT/base_1/proofs/prior.lean" && -s "$ROOT/base_1/statements/existing.lean" ]]
    [[ $(git -C "$ROOT/base_1" status --porcelain --untracked-files=no) == "" ]]
    [[ $(git -C "$ROOT/base_1" write-tree) == "$(git -C "$ROOT/base" rev-parse 'HEAD^{tree}')" ]]
    mkdir -p "$ROOT/base_1/proofs"
    git -C "$ROOT/base_1" show HEAD:proofs/prior.lean > "$ROOT/base_1/proofs/prior.lean"
    cmp "$ROOT/base_1/proofs/prior.lean" "$ROOT/base/proofs/prior.lean"
    echo other > "$ROOT/base_1/proofs/stale.lean"
    copy_review_checkout 1
    [[ ! -e "$ROOT/base_1/proofs/stale.lean" && ! -e "$ROOT/base_1/proofs/prior.lean" ]]
    git() { [[ " $* " != *" sparse-checkout set "* ]] && command git "$@"; }
    copy_review_checkout 1
    unset -f git
    cmp "$ROOT/base_1/proofs/prior.lean" "$ROOT/base/proofs/prior.lean"
    [[ $(git -C "$ROOT/base_1" config --bool core.sparseCheckout) != true ]]
    echo 'use 1 1000000000' > "$ROOT/base/.github/merger-sparse-slots"
    copy_review_checkout 1
    [[ -f "$ROOT/base_1/proofs/prior.lean" ]]
  fi
)

# Real Git packs survive source removal. The shared inode is limited to pack
# data, and failure to create a link still produces a usable private checkout.
(
  if ! command -v rsync >/dev/null; then exit 0; fi
  ROOT="$ROOT/pack-test"; base="$ROOT/base"
  mkdir -p "$base/.github"
  git -C "$base" init -q
  echo sample > "$base/selected"
  git -C "$base" add selected
  git -C "$base" -c user.name=test -c user.email=test@localhost commit -qm sample
  git -C "$base" repack -adq
  packs=("$base"/.git/objects/pack/pack-*.pack)
  [[ ${#packs[@]} == 1 && -f ${packs[0]} ]]
  pack=${packs[0]#"$base/"}
  echo "use 2 $expiry" > "$base/.github/merger-pack-slots"
  copy_review_checkout 1
  [[ "$ROOT/base_1/$pack" -ef "$base/$pack" ]]
  for private in ".git/index" ".git/config" "${pack%.pack}.idx" selected; do
    [[ ! "$ROOT/base_1/$private" -ef "$base/$private" ]]
  done
  copy_review_checkout 3
  [[ ! "$ROOT/base_3/$pack" -ef "$base/$pack" ]]
  ln() { return 1; }
  copy_review_checkout 2
  unset -f ln
  [[ ! "$ROOT/base_2/$pack" -ef "$base/$pack" ]]
  echo 'use 4 1000000000' > "$base/.github/merger-pack-slots"
  copy_review_checkout 4
  [[ ! "$ROOT/base_4/$pack" -ef "$base/$pack" ]]
  mv "$base" "$ROOT/original"
  for slot in 1 2 3 4; do
    [[ $(git -C "$ROOT/base_$slot" show HEAD:selected) == sample ]]
  done
)
