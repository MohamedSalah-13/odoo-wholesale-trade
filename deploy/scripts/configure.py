# يعمل داخل "odoo shell" بعد التركيب وبعد كل تحديث، والمتغير env جاهز فيه.
import os
import secrets

settings = env['ir.config_parameter']
url = 'https://' + os.environ['DOMAIN']
admin = env.ref('base.user_admin')

settings.set_param('web.base.url', url)
settings.set_param('web.base.url.freeze', 'True')
# طباعة PDF تفتح ملفات التنسيق من داخل الـ container. البورت 8072 عملية منفصلة:
# لو استخدمنا 8069 وطبع اثنان معًا، ينتظر كل منهما الآخر ويتجمد البرنامج كله.
settings.set_param('report.url', 'http://127.0.0.1:8072')

env.cr.execute("select to_regclass('public.wholesale_setup_done') is null")
first_time = env.cr.fetchone()[0]
password = None
if first_time:
    # افتراضيًا يستطيع أي زائر إنشاء حساب. نجعلها بالدعوة فقط.
    settings.set_param('auth_signup.invitation_scope', 'b2b')
    settings.set_param('auth_password_policy.minlength', '10')
    admin.write({'lang': 'ar_001', 'tz': os.environ['TIMEZONE']})
    # أودو يحمّل الحسابات والضرائب في آخر التركيب. لو انقطع قبلها ثم تكرر، لا يحمّلها وحده.
    if not env.company.chart_template:
        env['account.chart.template'].try_loading(None, env.company)
if first_time or os.environ.get('RESET_ADMIN'):
    letters = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKMNPQRSTUVWXYZ23456789'  # بدون الحروف المتشابهة
    password = ''.join(secrets.choice(letters) for _ in range(16))
    admin.write({'password': password, 'totp_secret': False, 'active': True})
# علامة اكتمال التركيب: جدول وليست إعدادًا، حتى لا يحذفها أحد من شاشة الإعدادات.
if first_time:
    env.cr.execute("create table wholesale_setup_done as select now() as done_at")
env.cr.commit()

if password:
    print('\n'.join([
        '', '=' * 60,
        'Save this password now, it is not shown again.',
        '  Address:  ' + url,
        '  User:     ' + admin.login,
        '  Password: ' + password,
        '=' * 60, '']))
