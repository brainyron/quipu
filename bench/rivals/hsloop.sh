#!/bin/bash
# hsloop.sh ROUND : Hindsight on every question of one round, waits when the Mac is short of memory; one runner per round
cd ~/.cache/qb/dl; export PART=$1; R=~/.cache/qb/rivals; n() { ls $R/second/hindsight | grep -c "\.$1\.json"; }
if ! mkdir $R/hs-lock.$1 2>/dev/null; then while [ -d $R/hs-lock.$1 ]; do sleep 20; done; n $1; exit 0; fi
trap "rmdir $R/hs-lock.$1" EXIT
for i in $(seq 1 60); do
  [ "$(memory_pressure | tail -1 | grep -oE '[0-9]+')" -lt 15 ] && { sleep 60; continue; }
  caffeinate -i python3 second.py hindsight 0 >> $R/second-hind.$1.log 2>&1
  [ $(n $1) -ge 30 ] && break; sleep 45
done
n $1; grep -c FAILED $R/second-hind.$1.log; true
