#!/bin/bash
# Show a test weather alert on the dashboard for 5 minutes.
#   alert-test.sh warning    a test Tornado Warning, with the tones and voice
#   alert-test.sh advisory   a test Wind Advisory (scrolls along the bottom)
#   alert-test.sh clear      remove the test alerts
kind="${1:-warning}"
case "$kind" in warning|advisory|clear) ;; *) echo "usage: $0 warning|advisory|clear" >&2; exit 2 ;; esac
curl -fsS -X POST -H "X-MediaPi: 1" "http://127.0.0.1:8686/test-alert?kind=$kind" >/dev/null \
  && echo "Sent a test $kind." || echo "Could not reach the dashboard server. Is mediapi-display running?" >&2
