#!/usr/bin/env bash
# النسخ الاحتياطي. ملف واحد لكل نسخة، فيه قاعدة البيانات والمرفقات معًا، لأن كلًا منهما لا ينفع وحده.
#   loop            نسخة كل يوم، واختبار استرجاع كل أسبوع (يعمل وحده)
#   now             نسخة الآن
#   list            النسخ الموجودة
#   test [name]     يسترجع نسخة في سيرفر مؤقت ويفحصها، بدون لمس بيانات العميل
#   restore <name>  يستبدل البيانات الحالية بالنسخة
#   health          لـ Docker: هل النسخ اليومي سليم؟
set -Eeuo pipefail
umask 077

DB=trade
BACKUPS=/backups
STATE=/state
FILESTORE=/odoo-data/filestore
export PGHOST=db PGPASSFILE=/secrets/pgpass PGCONNECT_TIMEOUT=10
HOUR=${BACKUP_HOUR:-3}
KEEP=${BACKUP_KEEP:-14}

log() { echo "$(date '+%F %T') $*"; }
die() { log "ERROR: $*" >&2; exit 1; }

# داخل بيانات العميل نعمل بالمستخدم العادي odoo. مدير PostgreSQL لإنشاء القواعد وتبديلها فقط،
# حتى لا يستغله كود وُضع داخل القاعدة لو اختُرق البرنامج.
sql() {   # sql <database> <query>
    local user=odoo
    if [ "$1" = postgres ]; then user=postgres; fi
    psql -XAtq -v ON_ERROR_STOP=1 -U "$user" -d "$1" -c "$2"
}

[[ "$HOUR" =~ ^([01]?[0-9]|2[0-3])$ ]] || die "BACKUP_HOUR must be from 0 to 23."
[[ "$KEEP" =~ ^[1-9][0-9]*$ ]] || die "BACKUP_KEEP must be 1 or more."

# ready = مركّب، installing = التركيب لم يكتمل، empty = فارغة. يفشل لو القاعدة لا ترد،
# فاكتبها دائمًا هكذا: state=$(database_state) || ...   وليس داخل [ ] لأنها تخفي الفشل.
database_state() {
    sql "$DB" "select case when to_regclass('public.wholesale_setup_done') is not null then 'ready'
                           when to_regclass('public.res_users') is not null then 'installing'
                           else 'empty' end"
}

# وقت آخر نجاح. قيمة تالفة، أو في المستقبل (ساعة الجهاز كانت خطأ)، تُعتبر "لم يحدث".
read_stamp() {
    local value
    value=$(cat "$STATE/$1" 2>/dev/null) || value=0
    if ! [[ "$value" =~ ^[0-9]+$ ]] || [ "$value" -gt $(($(date +%s) + 300)) ]; then value=0; fi
    echo "$value"
}

# ---------------------------------------------------------------- إنشاء نسخة

create_backup() {   # create_backup <daily|manual|before-restore>
    local name work files_size database_size free status=0
    name="$1-$(date +%Y-%m-%d_%H%M%S).tar"
    work="$BACKUPS/.partial"
    # النسخة الفاشلة لا تبقى: لو امتلأ القرص بسببها يتوقف البرنامج نفسه.
    trap 'rm -rf "${BACKUPS:?}/.partial"' EXIT
    rm -rf "${BACKUPS:?}/.partial"
    mkdir -p "$work/filestore"

    files_size=0
    if [ -d "$FILESTORE/$DB" ]; then files_size=$(du -sb "$FILESTORE/$DB" | cut -f1); fi
    database_size=$(sql "$DB" "select pg_database_size('$DB')")
    free=$(df --output=avail -B1 "$BACKUPS" | tail -1)
    [ "$free" -gt $((files_size + database_size + 1024 ** 3)) ] ||
        die "Not enough free space in BACKUP_DIR: $((free / 1024 ** 2)) MB. Free some space, or lower BACKUP_KEEP."

    # القاعدة أولًا ثم الملفات: أي ملف تذكره القاعدة يكون موجودًا بالفعل.
    pg_dump -U odoo -d "$DB" -Fc -f "$work/db.dump"
    pg_restore --list "$work/db.dump" > /dev/null
    if [ -d "$FILESTORE/$DB" ]; then
        tar -cf "$work/$name" -C "$work" db.dump -C "$FILESTORE" --transform "s,^$DB,filestore," "$DB" || status=$?
    else
        tar -cf "$work/$name" -C "$work" db.dump filestore || status=$?
    fi
    # 1 = ملف تغيّر أثناء القراءة (أودو يعمل)، والاختبار يكشف أي ناقص. أكبر من 1 = فشل حقيقي.
    [ "$status" -le 1 ] || die "Could not write the backup file."

    (cd "$work" && sha256sum "$name" > "$name.sha256")
    sync "$work/$name" "$work/$name.sha256"
    # الاسم النهائي لا يظهر إلا لنسخة كاملة.
    mv "$work/$name.sha256" "$work/$name" "$BACKUPS/"
    log "Backup created: $name ($(du -h "$BACKUPS/$name" | cut -f1))"
}

list_backups() { find "$BACKUPS" -maxdepth 1 -type f -name "${1:-*}-????-??-??_??????.tar" -printf '%f\n' | sort; }

# الأحدث حسب التاريخ في الاسم، أيًا كان نوع النسخة.
latest_backup() { list_backups | sed -E 's/^(.*)-(.{17})\.tar$/\2 &/' | sort | tail -1 | cut -d' ' -f2; }

# نحذف القديم من النسخ اليومية فقط. النسخ اليدوية لا تُحذف وحدها.
prune() {
    local name
    list_backups daily | sort -r | tail -n "+$((KEEP + 1))" | while read -r name; do
        rm -f "${BACKUPS:?}/${name:?}" "${BACKUPS:?}/${name:?}.sha256"
        log "Old backup removed: $name"
    done
}

# ---------------------------------------------------------------- اختبار واسترجاع

check_file() {   # check_file <name>
    [[ "$1" =~ ^[A-Za-z0-9_-]+\.tar$ ]] || die "Write only the file name, for example: daily-2026-01-31_030000.tar"
    [ -f "$BACKUPS/$1" ] || die "Not found: $1. See the names with: docker compose run --rm backup list"
    [ -f "$BACKUPS/$1.sha256" ] || die "Missing file: $1.sha256. Copy it next to the backup. If it is lost, make a new one:
    docker compose run --rm --entrypoint bash backup -c 'cd /backups && sha256sum $1 > $1.sha256'"
    (cd "$BACKUPS" && sha256sum --check --quiet "$1.sha256") || die "$1 is damaged. Use another backup."
}

drop_database() { sql postgres "drop database if exists $1 with (force)" 2>/dev/null; }

load_database() {   # load_database <name> <database>
    drop_database "$2"
    sql postgres "create database $2 owner odoo template template0 encoding 'UTF8' lc_collate 'C'"
    sql postgres "revoke connect, temporary on database $2 from public"
    # أسرع: 4 عمليات معًا (وهذا يحتاج ملفًا كاملًا)، ولا ينتظر كل جدول القرص.
    # التبديل في restore يحفظ بالطريقة العادية، ومعه كل ما كُتب قبله.
    tar -xOf "$BACKUPS/$1" db.dump > /tmp/db.dump
    PGOPTIONS='-c synchronous_commit=off' \
        pg_restore -U odoo --jobs=4 --exit-on-error --no-owner -d "$2" /tmp/db.dump
    rm -f /tmp/db.dump
}

# كل مرفق مسجل في القاعدة يجب أن يكون داخل النسخة.
check_attachments() {   # check_attachments <name> <database>
    local list=/tmp/attachments file lost=0 missing=0
    sql "$2" "select distinct store_fname from ir_attachment where store_fname is not null" > "$list.database"
    tar -tf "$BACKUPS/$1" > "$list.all"
    sed -n 's,^filestore/,,p' "$list.all" | LC_ALL=C sort > "$list.backup"
    LC_ALL=C sort "$list.database" | LC_ALL=C comm -23 - "$list.backup" > "$list.missing"
    while read -r file; do
        # ملف مفقود من البرنامج نفسه ليس عيبًا في النسخة، لكنه يستحق التنبيه.
        if [ -f "$FILESTORE/$DB/$file" ]; then missing=$((missing + 1)); else lost=$((lost + 1)); fi
    done < "$list.missing"
    [ "$lost" = 0 ] || log "WARNING: $lost attachments are missing from the program itself, not only from the backup."
    [ "$missing" = 0 ] || die "$missing attachments are missing from $1."
}

# سيرفر PostgreSQL مؤقت داخل هذا الـ container. لا يلمس قاعدة العميل ولا يبطئها،
# ويثبت أن النسخة تعمل على جهاز جديد. بياناته تُحذف بعد الاختبار، فلا نحتاج fsync.
TEST_SERVER=/tmp/restore-test
start_test_server() {
    stop_test_server
    install -d -o postgres -m 700 "$TEST_SERVER"
    gosu postgres initdb -D "$TEST_SERVER/data" -U postgres --auth=trust --no-sync > /dev/null
    gosu postgres pg_ctl start -w -s -D "$TEST_SERVER/data" -l "$TEST_SERVER/log" \
        -o "-c listen_addresses='' -c unix_socket_directories=$TEST_SERVER -c fsync=off -c full_page_writes=off"
    export PGHOST=$TEST_SERVER
    sql postgres "create role odoo login"
}
stop_test_server() {
    if [ -f "$TEST_SERVER/data/postmaster.pid" ]; then
        gosu postgres pg_ctl stop -s -m immediate -D "$TEST_SERVER/data" || true
    fi
    rm -rf /tmp/restore-test /tmp/db.dump
}

test_backup() {   # test_backup [name]
    local name=${1:-$(latest_backup)} summary size free
    [ -n "$name" ] || die "There are no backups yet."
    check_file "$name"
    # الاختبار يكتب على قرص Docker، وعليه قاعدة العميل نفسها، فلا نملؤه.
    size=$(sql postgres "select pg_database_size('$DB')")
    free=$(df --output=avail -B1 /tmp | tail -1)
    [ "$free" -gt $((2 * size + 1024 ** 3)) ] ||
        die "Not enough free space on the Docker disk for the restore test: $((free / 1024 ** 2)) MB."
    trap stop_test_server EXIT
    start_test_server
    load_database "$name" restore_test
    [ "$(sql restore_test "select count(*) > 0 from res_users where active")" = t ] || die "$name has no users."
    check_attachments "$name" restore_test
    summary=$(sql restore_test "select (select count(*) from res_partner) || ' contacts, ' ||
        (select count(*) from account_move) || ' journal entries, ' ||
        (select count(*) from ir_attachment where store_fname is not null) || ' attachments'")
    log "Restore test passed: $name ($summary)"
}

# psql = فحوصاتنا القصيرة، وليست البرنامج.
check_program_stopped() {
    [ "$(sql postgres "select count(*) from pg_stat_activity
                       where usename = 'odoo' and application_name <> 'psql'")" = 0 ] ||
        die "The program is running. Stop it first: docker compose stop odoo"
}

restore_backup() {   # restore_backup <name>
    local name=${1:-} answer state old=trade_old new="$FILESTORE/$DB.new"
    [ -n "$name" ] || die "Usage: docker compose run --rm restore <backup name>"
    check_file "$name"
    check_program_stopped

    # قاعدة لا نستطيع قراءتها قد تكون تالفة وفيها بيانات، فلا نعتبرها فارغة.
    state=$(database_state) || state=damaged
    if [ "$state" != empty ]; then
        echo "This replaces ALL current data with: $name"
        echo "The current data is saved first in a backup named before-restore-..."
        read -r -p "Type yes to continue: " answer || true
        [ "$answer" = yes ] || die "Cancelled. Nothing changed."
        # أمر منفصل، لأن bash يتجاهل الأخطاء (set -e) في الدوال داخل if.
        # ونقصّ السطور، لأن رسالة خطأ PostgreSQL قد تملأ الشاشة وتخفي السؤال.
        if ! bash "$0" before-restore 2>&1 | cut -c1-300; then
            old="trade_unsaved_$(date +%Y%m%d%H%M%S)"
            echo
            echo "The current data could NOT be saved (damaged, or no free space)."
            echo "If you continue, it stays inside the database server with the name $old."
            read -r -p "Type REPLACE to continue: " answer || true
            [ "$answer" = REPLACE ] || die "Cancelled. Nothing changed."
        fi
    fi

    # نجهّز النسخة كاملة بجانب الحالية، ثم نبدّلهما في لحظة. أي فشل قبل ذلك لا يغيّر شيئًا.
    echo "Restoring. This can take several minutes, do not turn off the computer..."
    trap 'rm -rf "${FILESTORE:?}/trade.new"; drop_database trade_new' EXIT
    load_database "$name" trade_new
    rm -rf "${FILESTORE:?}/trade.new"
    mkdir -p "$new"
    tar -xf "$BACKUPS/$name" -C "$new" --strip-components=1 --same-owner filestore
    chown --reference=/odoo-data "$FILESTORE" "$new"
    sync -f "$new"

    check_program_stopped
    remove_old_data
    psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d postgres > /dev/null <<SQL
select pg_terminate_backend(pid) from pg_stat_activity where datname = '$DB';
begin;
alter database $DB rename to $old;
alter database trade_new rename to $DB;
commit;
SQL
    trap - EXIT
    if [ -d "$FILESTORE/$DB" ]; then mv "$FILESTORE/$DB" "$FILESTORE/$old"; fi
    mv "$new" "$FILESTORE/$DB"
    remove_old_data
    log "Restored: $name"
    echo "Next: docker compose run --rm setup update, then: docker compose up -d"
}

# بيانات محفوظة في before-restore. ما لم نستطع حفظه اسمه trade_unsaved_... ولا يُحذف هنا أبدًا.
remove_old_data() {
    drop_database trade_old
    rm -rf "${FILESTORE:?}/trade_old"
}

# ---------------------------------------------------------------- النسخ اليومي

# آخر موعد نسخ مرّ. نحسب من الظهر لأن ساعة تغيير التوقيت الصيفي قد لا تكون موجودة أصلًا.
last_due_time() {
    local today
    today=$(($(date -d "$(date +%F) 12:00" +%s) - (12 - 10#$HOUR) * 3600))
    if [ "$(date +%s)" -ge "$today" ]; then echo "$today"; else echo $((today - 86400)); fi
}

# هل يجب أن توجد نسخ؟ لا قبل التركيب. وبعد أول نسخة: نعم دائمًا، وأي شيء غريب خطأ وليس "لا شيء لننسخه".
backup_expected() {
    local state
    state=$(database_state) || die "The database does not answer."
    if [ "$(read_stamp last_daily)" = 0 ]; then
        [ "$state" = ready ]
    else
        [ "$state" != empty ] || die "The database is empty, but it had data before."
    fi
}

# أخذنا نسخًا من قبل ولا نرى أيًا منها: القرص الخارجي غير متصل، وDocker أنشأ مكانه مجلدًا فارغًا.
check_backup_disk() {
    [ "$(read_stamp last_daily)" = 0 ] || [ -n "$(list_backups)" ] ||
        die "No backups in BACKUP_DIR. Connect the backup disk, then run: docker compose up -d
    If BACKUP_DIR is a new folder, run this first: docker compose run --rm backup now"
}

# نحذف ونختبر حسب التاريخ في الاسم، فساعة متأخرة تجعلنا نحذف النسخة الجديدة بدل القديمة.
check_clock() {
    local newest
    newest=$(latest_backup | sed -E 's/^.*-(.{10})_.{6}\.tar$/\1/')
    [[ ! "$newest" > "$(date -d tomorrow +%F)" ]] ||
        die "The newest backup is dated $newest, in the future. Correct the computer clock. If the clock is right, move that backup to another folder."
}

daily() {
    check_clock
    prune
    create_backup daily
    date +%s > "$STATE/last_daily"
    prune
    if [ $(($(date +%s) - $(read_stamp last_test))) -ge $((7 * 86400)) ]; then
        rm -f /state/last_test
        bash "$0" weekly-test
        date +%s > "$STATE/last_test"
    fi
}

loop() {
    trap 'exit 0' TERM INT
    log "Daily backup at $HOUR:00, keeping $KEEP."
    while true; do
        # الخروج يجعل Docker يعيد تشغيل هذا الـ container، فيرى القرص لو اتصل (في ويندوز قد يحتاج up -d).
        if ! (check_backup_disk); then sleep 60 & wait $!; exit 1; fi
        if [ "$(read_stamp last_daily)" -lt "$(last_due_time)" ] && ! bash "$0" daily-if-expected; then
            log "ERROR: the daily backup failed. Trying again in 10 minutes." >&2
            sleep 600 & wait $!
        fi
        sleep 60 & wait $!
    done
}

health() {
    backup_expected || exit 0
    check_backup_disk
    [ $(($(date +%s) - $(read_stamp last_daily))) -lt $((26 * 3600)) ] || die "No daily backup in the last 26 hours."
    [ "$(read_stamp last_test)" != 0 ] || die "The last restore test failed, or is still running."
}

one_at_a_time() {
    exec 9> "$STATE/lock"
    flock -n 9 && return
    log "Another backup or test is running. Waiting for it to finish..."
    flock -w 3600 9 || die "Still busy after an hour. See: docker compose logs backup"
}

case "${1:-}" in
    loop) loop ;;
    now)
        one_at_a_time
        (check_backup_disk) || {
            read -r -p "Is this a new backup folder? Type yes to continue: " answer || true
            [ "$answer" = yes ] || die "Cancelled. Connect the backup disk first."
        }
        create_backup manual
        ;;
    list) list_backups | while read -r name; do du -h "$BACKUPS/$name" | sed "s,$BACKUPS/,,"; done ;;
    test) one_at_a_time; test_backup "${2:-}" ;;
    restore) one_at_a_time; restore_backup "${2:-}" ;;
    health) health ;;
    # أوامر داخلية. الاثنان الأخيران يعملان من أمر أخذ القفل بالفعل.
    daily-if-expected) backup_expected || exit 0; one_at_a_time; daily ;;
    weekly-test) test_backup ;;
    before-restore) create_backup before-restore ;;
    *) sed -n '2,8s/^# \{0,1\}//p' "$0" >&2; exit 1 ;;
esac
