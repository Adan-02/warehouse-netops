# Independent expectations for the baseline. The router log comes first.
BEGIN {
    if (!phase) phase = "BASE"
    zones = split(vpn ? "office iot wan service vpn" : "office iot wan service", role)
    split("22 1883 8080 self peer", port)
}
$1 == "PHASE" && $3 == phase { start = $2; starts++ }
$1 == "PHASE" && $3 == phase "-end" { stop = $2; stops++ }
$1 == "ENDPOINT" && NF == 4 { ready[$2]++; if (phase=="BASE") print }
$1 == "QCHECK" && $2 == "fw4" && $5 ~ /^[0-9]+$/ { handle[$4] = $5 }
$1 == "COUNT" && $4 ~ /^[0-9]+$/ { packets[$2,$3] = $4; seen[$2,$3]++ }
$1 == "TCP" && $5 == "CONNECT" { connected[$3,$4]++ }
$1 == "FLOW" && $2 == phase && $4 ~ /^[0-9]+$/ { flow[$3]=$4; found[$3]++ }
$1 == "QCHECK" && $2 == "WireGuard" && $3 == "authenticated" { auth++ }
$1 == "QCHECK" && $2 == "WAN" { wan[++steps] = $3 }
$1 == "TCP" && $2 >= start+5 && $2 < stop-5 {
    attempts[$3,$4]++
    result[$3,$4,$5]++
    half[$3,$4,($2 < (start+stop)/2 ? 1 : 2)]++
}
END {
    if (starts != 1 || stops != 1 || stop-start < 45 || stop-start > 60) {
        print "Invalid measurement window"
        exit 1
    }
    if (!("before" in handle) || handle["before"] != handle["after"]) {
        print "Firewall table missing or replaced during apply"
        failed=1
    }
    if (vpn && (auth!=1 || steps!=2 || wan[1]!="up=false" || wan[2]!="up=true")) {
        print "Missing VPN or WAN transition evidence"
        failed=1
    }
    for (i=1; i<=zones; ++i) {
        zone = role[i]
        disconnected = phase=="OUTAGE" && (zone=="vpn" || zone=="wan")
        if (ready[zone] != 1) failed=1
        blocked = 0
        for (p=1; p<=((zone=="office" || zone=="iot") ? 5 : 3); ++p) {
            target = port[p]
            allow = (zone=="service" || target=="self" || (zone=="vpn" && target!=1883) ||
                     (zone=="office" && target==8080) || (zone=="iot" && target==1883))
            expect = (allow && !disconnected) ? "CONNECT" : "TIMEOUT"
            ok = result[zone,target,expect]+0
            if (disconnected && zone=="wan") {
                # The direct next hop may stop answering ARP. This is evidence
                # of an outage only, never a substitute for a firewall DROP.
                lost = result[zone,target,"UNREACHABLE"]+0
                print "WAN-LOSS",target,"timeouts",ok,"unreachable",lost
                ok += lost
                expect = "OFFLINE"
            }
            bad = attempts[zone,target]-ok
            if (!allow) {
                blocked += ok
                # No grace period for a forbidden connection, even during apply.
                if (connected[zone,target]) {
                    print "FORBIDDEN CONNECT",zone,target,connected[zone,target]
                    failed=1
                }
            }
            print "CHECK",zone,target,expect,ok,"unexpected",bad
            if (ok < 2 || bad != 0 || !half[zone,target,1] || !half[zone,target,2]) failed=1
            if (zone=="service" || target=="self") continue
            pre = "pre-" zone "-" target
            post = "post-" zone "-" target
            print "FORWARD",zone,target,"before",flow[pre]+0,"after",flow[post]+0
            if (found[pre]!=1 || found[post]!=1 ||
                (disconnected ? flow[pre]!=0 : flow[pre]<ok) ||
                (expect=="CONNECT" ? flow[post]<ok : flow[post]!=0)) failed=1
        }
        if (zone=="service") continue
        delta = packets[phase "-end",zone]-packets[phase "-start",zone]
        if (seen[phase "-start",zone]!=1 || seen[phase "-end",zone]!=1) failed=1
        if (disconnected) {
            # No tunnel traffic can reach the router while its WAN is down.
            if (delta!=0) failed=1
            continue
        }
        print "DROP",zone,"packets",delta,"timeouts",blocked
        if (delta<blocked) failed=1
    }
    exit failed
}
