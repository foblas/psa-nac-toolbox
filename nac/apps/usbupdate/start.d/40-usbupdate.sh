#!/bin/sh
# USB updates: started at every boot by /Data/mnt-wt/custom/start.sh.
# Installs, updates and removes NAC apps from a USB stick (see
# docs/development/USB_UPDATE_PLAN.md). Every 5 s it looks at the sticks
# the NAC has mounted under /media for
#   nac-update-<app>-<version>.tar.gz   install or update that app
#   nac-release-<version>.tar.gz        update the installed apps as a release
#   nac-remove-<app>.txt                remove that app
#   nac-remove-all.txt                  remove every app but this updater
# and writes what it did to nac-update-result.txt on the stick (and to
# /Data/mnt-wt/custom/update.log). A stick is handled once per plug-in, also
# when it is plugged in again before the next round.
# NAC UART Manager submits the same packages through an inbox under CUSTOM.
#
#   40-usbupdate.sh             the loop
#   40-usbupdate.sh --once      one round, then exit
#   40-usbupdate.sh --selftest  check this script can work here (exit 0 = yes)
#
# Installed by nac-uart-manager from
# nac/apps/usbupdate/start.d/40-usbupdate.sh.
# Written for the NAC's BusyBox 1.21.1 sh. Must keep LF line endings.

MEDIA=${MEDIA:-/media}
CUSTOM=${CUSTOM:-/Data/mnt-wt/custom}
STATE=${STATE:-/tmp}
LOGDIR=${LOGDIR:-/tmp/nac-custom}
INTERVAL=${INTERVAL:-5}
SETTLE=${SETTLE:-2}          # seconds to wait after a stick appears
MOUNTINFO=${MOUNTINFO:-/proc/self/mountinfo}
SYSBLOCK=${SYSBLOCK:-/sys/class/block}

APPS=$CUSTOM/apps
WORK=$CUSTOM/.update
SELF=$CUSTOM/start.d/40-usbupdate.sh
LOG=$CUSTOM/update.log
HANDLED=$STATE/nac-usbupdate.handled
RES=$STATE/nac-usbupdate.result
PIDFILE=$STATE/nac-usbupdate.pid
MANAGER_PIDFILE=$STATE/nac-usbupdate-manager.pid
# "-release2": takes a release's apps from the archive. An older updater
# (the -release.pid) only knew a fixed list, so the manager sets it up first.
RELEASE_PIDFILE=$STATE/nac-usbupdate-release2.pid
INBOX=$CUSTOM/.update-inbox
# Held while a drive is written to; nac-appserver takes it too, to copy the logs
# to a drive (nac/apps/appserver/src/logcopy.h). A link to "pid-<pid>".
DRIVE_LOCK=$STATE/nac-usbdrive.lock
RESULT_NAME=nac-update-result.txt
ME=usbupdate

# --- small helpers -----------------------------------------------------------

say() {                      # one line of the result
    echo "$*"
    echo "$*" >> "$RES"
}

firstline() {                # first line of a file, without a CR
    head -n 1 "$1" 2>/dev/null | tr -d '\r'
}

valid_name() {
    case $1 in ""|-*|*[!a-z0-9-]*|all) return 1 ;; esac
    return 0
}

valid_version() {
    case $1 in ""|*[!0-9]*) return 1 ;; esac
    return 0
}

# stick_id DIR: what tells this plug-in of the stick from the next one: the
# mount's ID and the USB device number, which both change on every plug-in
# (the folder doesn't: it is /media/<UUID> each time). Empty if not mounted.
stick_id() {
    local id parent mm root mnt rest dev p i
    [ -r "$MOUNTINFO" ] || return 0
    while read -r id parent mm root mnt rest; do
        [ "$mnt" = "$1" ] || continue
        dev=${rest##* - }
        set -- $dev
        dev=${2##*/}
        p=$SYSBLOCK/$dev
        i=0
        while [ $i -lt 12 ] && [ -e "$p" ] && [ ! -f "$p/devnum" ]; do
            p=$p/..
            i=$((i + 1))
        done
        echo "$id $(cat "$p/devnum" 2>/dev/null)"
        return 0
    done < "$MOUNTINFO"
}

drive_lock() {               # take DRIVE_LOCK; fails while another program has it
    local pid
    ln -s "pid-$$" "$DRIVE_LOCK" 2>/dev/null && return 0
    pid=$(readlink "$DRIVE_LOCK" 2>/dev/null)
    pid=${pid#pid-}
    # left by a program that was stopped, or from before this one was restarted
    if [ -n "$pid" ] && [ "$pid" != $$ ] &&
        grep -q -e usbupdate -e appserver "/proc/$pid/cmdline" 2>/dev/null; then
        return 1
    fi
    rm -f "$DRIVE_LOCK"
    ln -s "pid-$$" "$DRIVE_LOCK" 2>/dev/null
}

drive_unlock() {
    [ "$(readlink "$DRIVE_LOCK" 2>/dev/null)" = "pid-$$" ] && rm -f "$DRIVE_LOCK"
}

has_line() {                 # has_line LINE FILE
    local l
    [ -f "$2" ] || return 1
    while IFS= read -r l; do
        [ "$l" = "$1" ] && return 0
    done < "$2"
    return 1
}

owner_of() {                 # owner_of PATH APP: another app that has PATH
    local d a
    for d in "$APPS"/*; do
        [ -d "$d" ] || continue
        a=${d##*/}
        [ "$a" = "$2" ] && continue
        if has_line "$1" "$d/FILES"; then
            echo "$a"
            return 0
        fi
    done
    return 1
}

# --- services ----------------------------------------------------------------

# Stop every process whose program is one of the bin/ files listed in the
# files given (paths relative to CUSTOM), as the kernel names it in
# /proc/<pid>/exe (with " (deleted)" once the file was replaced).
stop_programs() {
    local progs f rel pids p exe i alive x
    progs=
    for f in "$@"; do
        [ -f "$f" ] || continue
        while IFS= read -r rel; do
            case $rel in bin/*) progs="$progs
$CUSTOM/$rel" ;; esac
        done < "$f"
    done
    [ -n "$progs" ] || return 0
    pids=
    for p in /proc/[0-9]*; do
        exe=$(readlink "$p/exe" 2>/dev/null) || continue
        exe=${exe% (deleted)}
        case "$progs
" in *"
$exe
"*) pids="$pids ${p#/proc/}" ;; esac
    done
    [ -n "$pids" ] || return 0
    echo "stopping$pids"
    kill $pids 2>/dev/null
    i=0
    while [ $i -lt 10 ]; do
        alive=
        for x in $pids; do
            kill -0 "$x" 2>/dev/null && alive="$alive $x"
        done
        [ -n "$alive" ] || return 0
        sleep 0.5
        i=$((i + 1))
    done
    kill -9 $alive 2>/dev/null
    return 0
}

# Start an app's start.d scripts, detached (a subshell that exits at once,
# so they don't stay children of this loop), logged like start.sh does.
start_services() {           # start_services FILES [release]
    local rel n
    mkdir -p "$LOGDIR"
    while IFS= read -r rel; do
        case $rel in
        start.d/*.sh)
            n=${rel##*/}
            n=${n%.sh}
            case "$2/$rel" in
            release/start.d/65-aanav.sh|release/start.d/66-aawifi.sh)
                # The wireless setup needs Android Auto's hook to be loaded first.
                sh "$CUSTOM/$rel" > "$LOGDIR/$n.log" 2>&1 < /dev/null ;;
            *) ( sh "$CUSTOM/$rel" > "$LOGDIR/$n.log" 2>&1 < /dev/null & ) ;;
            esac
            echo "started $rel"
            ;;
        esac
    done < "$1"
}

# --- removing ------------------------------------------------------------------

remove_app() {
    local app note rel
    app=$1
    if [ "$app" = "$ME" ]; then
        say "$app: the USB updater can't remove itself"
        return
    fi
    if [ ! -d "$APPS/$app" ]; then
        say "$app: isn't installed"
        return
    fi
    stop_programs "$APPS/$app/FILES"
    note=
    if [ -f "$APPS/$app/remove.sh" ]; then
        ( cd "$APPS/$app" && CUSTOM=$CUSTOM APP=$app sh ./remove.sh ) >> "$LOG" 2>&1 \
            || note=" (its remove.sh failed)"
    fi
    if [ -f "$APPS/$app/FILES" ]; then
        while IFS= read -r rel; do
            case $rel in
            ""|etc/*) ;;     # settings are kept
            *) rm -f "$CUSTOM/$rel" "$CUSTOM/$rel.old" ;;
            esac
        done < "$APPS/$app/FILES"
    fi
    rmdir "$CUSTOM/share/$app" 2>/dev/null
    rm -rf "$APPS/$app"
    sync
    say "$app: removed$note"
}

remove_all() {
    local d n
    n=0
    for d in "$APPS"/*; do
        [ -d "$d" ] || continue
        [ "${d##*/}" = "$ME" ] && continue
        remove_app "${d##*/}"
        n=$((n + 1))
    done
    [ $n -gt 0 ] || say "all: no apps to remove"
}

# --- unpacking -------------------------------------------------------------------

# Only these paths may be in a package.
allowed_path() {
    case $1 in
    APP|VERSION|install.sh|remove.sh) return 0 ;;
    bin|bin/|start.d|start.d/|etc|etc/|share|share/) return 0 ;;
    */../*|../*|*/..|..) return 1 ;;
    bin/?*|start.d/?*|etc/?*|share/?*) return 0 ;;
    esac
    return 1
}

# unpack FILE N: check and unpack a package into WORK/N; prints "N APP NAME"
# to WORK/pkgs. Any problem is reported and the package skipped.
unpack() {
    local f i base p app ver
    f=$1
    i=$2
    base=${f##*/}
    if ! gzip -t "$f" 2>/dev/null || ! gzip -dc "$f" 2>/dev/null | tar -tf - > "$WORK/$i.list" 2>/dev/null; then
        say "$base: the file is damaged, copy it again"
        return
    fi
    while IFS= read -r p; do
        p=${p#./}
        [ -z "$p" ] && continue
        if ! allowed_path "$p"; then
            say "$base: not a NAC update file ($p)"
            return
        fi
    done < "$WORK/$i.list"
    if [ "$3" = release ] && { ! gzip -dc "$f" 2>/dev/null | tar -tvf - > "$WORK/$i.types" 2>/dev/null ||
        grep -qv '^[-d]' "$WORK/$i.types"; }; then
        say "$base: invalid file type in release package"
        return
    fi
    mkdir -p "$WORK/$i"
    if ! gzip -dc "$f" 2>/dev/null | tar -xf - -C "$WORK/$i" 2>/dev/null; then
        say "$base: the file is damaged, copy it again"
        return
    fi
    app=$(firstline "$WORK/$i/APP")
    ver=$(firstline "$WORK/$i/VERSION")
    if ! valid_name "$app" || ! valid_version "$ver"; then
        say "$base: not a NAC update file (APP or VERSION)"
        return
    fi
    if [ "$app" = "$ME" ] && [ ! -f "$WORK/$i/start.d/40-usbupdate.sh" ]; then
        say "$base: not a NAC update file (no updater in it)"
        return
    fi
    echo "$i $app $base" >> "$WORK/pkgs"
}

# release_apps VERSION: the apps of a release, from its file list
# (WORK/release.list), sorted; nothing if a name isn't an app's or the updater
# isn't among them. The list is the archive's own, not one written here, so an
# app added later doesn't make an older updater refuse the release.
release_apps() {
    local p app apps
    apps=
    while IFS= read -r p; do
        case $p in
        RELEASE) continue ;;
        nac-update-?*-"$1".tar.gz) app=${p#nac-update-}; app=${app%-"$1".tar.gz} ;;
        *) return ;;
        esac
        valid_name "$app" || return
        apps="$apps $app"
    done < "$WORK/release.list"
    case " $apps " in *" $ME "*) ;; *) return ;; esac
    for app in $apps; do echo "$app"; done | sort -u
}

# A release contains one package per bundled app, all stamped with its version.
# Validate the whole bundle before any of its packages can be installed. Every
# app in it is installed: one new to this NAC comes with its settings file,
# which has it switched off until the NAC settings page switches it on.
unpack_release() {           # unpack_release ARCHIVE
    local f base ver app apps names i pkg
    f=$1
    base=${f##*/}
    ver=${base#nac-release-}
    ver=${ver%.tar.gz}
    apps=
    names=
    if valid_version "$ver" && gzip -t "$f" 2>/dev/null &&
        gzip -dc "$f" 2>/dev/null | tar -tf - > "$WORK/release.list" 2>/dev/null; then
        apps=$(release_apps "$ver")
        names=$(for app in $apps; do printf 'nac-update-%s-%s.tar.gz\n' "$app" "$ver"; done)
    fi
    if [ -z "$apps" ] ||
        [ "$(sort "$WORK/release.list")" != "$(printf 'RELEASE\n%s\n' "$names" | sort)" ] ||
        ! gzip -dc "$f" 2>/dev/null | tar -tvf - > "$WORK/release.types" 2>/dev/null ||
        grep -qv '^-' "$WORK/release.types"; then
        say "$base: invalid NAC release archive"
        return 1
    fi
    if ! mkdir "$WORK/release" ||
        ! gzip -dc "$f" 2>/dev/null | tar -xf - -C "$WORK/release" 2>/dev/null ||
        [ "$(firstline "$WORK/release/RELEASE")" != "$ver" ]; then
        say "$base: invalid NAC release version or contents"
        return 1
    fi
    i=0
    for app in $apps; do
        i=$((i + 1))
        pkg=nac-update-$app-$ver.tar.gz
        unpack "$WORK/release/$pkg" "$i" release
        if ! has_line "$i $app $pkg" "$WORK/pkgs" || [ "$(firstline "$WORK/$i/VERSION")" != "$ver" ]; then
            say "$base: invalid package $pkg"
            return 1
        fi
    done
    say "NAC release $ver"
}

# --- installing --------------------------------------------------------------------

install_pkg() {              # install_pkg DIR APP NAME [release]
    local dir app base ver rec old new d rel o dest ok
    dir=$1
    app=$2
    base=$3
    ver=$(firstline "$dir/VERSION")
    rec=$APPS/$app
    old=$(firstline "$rec/VERSION")
    if [ "$old" = "$ver" ]; then
        say "$app: $ver is already installed"
        return 1
    fi

    new=$WORK/$app.files
    : > "$new"
    for d in bin start.d etc share; do
        [ -d "$dir/$d" ] && ( cd "$dir" && find "$d" -type f )
    done | sort > "$new"

    while IFS= read -r rel; do
        o=$(owner_of "$rel" "$app")
        if [ -n "$o" ]; then
            say "$app: $rel belongs to $o, not installed"
            return 1
        fi
    done < "$new"

    if [ "$app" = "$ME" ]; then
        if ! sh -n "$dir/start.d/40-usbupdate.sh" 2>/dev/null; then
            say "$app: the new updater is damaged, not installed"
            return 1
        fi
        rm -rf "$WORK/$ME.rec"
        [ -d "$rec" ] && cp -r "$rec" "$WORK/$ME.rec"
    else
        stop_programs "$new" "$rec/FILES"
    fi

    # the files: a rename each, the replaced file kept as .old; settings
    # only where there are none
    while IFS= read -r rel; do
        dest=$CUSTOM/$rel
        mkdir -p "${dest%/*}"
        case $rel in
        etc/*)
            [ -e "$dest" ] || mv -f "$dir/$rel" "$dest"
            ;;
        *)
            [ -e "$dest" ] && mv -f "$dest" "$dest.old"
            mv -f "$dir/$rel" "$dest"
            case $rel in
            share/*) chmod 644 "$dest" ;;    # data, e.g. a settings description
            *) chmod 755 "$dest" ;;
            esac
            ;;
        esac
    done < "$new"

    # files the installed version had and this one hasn't
    if [ -f "$rec/FILES" ]; then
        while IFS= read -r rel; do
            case $rel in ""|etc/*) continue ;; esac
            has_line "$rel" "$new" || rm -f "$CUSTOM/$rel" "$CUSTOM/$rel.old"
        done < "$rec/FILES"
    fi

    ok=1
    if [ -f "$dir/install.sh" ]; then
        ( cd "$dir" && CUSTOM=$CUSTOM APP=$app VERSION=$ver sh ./install.sh ) >> "$LOG" 2>&1 || ok=
    fi

    # the record, the version last
    mkdir -p "$rec"
    cp "$new" "$rec/FILES.new" && mv -f "$rec/FILES.new" "$rec/FILES"
    if [ -f "$dir/remove.sh" ]; then
        cp "$dir/remove.sh" "$rec/remove.sh"
    else
        rm -f "$rec/remove.sh"
    fi
    if [ -n "$ok" ]; then
        echo "$ver" > "$rec/VERSION.new" && mv -f "$rec/VERSION.new" "$rec/VERSION"
    else
        rm -f "$rec/VERSION"
    fi
    sync

    if [ "$app" != "$ME" ] && [ "$4" != release ]; then
        start_services "$new"
    fi
    if [ -z "$ok" ]; then
        say "$app: install.sh failed, plug the stick in again to retry"
        return 1
    fi
    # the updater's own line comes after its self-test (handle_stick)
    [ "$app" = "$ME" ] && return 0
    say "$app: installed $ver${old:+ (was $old)}"
    return 0
}

# The updater's own package, installed: check the new script, put the old
# one back if it fails.
check_new_self() {          # check_new_self OLDVERSION
    local old=$1
    if CUSTOM=$CUSTOM STATE=$STATE sh "$SELF" --selftest >> "$LOG" 2>&1; then
        return 0
    fi
    mv -f "$SELF.old" "$SELF"
    rm -rf "$APPS/$ME"
    [ -d "$WORK/$ME.rec" ] && cp -r "$WORK/$ME.rec" "$APPS/$ME"
    sync
    say "$ME: the new updater failed its self-test, kept ${old:-the old one}"
    return 1
}

# --- one stick -----------------------------------------------------------------------

write_result() {             # write_result SOURCE [manager]
    cat "$RES" >> "$LOG"
    echo >> "$LOG"
    if [ "$2" = manager ]; then
        # Publish only a complete result, even if STATE is on a different filesystem.
        cp "$RES" "$1/$RESULT_NAME.tmp" && mv -f "$1/$RESULT_NAME.tmp" "$1/$RESULT_NAME"
        return
    fi
    rw=
    mount -o remount,rw "$1" 2>/dev/null && rw=1
    if cp "$RES" "$1/$RESULT_NAME" 2>/dev/null; then
        echo "result written to $1"
    else
        echo "couldn't write the result to $1"
    fi
    sync
    [ -n "$rw" ] && mount -o remount,ro "$1" 2>/dev/null
}

collect_packages() {         # collect_packages DIR [manager]
    local stick f release n i
    stick=$1
    release=
    for f in "$stick"/nac-release-*.tar.gz; do
        [ -f "$f" ] || continue
        if [ -n "$release" ]; then
            say "Copy one NAC release archive per stick"
            return 1
        fi
        release=$f
    done
    if [ -n "$release" ]; then
        for f in "$stick"/nac-update-*.tar.gz "$stick"/nac-remove-*.txt; do
            [ -f "$f" ] || continue
            say "Use the NAC release archive by itself, without individual updates or removal files"
            return 1
        done
        unpack_release "$release" || return 1
        : > "$WORK/release.start"
        return
    fi

    for f in "$stick"/nac-remove-*.txt; do
        [ "$2" = manager ] && break
        [ -f "$f" ] || continue
        n=${f##*/}
        n=${n#nac-remove-}
        n=${n%.txt}
        if [ "$n" = all ]; then
            remove_all
        elif valid_name "$n"; then
            remove_app "$n"
        else
            say "${f##*/}: not a NAC remove file"
        fi
    done

    i=0
    for f in "$stick"/nac-update-*.tar.gz; do
        [ -f "$f" ] || continue
        i=$((i + 1))
        unpack "$f" $i
    done
    return 0
}

handle_source() {            # handle_source DIR [manager]
    local stick source i app base j a b self newself old_self mode
    stick=$1
    source=$2
    : > "$RES"
    if [ "$source" = manager ]; then
        say "NAC manager package update, $(date '+%Y-%m-%d %H:%M:%S')"
    else
        echo "$stick|$(stick_id "$stick")" >> "$HANDLED"
        say "NAC USB update, $(date '+%Y-%m-%d %H:%M:%S')"
    fi
    rm -rf "$WORK"
    mkdir -p "$WORK" "$APPS"
    : > "$WORK/pkgs"
    collect_packages "$stick" "$source" || : > "$WORK/pkgs"
    mode=
    [ -f "$WORK/release.start" ] && mode=release

    # one package per app; the updater's own last
    self=
    while read -r i app base; do
        n=0
        while read -r j a b; do
            [ "$a" = "$app" ] && n=$((n + 1))
        done < "$WORK/pkgs"
        if [ $n -gt 1 ]; then
            say "$base: two files for $app on the stick, neither installed"
        elif [ "$app" = "$ME" ]; then
            self="$i $base"
        elif install_pkg "$WORK/$i" "$app" "$base" "$mode" && [ "$mode" = release ]; then
            cat "$APPS/$app/FILES" >> "$WORK/release.start"
            if [ "$app" = aawifi ] && [ -f "$CUSTOM/start.d/65-aanav.sh" ]; then
                echo start.d/65-aanav.sh >> "$WORK/release.start"
            fi
        fi
    done < "$WORK/pkgs"
    if [ "$mode" = release ]; then
        sort -u "$WORK/release.start" > "$WORK/release.services"
        start_services "$WORK/release.services" release
    fi

    newself=
    if [ -n "$self" ]; then
        set -- $self
        old_self=$(firstline "$APPS/$ME/VERSION")
        if install_pkg "$WORK/$1" "$ME" "$2"; then
            if check_new_self "$old_self"; then
                newself=1
                say "$ME: installed $(firstline "$WORK/$1/VERSION")${old_self:+ (was $old_self)}"
            fi
        fi
    fi

    write_result "$stick" "$source"
    rm -rf "$WORK"
    rm -f "$RES"
    if [ -n "$newself" ]; then
        echo "running the new updater"
        drive_unlock
        rm -f "$MANAGER_PIDFILE" "$RELEASE_PIDFILE"
        exec sh "$SELF" $MODE
    fi
}

round() {
    local d f found line id
    # forget sticks that were unplugged, or unplugged and plugged in again
    # (the same folder, a new mount); a line without "|" is from an older
    # updater that handed over to this one: that stick counts as this mount
    if [ -f "$HANDLED" ]; then
        : > "$HANDLED.new"
        while IFS= read -r line; do
            d=${line%%|*}
            [ -d "$d" ] || continue
            id=$(stick_id "$d")
            case $line in
            *"|"*) [ "$line" = "$d|$id" ] || continue ;;
            esac
            echo "$d|$id" >> "$HANDLED.new"
        done < "$HANDLED"
        mv -f "$HANDLED.new" "$HANDLED"
    fi
    for d in "$MEDIA"/*; do
        [ -d "$d" ] || continue
        has_line "$d|$(stick_id "$d")" "$HANDLED" && continue
        found=
        for f in "$d"/nac-update-*.tar.gz "$d"/nac-release-*.tar.gz "$d"/nac-remove-*.txt; do
            [ -f "$f" ] && found=1
        done
        [ -n "$found" ] || continue
        echo "stick $d"
        sleep "$SETTLE"
        # the logs are being copied to a drive: next round
        if ! drive_lock; then
            echo "a drive is in use, waiting"
            continue
        fi
        [ -d "$d" ] && handle_source "$d"
        drive_unlock
    done
    for d in "$INBOX"/job-*; do
        [ -d "$d" ] && [ ! -f "$d/.started" ] || continue
        drive_lock || continue   # it may restart nac-appserver, which is copying
        : > "$d/.started" || { drive_unlock; continue; }
        handle_source "$d" manager
        drive_unlock
    done
}

selftest() {
    for t in sh tar gzip readlink ln find sort head tr mv cp rm mkdir chmod kill sleep mount sync date; do
        if ! which "$t" > /dev/null 2>&1; then
            echo "selftest: $t missing"
            return 1
        fi
    done
    if ! touch "$CUSTOM/.selftest" 2>/dev/null; then
        echo "selftest: can't write to $CUSTOM"
        return 1
    fi
    rm -f "$CUSTOM/.selftest"
    if [ -d "$APPS" ] && [ ! -r "$APPS" ]; then
        echo "selftest: can't read $APPS"
        return 1
    fi
    echo "selftest: ok"
    return 0
}

# --- main ----------------------------------------------------------------------------

MODE=
case $1 in
--selftest) selftest; exit $? ;;
--once) MODE=--once ;;
esac

mkdir -p "$STATE"
p=$(cat "$PIDFILE" 2>/dev/null)
if [ -n "$p" ] && [ "$p" != $$ ] && grep -q 40-usbupdate "/proc/$p/cmdline" 2>/dev/null; then
    echo "already running ($p)"
    exit 0
fi
echo $$ > "$PIDFILE"

if [ -n "$MODE" ]; then
    round
    exit 0
fi
echo $$ > "$MANAGER_PIDFILE"
echo $$ > "$RELEASE_PIDFILE"
while :; do
    round
    sleep "$INTERVAL"
done
