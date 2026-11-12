#!/bin/sh
# Netzsperre fuer den Portal-Browser (R75): zweite Schicht hinter portal/sperre.py.
# Der Container bewerbung-portal surft auf fremden Portalseiten; die Sperre im Browser
# laesst DNS-Rebinding offen (erst oeffentlich, dann privat aufgeloest). Diese Regeln
# sperren auf Netzebene alles Nichtoeffentliche, was das Subnetz bewerbung-portal-aus
# erreichen koennte.
#
# Aufruf: portal-sperre.sh add | del | zeigen
#   add     legt die Regeln an (idempotent: iptables -C ... || iptables -I ...)
#   del     entfernt sie wieder (jede Regel mit || true, auch ohne vorheriges add)
#   zeigen  gibt die Regeln dieses Skripts aus
#
# Auf der VM nach /usr/local/sbin/bewerbung-portal-sperre kopiert, gestartet von
# bewerbung-portal-sperre.service. Vorbild: supabase-lan-sperre.
#
# Kein ip6tables: Das Netz hat kein IPv6 (kein enable_ipv6 in docker-compose.yml).
# Wird IPv6 eingeschaltet, braucht es eine eigene IPv6-Regel, sonst ist es ungesperrt.
set -eu

# Gleicher Wert wie das Subnetz von bewerbung-portal-aus in docker-compose.yml.
SUBNETZ=10.231.42.0/24
IPT=${IPTABLES:-iptables}
RESOLV=${PORTAL_SPERRE_RESOLV:-/etc/resolv.conf}
REJECT="-j REJECT --reject-with icmp-admin-prohibited"
ZIELE="10.0.0.0/8 172.16.0.0/12 192.168.0.0/16 100.64.0.0/10 169.254.0.0/16 127.0.0.0/8 0.0.0.0/8 224.0.0.0/4 240.0.0.0/4"

usage() {
    echo "Aufruf: $0 add | del | zeigen" >&2
    exit 2
}

# IPv4-Adresse a.b.c.d als Zahl (kein bash-Only: nur POSIX-Arithmetik).
ip_zahl() {
    _alt=$IFS
    IFS=.
    # shellcheck disable=SC2086
    set -- $1
    IFS=$_alt
    echo $(($1 * 16777216 + $2 * 65536 + $3 * 256 + $4))
}

# liegt $1 (IPv4) im CIDR-Bereich $2?
im_bereich() {
    _ip=$(ip_zahl "$1")
    _netz=$(ip_zahl "${2%/*}")
    _bits=${2#*/}
    _maske=$(((4294967295 << (32 - _bits)) & 4294967295))
    [ $((_ip & _maske)) -eq $((_netz & _maske)) ]
}

# Nameserver aus der resolv.conf, die in einem gesperrten Bereich liegen und nicht
# Loopback sind (127.* bedient der Host selbst, im Container ist das ein anderer Ort).
# Pro Zeile eine Adresse. Fehlt die Datei: keine Ausnahmen.
ausnahme_nameserver() {
    [ -r "$RESOLV" ] || return 0
    while read -r schluessel wert _rest; do
        [ "$schluessel" = nameserver ] || continue
        case "$wert" in
            127.*) continue ;;
            *[!0-9.]* | "") continue ;; # IPv6 und Unsinn
        esac
        case "$wert" in
            *.*.*.*) ;;
            *) continue ;;
        esac
        for ziel in $ZIELE; do
            if im_bereich "$wert" "$ziel"; then
                echo "$wert"
                break
            fi
        done
    done <"$RESOLV"
}

# Regel anlegen, falls noch nicht da. -I stellt sie vorn ein.
einfuegen() {
    $IPT -C "$@" 2>/dev/null || $IPT -I "$@"
}

# Regel entfernen; fehlt sie, ist das kein Fehler.
entfernen() {
    $IPT -D "$@" 2>/dev/null || true
}

# Ist das eine Regel dieses Skripts? $1 Kette, $2 Regel aus `-S` (nach "-A KETTE").
# Nur die vier eigenen Formen, jeweils mit `-s $SUBNETZ` (nicht `! -s`). Fremde Regeln
# im selben Subnetz (z. B. ein ACCEPT fuer Port 22) bleiben unberuehrt. iptables-nft
# gibt normalisiert aus (`-d 1.2.3.4/32`, `-p udp -m udp`); das nehmen die Muster hin.
eigene_regel() {
    _kette=$1
    _regel=$2
    _rest=${_regel#"-s $SUBNETZ "}
    [ "$_rest" != "$_regel" ] || return 1
    case "$_kette" in
        DOCKER-USER)
            # -d ZIEL -j REJECT ...
            _ziel=${_rest#"-d "}
            [ "$_ziel" != "$_rest" ] || return 1
            _dst=${_ziel%" $REJECT"}
            if [ "$_dst" != "$_ziel" ]; then
                case "$_dst" in *" "*) return 1 ;; esac
                return 0
            fi
            _dst=${_ziel%" --dport 53 -j RETURN"}
            ;;
        INPUT)
            [ "$_rest" = "$REJECT" ] && return 0
            _ziel=${_rest#"-d "}
            [ "$_ziel" != "$_rest" ] || return 1
            _dst=${_ziel%" --dport 53 -j ACCEPT"}
            ;;
        *) return 1 ;;
    esac
    # DNS-Ausnahme: "ADRESSE -p PROTO [-m PROTO]" vor "--dport 53 ...".
    [ "$_dst" != "$_ziel" ] || return 1
    _adresse=${_dst%% *}
    case "${_dst#"$_adresse"}" in
        " -p udp" | " -p udp -m udp" | " -p tcp" | " -p tcp -m tcp") return 0 ;;
    esac
    return 1
}

# Eigene Regeln einer Kette aus `-S` ("-A KETTE regel...") auflisten.
eigene_regeln() {
    $IPT -S "$1" 2>/dev/null | while read -r aktion kette regel; do
        [ "$aktion" = "-A" ] || continue
        if eigene_regel "$kette" "$regel"; then
            echo "$aktion $kette $regel"
        fi
    done
}

# Alle eigenen Regeln einer Kette entfernen (auch Reste aus einer frueheren resolv.conf).
aufraeumen() {
    eigene_regeln "$1" | while read -r _aktion kette regel; do
        # shellcheck disable=SC2086
        $IPT -D "$kette" $regel 2>/dev/null || true
    done
}

zeigen() {
    for kette in DOCKER-USER INPUT; do
        eigene_regeln "$kette"
    done
}

add() {
    # Erst die REJECT-Regeln, dann die Ausnahmen: -I stellt jede Regel vorn ein, so
    # stehen die Ausnahmen am Ende vor allen REJECT-Regeln dieses Skripts.
    for ziel in $ZIELE; do
        # shellcheck disable=SC2086
        einfuegen DOCKER-USER -s "$SUBNETZ" -d "$ziel" $REJECT
    done
    # Der Container braucht keinen Dienst des Hosts.
    # shellcheck disable=SC2086
    einfuegen INPUT -s "$SUBNETZ" $REJECT
    for ns in $(ausnahme_nameserver); do
        for proto in udp tcp; do
            einfuegen DOCKER-USER -s "$SUBNETZ" -d "$ns" -p "$proto" --dport 53 -j RETURN
            einfuegen INPUT -s "$SUBNETZ" -d "$ns" -p "$proto" --dport 53 -j ACCEPT
        done
    done
}

del() {
    for ns in $(ausnahme_nameserver); do
        for proto in udp tcp; do
            entfernen DOCKER-USER -s "$SUBNETZ" -d "$ns" -p "$proto" --dport 53 -j RETURN
            entfernen INPUT -s "$SUBNETZ" -d "$ns" -p "$proto" --dport 53 -j ACCEPT
        done
    done
    for ziel in $ZIELE; do
        # shellcheck disable=SC2086
        entfernen DOCKER-USER -s "$SUBNETZ" -d "$ziel" $REJECT
    done
    # shellcheck disable=SC2086
    entfernen INPUT -s "$SUBNETZ" $REJECT
    # Reste, falls sich die Nameserver seit `add` geaendert haben.
    aufraeumen DOCKER-USER
    aufraeumen INPUT
}

[ "$#" -eq 1 ] || usage
case "$1" in
    add) add ;;
    del) del ;;
    zeigen) zeigen ;;
    *) usage ;;
esac
