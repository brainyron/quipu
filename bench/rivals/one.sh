#!/bin/bash
# one.sh TOOL : one memory per round, learn then ask, for rounds 1 2 3
cd ~/.cache/qb/dl; export BENCH_OUT=$HOME/.cache/qb/rivals; R=$BENCH_OUT; L=$R/one-$1.log
room() { while [ "$(memory_pressure | tail -1 | grep -oE '[0-9]+')" -lt 25 ]; do sleep 30; done; }
for r in 1 2 3; do
  for i in $(seq 1 120); do [ $(ls $R/results | grep -c "\.$r\.json") -ge 30 ] && break; sleep 60; done
  for i in 1 2 3; do [ -f $R/one/$r/$1/LEARNED ] && break; room; caffeinate -i python3 third.py learn $1 $r >> $L 2>&1; done
  for a in $1 $([ $1 = quipu ] && echo quipu-approved); do
    for i in 1 2 3; do [ $(ls $R/second-one/$a 2>/dev/null | grep -c "\.$r\.json") -ge 30 ] && break; room; caffeinate -i python3 third.py ask $a $r >> $L 2>&1; done
  done
done
ls $R/second-one/$1 | wc -l; grep -c FAILED $L
