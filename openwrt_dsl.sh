#!/bin/sh
# Read-only Lantiq CPE status. Write only to standard output.
set -eu
pipe=$(command -v dsl_cpe_pipe.sh || command -v dsl_cpe_pipe) || {
    echo "Lantiq DSL CPE pipe not found" >&2
    exit 1
}
query() {
    field=$1
    shift
    printf '# %s %s # %s\n' "$pipe" "$*" "$field"
    "$pipe" "$@"
    printf '\n'
}
query LineState lsg
query G997_XTUSystemEnablingStatus g997xtusesg
for n in 0 1; do
    if [ "$n" = 0 ]; then side=US; else side=DS; fi
    query "G997_ChannelStatus_$side" g997csg 0 "$n"
    query "G997_BitAllocationNscShort_$side" g997bansg "$n" || :
    query "G997_SnrAllocationNscShort_$side" g997sansg "$n" || :
done
query FinalMode g997xtusesg
query FinalLineState lsg
