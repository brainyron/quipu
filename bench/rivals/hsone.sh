#!/bin/bash
cd ~/.cache/qb/dl; export BENCH_OUT=$HOME/.cache/qb/rivals; L=$BENCH_OUT/one-hindsight.$1.log
for i in 1 2; do [ -f $BENCH_OUT/one/$1/hindsight/LEARNED ] || caffeinate -i python3 third.py learn hindsight $1 >> $L 2>&1; done
for i in 1 2 3; do [ $(ls $BENCH_OUT/second-one/hindsight 2>/dev/null | grep -c "\.$1\.json") -ge 30 ] || caffeinate -i python3 third.py ask hindsight $1 >> $L 2>&1; done
