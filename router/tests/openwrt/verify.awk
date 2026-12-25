# Allow for guest clock skew and connections already in flight during changes.
$1 == "PHASE" {
    sub(/\r$/, "", $3)
    phase[++n] = $3
    at[n] = $2
}
$1 == "FLOW" {
    for (p = 1; p < n; ++p)
        if ($2 >= at[p]+5 && $2 < at[p+1]-5)
            count[p,$3,$4]++
}
END {
    if (n != 5 || phase[1] != "BASE" || phase[2] != "SENSOR" || phase[3] != "BLOCK" ||
        phase[4] != "RESTORED" || phase[5] != "DONE" || at[4]-at[3] < 175 || at[4]-at[3] > 200) {
        print "Invalid phase sequence or recovery interval"
        exit 1
    }
    for (p = 1; p <= 4; ++p) {
        for (ip = 100; ip <= 101; ++ip) {
            expect = (p == 1 || (p != 3 && ip == 100)) ? "ACK" : "TIMEOUT"
            ok = count[p,ip,expect]+0
            bad = 0
            for (k in count) {
                split(k, parts, SUBSEP)
                if (parts[1] == p && parts[2] == ip && parts[3] != expect) bad += count[k]
            }
            print "CHECK",phase[p],ip,expect,ok,"unexpected",bad
            if (ok < 2 || bad != 0) failed=1
        }
    }
    exit failed
}
