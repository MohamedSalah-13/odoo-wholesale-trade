#!/usr/bin/env python3
"""اختبار نسخة العميل: يركّبها من الصفر بأوامر README.md، ثم يجرّب ما يعد به الدليل.

    python deploy/test.py            القصص الثلاث، واحدة بعد الأخرى
    python deploy/test.py new        عميل جديد: التركيب والحماية والنسخ اليومي، ثم جهاز جديد بدل التالف
    python deploy/test.py existing   عميل على الكود السابق: التحديث، وكلمة مرور المدير، والاسترجاع
    python deploy/test.py trade      عميل اشترى التجارة وحدها: كهرباء تنقطع أثناء التركيب، ثم كاشير بعد فترة

لا يلمس أي نسخة تعمل على الجهاز: له مجلد مؤقت واسم مشروع وبورتات خاصة به، ويحذف كل ما أنشأه في النهاية.
لا يحتاج إلا Docker وPython وgit.
"""
import argparse
import ast
import base64
import http.client
import io
import json
import os
import re
import shlex
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPOSITORY = Path(__file__).resolve().parent.parent
CODE = ['addons', 'deploy', 'odoo-image.yml']

# الفرق الوحيد عن نسخة العميل: بورتات لا يستخدمها أحد، وقاعدة لا تنتظر القرص لأن بياناتها تُحذف بعد دقائق.
OVERRIDE = """
services:
  caddy:
    ports: !override ["127.0.0.1:{http}:80", "127.0.0.1:{https}:443"]
  db:
    command: postgres -c fsync=off -c synchronous_commit=off -c full_page_writes=off
"""

started = time.time()
broken = []


class Stop(Exception):
    """خطأ لا معنى لإكمال القصة بعده."""


def step(title):
    minutes, seconds = divmod(int(time.time() - started), 60)
    print(f'\n[{minutes:02}:{seconds:02}] {title}', flush=True)


def check(promise, kept):
    """لا نقف عند أول وعد مكسور، لنرى الباقي في نفس المرة."""
    print(f"  {'ok    ' if kept else 'BROKEN'} {promise}", flush=True)
    if not kept:
        broken.append(promise)


def git(*command):
    return subprocess.run(['git', *command], cwd=REPOSITORY, check=True, stdout=subprocess.PIPE).stdout


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


class Client:
    """جهاز عميل: مجلد فيه الكود وملف .env، وقرص للنسخ، ومشروع Docker باسم خاص."""

    def __init__(self, name):
        self.project = f'wholesale-test-{name}'
        self.folder = Path(tempfile.mkdtemp(prefix=f'{self.project}-'))
        self.deploy = self.folder / 'deploy'
        self.disk = self.folder / 'backup-disk'
        self.disk.mkdir()
        self.certificate = self.deploy / 'shop-certificate.crt'
        self.http, self.https = free_port(), free_port()
        self.domain = '127.0.0.1'   # رقم IP، مثل جهاز داخل المحل
        self.password = None

    # -------------------------------------------------------------- الملفات

    def put_code(self, commit=None):
        """يضع كود المشروع فوق ما في مجلد العميل: الملفات الحالية، أو كما كانت في commit سابق."""
        if commit:
            with tarfile.open(fileobj=io.BytesIO(git('archive', commit, *CODE))) as archive:
                archive.extractall(self.folder, filter='data')
        else:
            for name in git('ls-files', '-co', '--exclude-standard', *CODE).decode().splitlines():
                if (REPOSITORY / name).exists():
                    target = self.folder / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.unlink(missing_ok=True)
                    shutil.copy(REPOSITORY / name, target)
        (self.deploy / 'docker-compose.override.yml').write_text(OVERRIDE.format(http=self.http, https=self.https))

    def get_ready(self, commit=None):
        """الكود، ثم الخطوة 1 في الدليل: ننسخ .env.example، ونعدّل العنوان ومكان النسخ."""
        self.put_code(commit)
        shutil.copy(self.deploy / '.env.example', self.deploy / '.env')
        # الساعة بعيدة عن الآن، فلا يأتي موعد نسخة جديدة أثناء الاختبار.
        far_hour = (time.gmtime().tm_hour + 14) % 24
        self.change_env(DOMAIN=self.domain, BACKUP_DIR=self.disk.as_posix(), BACKUP_KEEP=2, BACKUP_HOUR=far_hour)
        self.clear()   # بقايا تشغيل سابق انقطع قبل أن ينظّف بعده

    def change_env(self, **settings):
        file = self.deploy / '.env'
        text = file.read_text(encoding='utf-8')
        for name, value in settings.items():
            text, found = re.subn(rf'^{name}=.*$', f'{name}={value}', text, flags=re.MULTILINE)
            if not found:
                raise Stop(f'{name} is not in .env')
        file.write_text(text, encoding='utf-8', newline='\n')

    def raise_versions(self):
        """رقم أعلى لكل Module، لنعرف أن التحديث وصل إلى القاعدة فعلًا. يرجع الأرقام الجديدة."""
        versions = {}
        for manifest in self.folder.glob('addons/*/__manifest__.py'):
            text = re.sub(r"('version': '[\d.]+)'", r"\g<1>999'", manifest.read_text(encoding='utf-8'))
            manifest.write_text(text, encoding='utf-8')
            versions[manifest.parent.name] = ast.literal_eval(text[text.index('{'):])['version']
        return versions

    # -------------------------------------------------------------- الأوامر

    def docker(self, command, answer='', **env):
        """ينفّذ docker compose كما في الدليل. answer هو ما يكتبه الشخص لو سُئل."""
        words = shlex.split(command)
        if words[0] in ('run', 'exec'):
            words.insert(1, '-T')
        # -p أقوى من الاسم المكتوب في الملف، فلا يصل أي أمر إلى نسخة حقيقية على نفس الجهاز.
        result = subprocess.run(
            ['docker', 'compose', '-p', self.project, *words], cwd=self.deploy, env={**os.environ, **env},
            input=answer.encode(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        result.stdout = result.stdout.decode('utf-8', 'replace')
        return result

    def do(self, command, answer='', **env):
        """أمر يجب أن ينجح. يرجع ما طُبع."""
        result = self.docker(command, answer, **env)
        if result.returncode:
            raise Stop(f'docker compose {command}\n{result.stdout[-5000:]}')
        return result.stdout

    def refuses(self, command, reason, answer='', **env):
        """هل رُفض الأمر، وللسبب الصحيح؟"""
        # لو قُبل بدل أن يُرفض، قد يعمل البرنامج ولا ينتهي الأمر أبدًا.
        limit = threading.Timer(300, self.kill, [command.split()[2]])
        limit.start()
        try:
            result = self.docker(command, answer, **env)
        finally:
            limit.cancel()
        return result.returncode != 0 and reason in result.stdout

    def kill(self, service=None):
        """توقف فوري مثل انقطاع الكهرباء. الأمر docker compose kill لا يصل إلى ما بدأ بأمر run."""
        mine = ['--filter', f'label=com.docker.compose.project={self.project}']
        if service:
            mine += ['--filter', f'label=com.docker.compose.service={service}']
        running = subprocess.run(['docker', 'ps', '-q', *mine], stdout=subprocess.PIPE).stdout.decode().split()
        if running:
            subprocess.run(['docker', 'kill', *running], stdout=subprocess.DEVNULL)

    def sql(self, query, database='trade'):
        return self.do(f'exec db psql -XAtq -v ON_ERROR_STOP=1 -U postgres -d {database} -c {shlex.quote(query)}').strip()

    def happens(self, ready, minutes=5):
        """هل يحدث هذا وحده خلال المدة؟"""
        deadline = time.time() + minutes * 60
        while time.time() < deadline:
            try:
                if ready():
                    return True
            except (OSError, http.client.HTTPException):   # البرنامج لم يفتح بعد
                pass
            time.sleep(2)
        return False

    # -------------------------------------------------------------- خطوات الدليل

    def setup(self, command='run --rm setup'):
        """التركيب، أو كلمة مرور جديدة. يحفظ كلمة المرور التي تظهر مرة واحدة."""
        text = self.do(command)
        shown = re.search(r'Address: +(\S+)\s+User: +(\S+)\s+Password: +(\S+)', text)
        if not shown:
            raise Stop(f'No password was shown.\n{text[-5000:]}')
        address, user, self.password = shown.groups()
        check('it shows the address, the user and a new password',
              address == f'https://{self.domain}' and user == 'admin' and len(self.password) >= 16)

    def start(self):
        self.do('up -d')
        self.trust_certificate()
        if not self.opens():
            raise Stop(f"The login page does not open: {Browser(self).open('/web/login').status}")

    def opens(self):
        return self.happens(lambda: Browser(self).open('/web/login').status == 200)

    def trust_certificate(self):
        """يستخرج شهادة المحل ليثبتها على الأجهزة. Caddy ينشئها أول ما يعمل."""
        copy = f'cp caddy:/data/caddy/pki/authorities/local/root.crt ./{self.certificate.name}'
        if not self.happens(lambda: self.docker(copy).returncode == 0, minutes=1):
            raise Stop('Caddy did not make a certificate')

    def backups(self, kind=''):
        """أسماء النسخ، الأقدم أولًا داخل كل نوع."""
        return [name for name in re.findall(r'\S+\.tar', self.do('run --rm backup list')) if name.startswith(kind)]

    def database_passwords(self):
        """بصمة كلمتي مرور القاعدة، وليس الكلمتين."""
        printed = self.do("run --rm --entrypoint sh backup -c 'sha256sum /secrets/*_password'")
        return set(re.findall(r'^[0-9a-f]{64}', printed, re.MULTILINE))

    def clear(self):
        self.kill()
        self.docker('down -v --remove-orphans')

    def remove(self):
        if self.deploy.exists():
            # في Linux النسخ ملك root، فلا يحذفها إلا container.
            self.docker("run --rm --no-deps --entrypoint bash backup -c 'rm -rf /backups/*'")
            self.clear()
        shutil.rmtree(self.folder, ignore_errors=True)


class Browser:
    """متصفح على جهاز في المحل: يثق في شهادة المحل وحدها، ويفتح العنوان كما يكتبه العميل."""

    def __init__(self, client, patience=90):
        self.client, self.patience = client, patience   # كم ثانية ينتظر الصفحة
        self.session = ''
        self.trust = ssl.create_default_context(cafile=client.certificate)

    def open(self, path, data=None, **headers):
        headers = {'Host': self.client.domain, 'Cookie': f'session_id={self.session}', **headers}
        connection = http.client.HTTPSConnection(
            self.client.domain, self.client.https, context=self.trust, timeout=self.patience)
        try:
            connection.request('GET' if data is None else 'POST', path, data, headers)
            page = connection.getresponse()
            page.body = page.read()
        finally:
            connection.close()
        page.cookies = page.headers.get_all('Set-Cookie') or []
        for cookie in page.cookies:
            if cookie.startswith('session_id='):
                self.session = cookie[len('session_id='):].split(';')[0]
        return page

    def call(self, path, **params):
        """نداء مثل نداءات شاشة أودو. يرجع result أو error."""
        page = self.open(path, json.dumps({'jsonrpc': '2.0', 'params': params}), **{'Content-Type': 'application/json'})
        try:
            return json.loads(page.body)
        except ValueError:
            raise Stop(f'{path} answered {page.status} instead of data') from None

    def login(self, password):
        answer = self.call('/web/session/authenticate', db='trade', login='admin', password=password)
        return bool(answer.get('result') and answer['result'].get('uid'))

    def model(self, model, method, *args):
        answer = self.call('/web/dataset/call_kw', model=model, method=method, args=args, kwargs={})
        if 'error' in answer:
            raise Stop(f"{model}.{method}: {answer['error']['data'].get('message')}")
        return answer['result']

    # -------------------------------------------------------------- عمل حقيقي داخل البرنامج

    def sell(self, customer):
        """عميل جديد معه ملف مرفق، وأمر بيع مؤكد. نبحث عنهما بعد كل تحديث واسترجاع."""
        [partner] = self.model('res.partner', 'create', [{'name': customer}])
        self.model('ir.attachment', 'create', [{
            'name': customer, 'raw': self.receipt(customer), 'res_model': 'res.partner', 'res_id': partner}])
        [product] = self.model('product.product', 'create', [{'name': customer, 'list_price': 100}])
        [order] = self.model('sale.order', 'create', [{
            'partner_id': partner, 'order_line': [[0, 0, {'product_id': product, 'product_uom_qty': 3}]]}])
        self.model('sale.order', 'action_confirm', [order])
        return order

    def receipt(self, customer):
        return base64.b64encode(f'receipt of {customer} '.encode() * 100).decode()

    def has_sale(self, customer):
        """البيع موجود ومؤكد، وملفه يفتح بنفس محتواه."""
        orders = self.model('sale.order', 'search_count', [['partner_id.name', '=', customer], ['state', '=', 'sale']])
        files = self.model('ir.attachment', 'search', [['name', '=', customer]])
        if not orders or not files:
            return False
        return base64.b64encode(self.open(f'/web/content/{files[0]}').body).decode() == self.receipt(customer)

    def prints(self, order):
        try:
            return self.open(f'/report/pdf/sale.report_saleorder/{order}').body.startswith(b'%PDF')
        except OSError:   # البرنامج متجمد
            return False


# ------------------------------------------------------------------ عميل جديد

WRONG_SETTINGS = [
    ('run --rm setup', 'WORKERS', '1', 'must be 2 or more'),
    ('run --rm setup', 'COUNTRY', 'Egypt', 'must be two capital letters'),
    ('run --rm setup', 'MODULES', 'wholesale pos', 'must look like'),
    ('run --rm backup list', 'BACKUP_HOUR', '24', 'must be from 0 to 23'),
    ('run --rm backup list', 'BACKUP_KEEP', '0', 'must be 1 or more'),
]
DATABASE_PAGES = [
    '/web/database/manager', '/web/database/selector', '/web/database/list', '/web/database/backup',
    '/web/database/drop', '/web/database/restore', '/xmlrpc/db', '/xmlrpc/2/db',
]
OLD_BACKUPS = ['daily-2020-01-01_030000.tar', 'daily-2020-01-02_030000.tar', 'manual-2020-01-01_030000.tar']


def closed_until_setup(client):
    step('Everything is on, but nobody ran setup yet')
    for name in OLD_BACKUPS:
        (client.disk / name).touch()
    client.do('up -d')
    client.trust_certificate()
    page = Browser(client).open('/web/login')
    check('the program stays closed, and a page says to wait',
          page.status == 502 and 'البرنامج بيشتغل'.encode() in page.body)
    with ThreadPoolExecutor() as pool:
        refused = pool.map(lambda wrong: client.refuses(wrong[0], wrong[3], **{wrong[1]: wrong[2]}), WRONG_SETTINGS)
    for (_, name, value, _), answer in zip(WRONG_SETTINGS, refused):
        check(f'{name}={value} in .env is refused', answer)


def install(client):
    step('Setup')
    client.setup()
    client.start()
    check('it does not run a second time', client.refuses('run --rm setup', 'Already installed'))
    check('money, taxes and accounts are those of the country', client.sql(
        'select c.name, r.chart_template from res_company r join res_currency c on c.id = r.currency_id') == 'EGP|eg')


def turns_into_https(client):
    plain = http.client.HTTPConnection(client.domain, client.http, timeout=30)
    try:
        plain.request('GET', '/web/login', headers={'Host': client.domain})
        return plain.getresponse().headers['Location'] == f'https://{client.domain}/web/login'
    except OSError:
        return False


def visitors(client):
    step('What a visitor can reach')
    check('http turns into https', turns_into_https(client))
    visitor = Browser(client)
    page = visitor.open('/web/login')
    check('the cookie of the login travels over https only',
          page.cookies and all('; Secure' in cookie for cookie in page.cookies))
    check('nobody can open an account', visitor.open('/web/signup').status == 404)
    check('admin/admin does not work', not visitor.login('admin'))
    check('the database pages are closed', all(visitor.open(path).status == 404 for path in DATABASE_PAGES))
    published = client.do("ps --format '{{.Service}} {{.Ports}}'").splitlines()
    check('only caddy has open ports', [line.split()[0] for line in published if '->' in line] == ['caddy'])


def second_lock(client):
    step('If somebody gets past the door')
    page = 'exec odoo curl -s http://127.0.0.1:8069/web/database/'
    check('Odoo itself does not tell the names of the databases',
          'AccessDenied' in client.do(f"{page}list -H 'Content-Type: application/json' -d '{{}}'"))
    check('Odoo itself refuses the usual master password', 'bad admin password' in client.do(
        f'{page}change_password -d master_pwd=admin -d master_pwd_new=mine'))
    check('the program is an ordinary user of the database', client.sql(
        "select rolsuper or rolcreatedb or rolcreaterole from pg_roles where rolname = 'odoo'") == 'f')
    check('the program cannot read the password of the database administrator',
          client.do('exec odoo cut -d: -f4 /secrets/pgpass').split() == ['odoo'])
    check('the two passwords of the database are different', len(client.database_passwords()) == 2)


def working_day(client):
    step('A working day')
    browser = Browser(client)
    check('the password from setup opens the program', browser.login(client.password))
    order = browser.sell('first customer')
    check('a sale and its file are saved', browser.has_sale('first customer'))
    with ThreadPoolExecutor() as pool:
        check('two people print at the same moment', all(pool.map(browser.prints, [order, order])))
    check('the print keeps its design', 'wkhtmltopdf: ' not in client.do('logs odoo'))
    check('the checkout screen gets live updates', browser.open('/websocket', **{
        'Connection': 'Upgrade', 'Upgrade': 'websocket', 'Origin': f'https://{client.domain}',
        'Sec-WebSocket-Version': '13', 'Sec-WebSocket-Key': base64.b64encode(os.urandom(16)).decode(),
    }).status == 101)
    answer = browser.call('/web/dataset/call_kw', model='res.users', method='create', kwargs={},
                          args=[[{'name': 'Cashier', 'login': 'cashier', 'password': 'short1'}]])
    check('a short password is refused', '10' in answer.get('error', {}).get('data', {}).get('message', ''))


def daily_backups(client):
    step('Backups, without anybody asking for them')

    def tested(times):
        return client.happens(lambda: client.do('logs backup').count('Restore test passed') == times
                              and client.docker('exec backup bash /deploy/backup.sh health').returncode == 0)

    check('the first backup is made and its restore is tested', tested(1))
    oldest_daily, _, by_hand = OLD_BACKUPS
    names = client.backups()
    check('old daily backups go, and those made by hand stay',
          len(names) == 3 and oldest_daily not in names and by_hand in names)
    # الجهاز كان مغلقًا 8 أيام: نغيّر الوقت المسجل لآخر نسخة، وليس ساعة الجهاز.
    client.do('stop backup')
    client.do("""run --rm --entrypoint bash backup -c '
        for last in last_daily last_test; do echo $(($(date +%s) - 8 * 86400)) > /state/$last; done'""")
    check('a day without a backup is reported',
          client.refuses('run --rm backup health', 'No daily backup in the last 26 hours'))
    client.do('up -d')
    check('a week later there is a new backup, and a new restore test', tested(2) and not any(
        name in client.backups('daily') for name in OLD_BACKUPS))
    check('a backup disk that is not connected is reported', client.refuses(
        'run --rm backup health', 'Connect the backup disk', BACKUP_DIR=(client.folder / 'no-disk').as_posix()))


def bad_backups(client):
    step('A backup by hand, and backups that must not be trusted')
    client.do('run --rm backup now')
    name = client.backups('manual')[-1]
    check('its restore works', f'Restore test passed: {name}' in client.docker('run --rm backup test').stdout)

    def spoiled(change):
        client.do(f"""run --rm --entrypoint bash backup -c '
            mkdir -p /backups/spoiled && cd /backups/spoiled && cp ../{name} ../{name}.sha256 . && {change}'""")
        return {'BACKUP_DIR': f'{client.disk.as_posix()}/spoiled'}

    check('a damaged backup is refused', client.refuses('run --rm backup test', 'is damaged', **spoiled(
        f'printf spoiled | dd of={name} bs=1 seek=5000 conv=notrunc')))
    file = client.sql("select distinct store_fname from ir_attachment where name = 'first customer'")
    check('a backup that lacks one file does not pass the restore test', client.refuses(
        'run --rm backup test', '1 attachments are missing', **spoiled(
            f'tar --delete -f {name} filestore/{file} && sha256sum {name} > {name}.sha256')))


def busy_computer(client):
    step('A busy computer: Docker gives up on a health check and leaves its process behind')
    # بدون init: true في القاعدة، تظن أن هذه العملية اتصال انهار، فتقطع كل الاتصالات وتبدأ من جديد.
    client.do("exec db sh -c '(sleep 2; exit 2) > /dev/null 2>&1 &'")
    time.sleep(5)
    check('the database does not restart itself',
          'all server processes terminated' not in client.do('logs --since 1m db'))


def new_computer(client):
    step('The computer is lost. A new one gets the code, .env and the last daily backup')
    passwords, backup = client.database_passwords(), client.backups('daily')[-1]
    client.do('down -v')
    client.do(f'run --rm restore {backup}')
    client.do('run --rm setup update')
    client.start()
    browser = Browser(client)
    check('the manager enters with the same password', browser.login(client.password))
    check('the sale and its file are there', browser.has_sale('first customer'))
    check('the database has new passwords', not passwords & client.database_passwords())


# ------------------------------------------------------------------ عميل موجود

def previous_code(client, commit):
    step(f'A client who works on the previous code ({commit})')
    client.get_ready(commit)
    client.setup()
    client.start()
    browser = Browser(client)
    check('the password from setup opens the program', browser.login(client.password))
    browser.sell('before the update')
    client.do('run --rm backup now')
    return client.backups('manual')[-1]


def update(client):
    step('The new code arrives, and the shop gets a new address')
    # Module اختياري لم يطلبه المحل، مثل الفروع، يصل مع الكود الجديد والتحديث لا يركّبه. فنسأل عن ما يستخدمه المحل.
    used = set(client.sql("select name from ir_module_module where state = 'installed'").splitlines())
    client.put_code()
    versions = client.raise_versions()
    ours = versions.keys() & used
    client.domain = 'localhost'
    client.change_env(DOMAIN=client.domain)
    client.do('stop odoo')
    client.do('run --rm backup now')
    client.do('run --rm setup update')
    client.do('up -d --force-recreate')
    check('the certificate that the shop installed is still good', client.opens())
    client.start()
    installed = dict(line.split('|') for line in client.sql(
        "select name, latest_version from ir_module_module where state = 'installed'").splitlines())
    check('every module of the project that the shop uses is updated',
          ours and all(installed.get(name, '').endswith(f'.{versions[name]}') for name in ours))
    check('the update installs no module that the shop did not ask for', versions.keys() & installed.keys() == ours)
    browser = Browser(client)
    check('the manager enters with the same password', browser.login(client.password))
    check('the old sale and its file are there', browser.has_sale('before the update'))
    check('links in messages use the new address', client.sql(
        "select value from ir_config_parameter where key = 'web.base.url'") == 'https://localhost')


def lost_password(client):
    step('The manager lost the password and the phone')
    old = client.password
    client.sql("update res_users set totp_secret = 'JBSWY3DPEHPK3PXP' where login = 'admin'")
    check('with two-step login the password alone is not enough', not Browser(client).login(old))
    client.setup('run --rm setup reset-admin')
    check('the new password works without the phone', Browser(client).login(client.password))
    check('the old password does not work', not Browser(client).login(old))
    return old


def restore(client, backup):
    step('Back to the backup from before the update')
    browser = Browser(client)
    browser.login(client.password)
    browser.sell('after the update')
    command = f'run --rm restore {backup}'
    check('it is refused while the program is running', client.refuses(command, 'The program is running', 'yes\n'))
    client.do('stop odoo')
    check('nothing is replaced without a yes', client.refuses(command, 'Nothing changed', 'no\n'))
    client.do(command, 'yes\n')
    check('the current data are saved first', len(client.backups('before-restore')) == 1)


def another_odoo_version(client):
    step('What if that backup came from another Odoo version')
    # أمر update لا يحوّل البيانات من إصدار إلى آخر، والمحاولة تتلفها.
    modules = 'select name, state, latest_version from ir_module_module order by name'
    version = client.sql("select latest_version from ir_module_module where name = 'base'")
    client.sql("update ir_module_module set latest_version = '18.0.1.3' where name = 'base'")
    before = client.sql(modules)
    check('the update refuses it', client.refuses('run --rm setup update', 'belong to Odoo 18.0'))
    check('the program refuses it', client.refuses('run --rm odoo', 'belong to Odoo 18.0'))
    check('the data stay as they are', client.sql(modules) == before)
    client.sql(f"update ir_module_module set latest_version = '{version}' where name = 'base'")


def after_restore(client, password):
    step('The program works again on the restored data')
    client.do('run --rm setup update')
    client.start()
    browser = Browser(client)
    check('the password is the one of that day', browser.login(password))
    check('the sale from before the backup is there', browser.has_sale('before the update'))
    check('the sale from after it is not', not browser.has_sale('after the update'))


def damaged_data(client):
    step('The data are damaged and cannot be saved first')
    backup = client.backups('before-restore')[-1]
    client.do('stop odoo')
    client.sql('alter database trade allow_connections false', database='postgres')
    client.do(f'run --rm restore {backup}', 'yes\nREPLACE\n')
    check('the copy that the last restore made brings its sale back', client.sql(
        "select count(*) from sale_order o join res_partner p on p.id = o.partner_id where p.name = 'after the update'"
    ) == '1')
    check('the damaged data are kept aside',
          'trade_unsaved_' in client.sql('select datname from pg_database', database='postgres'))


# ------------------------------------------------------------------ عميل التجارة وحدها

CHECKOUT = "select state from ir_module_module where name = 'wholesale_pos'"


def power_cut(client):
    step('The power goes out in the middle of setup')
    # أخطر لحظة: أودو ركّب محاسبة الدولة ولم يحمّل حساباتها بعد. في المرة التالية لا يحمّلها وحده.
    query = "select 'found' from ir_module_module where name = 'l10n_eg' and state = 'installed'"
    wait = f'until psql -XAtq -U postgres -d trade -c {shlex.quote(query)} | grep -q found; do sleep 0.2; done'
    with ThreadPoolExecutor() as pool:
        setup = pool.submit(client.docker, 'run --rm setup')
        client.happens(lambda: setup.done() or not client.docker(
            f'exec db timeout 900 sh -c {shlex.quote(wait)}').returncode)
        client.kill()
    check('it was cut before the end', 'Password: ' not in setup.result().stdout)


def trade_only(client):
    step('A client without the checkout')
    check('setup does not install the checkout', client.sql(CHECKOUT) == 'uninstalled')
    browser = Browser(client)
    check('the password from setup opens the program', browser.login(client.password))
    browser.sell('first customer')
    client.do('stop odoo')
    client.do('run --rm setup update')
    client.start()
    check('an update does not install it either', client.sql(CHECKOUT) == 'uninstalled')


def checkout_later(client):
    step('The client buys the checkout later')
    browser = Browser(client, patience=900)
    browser.login(client.password)
    [module] = browser.model('ir.module.module', 'search', [['name', '=', 'wholesale_pos']])

    def activate():   # لو كانت مهمة تلقائية تعمل في نفس اللحظة، يطلب أودو المحاولة مرة أخرى
        return 'result' in browser.call('/web/dataset/call_button', model='ir.module.module',
                                        method='button_immediate_install', args=[[module]], kwargs={})

    check('the button in the apps screen installs it',
          client.happens(activate, minutes=15) and client.sql(CHECKOUT) == 'installed')
    check('the sale and its file are still there', browser.has_sale('first customer'))


# ------------------------------------------------------------------ القصص

def new_client(client, _previous):
    client.get_ready()
    closed_until_setup(client)
    install(client)
    visitors(client)
    second_lock(client)
    working_day(client)
    daily_backups(client)
    bad_backups(client)
    busy_computer(client)
    new_computer(client)


def existing_client(client, previous):
    backup = previous_code(client, previous)
    update(client)
    password = lost_password(client)
    restore(client, backup)
    another_odoo_version(client)
    after_restore(client, password)
    damaged_data(client)


def trade_client(client, _previous):
    client.get_ready()
    client.change_env(MODULES='wholesale_trade')
    power_cut(client)
    install(client)
    trade_only(client)
    checkout_later(client)


STORIES = {'new': new_client, 'existing': existing_client, 'trade': trade_client}


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    parser = argparse.ArgumentParser(description='Installs the client setup from nothing and tries what its guide promises.')
    parser.add_argument('story', nargs='?', choices=STORIES)
    parser.add_argument('--previous', default='HEAD^', metavar='COMMIT', help='the code that the existing client has')
    options = parser.parse_args()
    for name in [options.story] if options.story else STORIES:
        client = Client(name)
        try:
            STORIES[name](client, options.previous)
        except Exception as error:
            broken.append(f'the story of the {name} client did not finish')
            if client.deploy.exists():
                print(client.docker('logs --tail 40').stdout)
            problem = str(error) if isinstance(error, Stop) else traceback.format_exc()
            print(re.sub(r'(Password: +)\S+', r'\1***', problem), flush=True)
        finally:
            step('Removing the test client')
            client.remove()
    if broken:
        sys.exit('\nBROKEN:\n' + '\n'.join(f'  {promise}' for promise in broken))
    print('\nEverything that the guide promises works.')


if __name__ == '__main__':
    main()
