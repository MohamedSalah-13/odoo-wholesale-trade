#!/usr/bin/env bash
# يعمل قبل كل الخدمات، وتكراره لا يغيّر شيئًا موجودًا.
set -euo pipefail
umask 077

POSTGRES_UID=999   # المستخدم postgres داخل image postgres:16

# كلمتا مرور عشوائيتان: واحدة لمدير القاعدة، وواحدة لأودو. لا يعرفهما أحد ولا تحتاج لكتابتهما.
new_password() { python3 -c 'import secrets; print(secrets.token_hex(24))'; }

for name in admin odoo; do
    file=/secrets/db/${name}_password
    # نكتب في ملف مؤقت ثم ننقله، فلا يبقى ملف ناقص لو انقطعت الكهرباء.
    [ -s "$file" ] || { new_password > "$file.tmp"; mv "$file.tmp" "$file"; }
done

odoo_line="db:5432:*:odoo:$(cat /secrets/db/odoo_password)"
printf 'db:5432:*:postgres:%s\n%s\n' "$(cat /secrets/db/admin_password)" "$odoo_line" > /secrets/db/pgpass
printf '%s\n' "$odoo_line" > /secrets/odoo/pgpass
chown -R "$POSTGRES_UID" /secrets/db
chown -R odoo /secrets/odoo   # أودو لا يرى كلمة مرور المدير

# عند الاسترجاع على جهاز جديد تُنشأ ملفات أودو قبل أن يعمل أودو نفسه، فنحدد صاحب المجلد هنا.
chown odoo:odoo /var/lib/odoo
chmod 750 /var/lib/odoo
