#!/usr/bin/env bash
# start         تشغيل البرنامج
# install       التركيب أول مرة
# update        بعد تحديث الكود، أو تغيير DOMAIN، أو استرجاع نسخة
# reset-admin   كلمة مرور جديدة لحساب المدير، ويوقف التحقق بخطوتين له
set -euo pipefail

sql() { psql -XAtq -v ON_ERROR_STOP=1 -h db -U odoo -d trade -c "$1"; }

# القاعدة الجديدة تبدأ بمستخدم admin وكلمة مرور admin، فلا نشغّل الموقع قبل أن يغيّرها install.
is_set_up() { [ "$(sql "select to_regclass('public.wholesale_setup_done') is not null" 2>/dev/null)" = t ]; }

odoo_once() { odoo --config=/deploy/odoo.conf --no-http --workers=0 --max-cron-threads=0 --stop-after-init "$@"; }

# كل الـ Modules الموجودة في addons. تحديث wholesale_pos لا يحدّث wholesale_trade الذي يعتمد عليه.
project_modules() { (cd /mnt/extra-addons && printf '%s\n' */__manifest__.py | cut -d/ -f1 | paste -sd,); }

configure() { odoo shell --config=/deploy/odoo.conf --no-http --workers=0 --log-level=warn < /deploy/configure.py; }

# أودو يتجاهل اسم الـ Module الخطأ ويكمل، فنتأكد بأنفسنا.
check_modules() {
    local name
    for name in ${MODULES//,/ }; do
        if [ "$(sql "select state from ir_module_module where name = '$name'")" != installed ]; then
            echo "ERROR: module '$name' is not installed. Check MODULES in .env and the messages above." >&2
            exit 1
        fi
    done
}

[[ "$MODULES" =~ ^[a-z0-9_]+(,[a-z0-9_]+)*$ ]] || { echo "ERROR: MODULES in .env must look like: wholesale_pos" >&2; exit 1; }

# التحديث الفوري والطباعة يحتاجان عملية منفصلة، ولا تعمل مع 0.
[[ "$WORKERS" =~ ^[1-9][0-9]*$ ]] || { echo "ERROR: WORKERS in .env must be 1 or more" >&2; exit 1; }

case "${1:-start}" in
    start)
        until is_set_up; do
            echo "Not ready yet: waiting for the database, or for 'docker compose run --rm setup'."
            sleep 10
        done
        exec odoo --config=/deploy/odoo.conf --workers="$WORKERS"
        ;;
    install)
        if is_set_up; then
            echo "Already installed. To apply new code use: docker compose run --rm setup update" >&2
            exit 1
        fi
        echo "Installing $MODULES. This takes a few minutes..."
        odoo_once -i "$MODULES,auth_password_policy" --load-language=ar_001
        check_modules
        configure
        ;;
    update)
        is_set_up || { echo "ERROR: not installed yet. Run: docker compose run --rm setup" >&2; exit 1; }
        odoo_once -u "$(project_modules)"
        check_modules
        configure
        echo "Update finished. Start the program with: docker compose up -d --force-recreate"
        ;;
    reset-admin)
        is_set_up || { echo "ERROR: not installed yet. Run: docker compose run --rm setup" >&2; exit 1; }
        RESET_ADMIN=1 configure
        ;;
    *)
        echo "Usage: start | install | update | reset-admin" >&2
        exit 1
        ;;
esac
