#!/bin/sh
# usage: restart4.sh PORT DATADIR PIDFILE "probe1" "probe2" ...  (kill -9, restart, compare export + probes)
PORT=$1; DATA=$2; PIDF=$3; shift 3
OPS=$(curl -s localhost:$PORT/_test/export | python3 -c "import sys,json;print(json.load(sys.stdin)['reset']['ops_token'])")
snap() {
  curl -s localhost:$PORT/_test/export | md5
  for q in "$@"; do
    curl -s -H "Authorization: Bearer $OPS" "localhost:$PORT$q" | md5
  done
}
snap "$@" > /tmp/ba4/snap1.txt
kill -9 $(cat $PIDF); sleep 0.5
cd /Users/mac/Documents/hackathons/band-work/result/stage-4
(PORT=$PORT DATA_DIR=$DATA nohup python3 -u app/main.py > /tmp/ba4/restart.log 2>&1 & echo $! > $PIDF)
sleep 4
snap "$@" > /tmp/ba4/snap2.txt
if cmp -s /tmp/ba4/snap1.txt /tmp/ba4/snap2.txt; then echo SAME; else echo DIFFERENT; paste /tmp/ba4/snap1.txt /tmp/ba4/snap2.txt; fi
echo "probe sizes:"; for q in "$@"; do curl -s -H "Authorization: Bearer $OPS" "localhost:$PORT$q" | wc -c; done
