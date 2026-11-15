#!/bin/sh
# Live view helper, run on the NAC over an SSH session by nac_manager.liveview.
# Reads one request per line on stdin and answers on stdout:
#
#   sums FB ROWS BANDS STRIDE   -> "SUMS <pan_y> <md5> <md5> ..." (one md5 per band
#                                  of ROWS rows of the visible area)
#   bands FB ROWS STRIDE Y i..  -> for each band i, in order: "DATA <i> <n>" then n
#                                  bytes (rows Y+i*ROWS.. of /dev/fbFB, gzip -1); "END"
#   touch N                     -> the next N bytes (struct input_event records) are
#                                  written to /dev/input/event0 in one write; "OK"
#   quit                        -> exit
#
# The work is spread over WORKERS processes (the NAC has 4 cores; gzip is the
# slow part). Must keep LF line endings.

WORKERS=4
T=/tmp/.nac-liveview.$$
trap 'rm -f "$T".*' EXIT

while read -r cmd a b c d rest; do
  case "$cmd" in
    sums)
      y=$(cut -d, -f2 /sys/class/graphics/fb$a/pan 2>/dev/null)
      y=${y:-0}
      # Each band: one dd and one md5sum, nothing else (process starts are
      # what this costs on the NAC); the results are joined in one go.
      w=0
      while [ $w -lt $WORKERS ]; do
        ( i=$w
          while [ $i -lt $c ]; do
            dd if=/dev/fb$a bs=$d skip=$((y + i * b)) count=$b 2>/dev/null | md5sum > "$T.s$i"
            i=$((i + WORKERS))
          done ) &
        w=$((w + 1))
      done
      files=""
      i=0
      while [ $i -lt $c ]; do
        files="$files $T.s$i"
        i=$((i + 1))
      done
      wait
      echo "SUMS $y $(cat $files | cut -c1-32 | tr '\n' ' ')"
      rm -f "$T".s*
      ;;
    bands)
      # a=FB b=ROWS c=STRIDE d=Y, rest = band indexes
      set -- $rest
      n=$#
      rm -f "$T".b*
      w=0
      while [ $w -lt $WORKERS ]; do
        ( k=0
          for i in "$@"; do
            if [ $((k % WORKERS)) -eq $w ]; then
              dd if=/dev/fb$a bs=$c skip=$((d + i * b)) count=$b 2>/dev/null | gzip -1 > "$T.b$i"
              : > "$T.b$i.done"
            fi
            k=$((k + 1))
          done ) &
        w=$((w + 1))
      done
      # send each band as soon as it is ready, in the order asked for
      for i in "$@"; do
        while [ ! -e "$T.b$i.done" ]; do usleep 5000; done
        echo "DATA $i $(wc -c < "$T.b$i")"
        cat "$T.b$i"
      done
      wait
      rm -f "$T".b*
      echo "END"
      ;;
    touch)
      dd bs=1 count=$a of="$T.ev" 2>/dev/null
      cat "$T.ev" > /dev/input/event0 && echo OK || echo ERR
      ;;
    quit)
      exit 0
      ;;
    *)
      echo "ERR unknown request"
      ;;
  esac
done
