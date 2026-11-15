#!/bin/sh
# Live view helper, run on the NAC over one SSH session by nac_manager.liveview.
# Reads one request per line on stdin and answers on stdout:
#
#   sums FB ROWS BANDS STRIDE   -> "SUMS <pan_y> <md5> <md5> ..." (one md5 per band
#                                  of ROWS rows, starting at the visible area)
#   band FB Y ROWS STRIDE       -> "DATA <n>" then n bytes: rows Y.. of /dev/fbFB, gzip -1
#   touch N                     -> the next N bytes (struct input_event records) are
#                                  written to /dev/input/event0 in one write; "OK"
#   quit                        -> exit
#
# Must keep LF line endings.

T=/tmp/.nac-liveview.$$
trap 'rm -f "$T" "$T.ev"' EXIT
while read -r cmd a b c d; do
  case "$cmd" in
    sums)
      y=$(cut -d, -f2 /sys/class/graphics/fb$a/pan 2>/dev/null)
      y=${y:-0}
      out="SUMS $y"
      i=0
      while [ $i -lt $c ]; do
        s=$(dd if=/dev/fb$a bs=$d skip=$((y + i * b)) count=$b 2>/dev/null | md5sum)
        out="$out ${s%% *}"
        i=$((i + 1))
      done
      echo "$out"
      ;;
    band)
      dd if=/dev/fb$a bs=$d skip=$b count=$c 2>/dev/null | gzip -1 > "$T"
      echo "DATA $(wc -c < "$T")"
      cat "$T"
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
