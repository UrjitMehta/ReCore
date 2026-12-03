#!/bin/bash
# Live view shown in a VM's terminal during a demonstration run.
# Usage: vm_view.sh User1 | Root
name="$1"

while true; do
    cols=$(( $(tput cols 2>/dev/null || echo 38) - 6 ))
    keep=$(( $(tput lines 2>/dev/null || echo 14) - 6 )); [ "$keep" -lt 3 ] && keep=3

    if [ "$name" = Root ]; then
        header="ROOT VM: forwarding"
        body=$(tail -n 600 /home/rootvm/recore-root.log 2>/dev/null \
            | grep -E "jobs/(submit|status)" | tail -n "$keep" \
            | sed -E 's/.*192\.168\.56\.10([1-8]):[0-9]+ - "POST \/jobs\/([a-z]+)[^"]*" ([0-9]+).*/User\1 -> server: \2 \3/')
    else
        training=$(pgrep -af "scripts\.train [0-9]" | grep -v "/bin/sh" | wc -l)
        header="$name | CPUs $(nproc) | jobs $training"
        body=$(tail -n "$keep" /tmp/recore-demo.log 2>/dev/null | sed -E \
            -e 's/^[0-9]{4}-[0-9]{2}-[0-9]{2} //' -e 's/,[0-9]{3} INFO / /' \
            -e 's/^([0-9]{2}:[0-9]{2}):[0-9]{2}/\1/' \
            -e "s/(fifo|recore)-(parallel|overask)-(uneven|all)-//g" -e "s/$name-j/j/g" \
            -e 's/REQUEST +(j?[^:]+): ([0-9]+) vCPU.*/ASK \1: \2 cores/' \
            -e 's/ANSWER +/ANSWER /' -e 's/ \((FIFO|RECORE|ReCore)\)$//' \
            -e 's/Started ([^ ]+) with ([0-9]+) online vCPUs/START \1 on \2 CPUs/' \
            -e 's/Reported ([^ ]+) as ([a-z]+).*/DONE \1 \2/' \
            -e 's/Output of ([^:]+):.*-> (.*)/\1 loss now \2/' \
            -e 's/=====.*(FIFO|ReCore).*=====/== \1 run ==/')
    fi

    printf '\033[H\033[2J\n\n\n    \033[1;33m%s\033[0m\n\n' "$(echo "$header" | cut -c1-"$cols")"
    printf '%s' "$(echo "$body" | cut -c1-"$cols" | sed 's/^/    /')"
    sleep 2
done
