#!/usr/bin/env bash
# start         تشغيل البرنامج
# install       التركيب أول مرة
# update        بعد تحديث الكود، أو تغيير DOMAIN، أو استرجاع نسخة
# reset-admin   كلمة مرور جديدة لحساب المدير، ويوقف التحقق بخطوتين له
set -euo pipefail

sql() { psql -XAtq -v ON_ERROR_STOP=1 -h db -U odoo -d trade -c "$1"; }

# القاعدة الجديدة تبدأ بمستخدم admin وكلمة مرور admin، فلا نشغّل الموقع قبل أن يغيّرها install.
is_set_up() { [ "$(sql "select to_regclass('public.wholesale_setup_done') is not null" 2>/dev/null)" = t ]; }

# قاعدة من إصدار أودو أقدم لا تتحول بأمر update، والمحاولة تتلفها. قد تصل هنا باسترجاع نسخة قديمة.
check_version() {
    local program database
    program=$(python3 -c 'from odoo import release; print(release.series)')
    database=$(sql "select latest_version from ir_module_module where name = 'base'")
    [[ "$database" == "$program".* ]] || {
        echo "ERROR: these data belong to Odoo ${database%.*.*}, and this program is Odoo $program. Nothing was changed." >&2
        echo "Use the program version that these data came from." >&2
        exit 1
    }
}

odoo_once() { odoo --config=/deploy/odoo.conf --no-http --workers=0 --max-cron-threads=0 --stop-after-init "$@"; }

# كل الـ Modules الموجودة في addons. تحديث wholesale_pos لا يحدّث wholesale_trade الذي يعتمد عليه.
project_modules() { (cd /mnt/extra-addons && printf '%s\n' */__manifest__.py | cut -d/ -f1 | paste -sd,); }

configure() { odoo shell --config=/deploy/odoo.conf --no-http --workers=0 --log-level=warn < /deploy/configure.py; }

# قبل الحسابات: أودو يختار الضرائب والعملة وهو يركّب الحسابات. بدون هذا يختار الأمريكية (ضريبة 15%)،
# وتغيير الدولة بعدها من شاشة الشركة لا يغيّرها.
set_country() {
    odoo shell --config=/deploy/odoo.conf --no-http --workers=0 --log-level=warn <<'PYTHON'
import os
country = env['res.country'].search([('code', '=', os.environ['COUNTRY'])])
if country and not env['ir.module.module'].search([('name', '=', 'account'), ('state', '=', 'installed')]):
    country.currency_id.active = True
    env.company.write({'country_id': country.id, 'currency_id': country.currency_id.id})
    env.cr.commit()
PYTHON
    [ "$(sql "select code from res_country where code = '$COUNTRY'")" = "$COUNTRY" ] ||
        { echo "ERROR: unknown COUNTRY in .env: $COUNTRY. Egypt is EG, Saudi Arabia is SA." >&2; exit 1; }
}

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

[[ "$COUNTRY" =~ ^[A-Z]{2}$ ]] || { echo "ERROR: COUNTRY in .env must be two capital letters, like EG" >&2; exit 1; }

# التحديث الفوري يحتاج عملية منفصلة لا تعمل مع 0، وأودو 20 يرفض طباعة PDF مع 1.
[[ "$WORKERS" =~ ^([2-9]|[1-9][0-9]+)$ ]] || { echo "ERROR: WORKERS in .env must be 2 or more" >&2; exit 1; }

case "${1:-start}" in
    start)
        until is_set_up; do
            echo "Not ready yet: waiting for the database, or for 'docker compose run --rm setup'."
            sleep 10
        done
        check_version
        exec odoo --config=/deploy/odoo.conf --workers="$WORKERS"
        ;;
    install)
        if is_set_up; then
            echo "Already installed. To apply new code use: docker compose run --rm setup update" >&2
            exit 1
        fi
        echo "Installing $MODULES. This takes a few minutes..."
        odoo_once -i base --load-language=ar_001
        set_country
        odoo_once -i "$MODULES,auth_password_policy" --load-language=ar_001
        check_modules
        configure
        ;;
    update)
        is_set_up || { echo "ERROR: not installed yet. Run: docker compose run --rm setup" >&2; exit 1; }
        check_version
        odoo_once -u "$(project_modules)"
        check_modules
        configure
        echo "Update finished. Start the program with: docker compose up -d --force-recreate"
        ;;
    reset-admin)
        is_set_up || { echo "ERROR: not installed yet. Run: docker compose run --rm setup" >&2; exit 1; }
        check_version
        RESET_ADMIN=1 configure
        ;;
    *)
        echo "Usage: start | install | update | reset-admin" >&2
        exit 1
        ;;
esac
