from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestDebts(WholesaleCommon):
    """شاشة ديون العملاء. و_due تقارنها بحد الائتمان في كل حالات الاختبارات الأخرى أيضًا."""

    def _confirmed(self, partner, qty):
        order = self._order(partner, qty=qty)
        order.action_confirm()
        return order

    def _late_invoice(self, days_late, qty, partner=None):
        """فاتورة بـ 80 للقطعة، مرّ على موعد سدادها days_late يومًا. بالسالب: لم يحن موعدها."""
        due_date = fields.Date.today() - timedelta(days=days_late)
        invoice = self._confirmed(partner or self.wholesale, qty).sudo()._create_invoices()
        invoice.write({'invoice_date': min(due_date, fields.Date.today()), 'invoice_payment_term_id': False,
                       'invoice_date_due': due_date})
        invoice.action_post()
        self.assertEqual(invoice.invoice_date_due, due_date)
        return invoice

    def _pay_on_account(self, amount, partner=None):
        """دفعة "من الحساب" لم تُربط بأي فاتورة."""
        self.env['account.payment'].create({
            'partner_id': (partner or self.wholesale).id, 'partner_type': 'customer',
            'payment_type': 'inbound', 'amount': amount}).action_post()

    def _assert_debt(self, invoiced, uninvoiced, ages, partner=None):
        """ages: الخانات التي فيها مبالغ فقط. والإجمالي يُقارن بقاعدة المنع نفسها."""
        partner = partner or self.wholesale
        self.assertEqual(self._due(partner), (invoiced, uninvoiced))
        debt = self._debt(partner)
        self.assertEqual((debt.invoiced, debt.uninvoiced, debt.total), (invoiced, uninvoiced, invoiced + uninvoiced))
        self.assertEqual({age: amount for age, amount in self._ages(debt).items() if amount}, ages)
        # حد يساوي الإجمالي لا يمنع، وأقل منه بقرش يمنع: الرقمان واحد.
        partner.credit_limit = debt.total
        self.assertFalse(partner._get_credit_limit_problem(self.env.company, 0))
        partner.credit_limit = debt.total - 0.01
        self.assertTrue(partner._get_credit_limit_problem(self.env.company, 0))

    def test_ages(self):
        """الحدود: موعد السداد اليوم ليس تأخيرًا، واليوم 30 في أول خانة، واليوم 31 في التي بعدها."""
        for qty, days_late in enumerate((-5, 0, 1, 30, 31, 60, 61, 90, 91), 1):
            self._late_invoice(days_late, qty)
        self._assert_debt(3600, 0, {
            'not_due': 240, 'late_30': 560, 'late_60': 880, 'late_90': 1200, 'late_older': 720})

    def test_installments(self):
        """فاتورة مقسطة: كل قسط بموعده."""
        term = self.env['account.payment.term'].create({'name': 'نصف بعد شهر ونصف بعد شهرين', 'line_ids': [
            fields.Command.clear(),
            fields.Command.create({'value': 'percent', 'value_amount': 50, 'nb_days': 30}),
            fields.Command.create({'value': 'percent', 'value_amount': 50, 'nb_days': 60})]})
        invoice = self._confirmed(self.wholesale, 10).sudo()._create_invoices()
        invoice.write({'invoice_date': fields.Date.today() - timedelta(days=40), 'invoice_payment_term_id': term.id})
        invoice.action_post()
        self._assert_debt(800, 0, {'late_30': 400, 'not_due': 400})

    def test_partial_payment(self):
        invoice = self._late_invoice(40, 10)
        self._pay(invoice, 300)
        self._assert_debt(500, 0, {'late_60': 500})
        self._pay(invoice)
        self.assertEqual(self._due(self.wholesale), (0, 0))
        self.assertFalse(self._debt(self.wholesale), 'من سدّد كل ما عليه لا يظهر')

    def test_refund(self):
        self._late_invoice(100, 5)
        self._refund(self._late_invoice(10, 10), 3)
        self._assert_debt(960, 0, {'late_30': 560, 'late_older': 400})

    def test_payment_not_linked_to_an_invoice(self):
        """دفعة من الحساب تُخصم من أقدم دين، ثم من الذي بعده."""
        self._late_invoice(-5, 10)                         # 800
        self._late_invoice(45, 5)                          # 400
        self._late_invoice(100, 5)                         # 400
        self._pay_on_account(300)
        self._assert_debt(1300, 0, {'not_due': 800, 'late_60': 400, 'late_older': 100})
        self._pay_on_account(300)
        self._assert_debt(1000, 0, {'not_due': 800, 'late_60': 200})

    def test_customer_paid_before_the_invoice(self):
        """له عندنا 200 وعليه طلب بـ 800: يظهر بـ 600، ورصيده بالسالب في أول خانة."""
        self._pay_on_account(200)
        self.assertFalse(self._debt(self.wholesale), 'من له رصيد عندنا ليس مدينًا')
        self._confirmed(self.wholesale, 10)
        self._assert_debt(-200, 800, {'not_due': -200})

    def test_order_and_deposit(self):
        order = self._confirmed(self.wholesale, 10)
        self._assert_debt(0, 800, {})
        self.wholesale.credit_limit = 0
        deposit = self._deposit(order, 25)
        self._assert_debt(200, 600, {'not_due': 200})
        self._pay(deposit)
        self._assert_debt(0, 600, {})
        order.sudo()._create_invoices(final=True).action_post()      # final: تخصم العربون
        self._assert_debt(600, 0, {'not_due': 600})

    def test_branch_is_counted_on_its_company(self):
        company = self.env['res.partner'].create({
            'name': 'شركة لها فرع', 'is_company': True, 'price_tier': 'wholesale'})
        branch = self.env['res.partner'].create({'name': 'الفرع', 'parent_id': company.id})
        self._late_invoice(10, 5, partner=branch)
        self._confirmed(branch, 2)
        self._late_invoice(-5, 1, partner=company)
        self._assert_debt(480, 160, {'late_30': 400, 'not_due': 80}, partner=company)
        self.assertFalse(self._debt(branch))

    def test_archived_customer(self):
        self._late_invoice(10, 5)
        self.wholesale.active = False
        self._assert_debt(400, 0, {'late_30': 400})

    def test_other_company(self):
        self._late_invoice(10, 5)
        other = self.env['res.company'].create({'name': 'شركة أخرى'})
        self.manager.company_ids += other
        debts = self.env['wholesale.customer.debt'].with_user(self.manager)
        self.assertIn(self.wholesale, debts.search([]).partner_id)
        self.env.invalidate_all()
        self.assertFalse(debts.with_company(other).search([]))

    def test_limits_order_and_filters(self):
        other = self.env['res.partner'].create({'name': 'عميل بعيد عن حده', 'price_tier': 'retail'})
        for partner, qty, limit in (
                (self.wholesale, 10, 700), (self.half, 5, 450), (self.retail, 20, 0), (other, 1, 1000)):
            partner.credit_limit = 0
            self._confirmed(partner, qty)
            partner.credit_limit = limit
        self.env.invalidate_all()
        mine = [('partner_id', 'in', (self.wholesale | self.half | self.retail | other).ids)]
        debts = self.env['wholesale.customer.debt'].with_user(self.manager)
        self.assertEqual(
            [(debt.partner_id, debt.total, debt.state, debt.credit_limit, debt.remaining) for debt in debts.search(mine)],
            [(self.retail, 2000, 'no_limit', 0, 0), (self.wholesale, 800, 'over', 700, -100),
             (self.half, 450, 'within', 450, 0),           # وصل إلى حده ولم يتجاوزه
             (other, 100, 'within', 1000, 900)])
        self.assertEqual(debts.search([*mine, ('state', '=', 'over')]).partner_id, self.wholesale)
        self.assertEqual(debts.search([*mine, ('partner_id', 'ilike', 'نص جملة')]).partner_id, self.half)
        # .ids: مقارنة العملاء أنفسهم لا تنظر إلى الترتيب.
        self.assertEqual(
            debts.search(mine, order='remaining').partner_id.ids,
            (self.wholesale + self.half + other + self.retail).ids)
        self.assertEqual(debts._read_group(mine, ['state'], ['total:sum']), [
            ('over', 800), ('within', 550), ('no_limit', 2000)])

    def test_limits_turned_off(self):
        """من أوقف حد الائتمان من الإعدادات يرى الديون كاملة، وبلا حدود."""
        self._late_invoice(10, 5)
        self._confirmed(self.wholesale, 2)
        self.wholesale.credit_limit = 100
        self.env.company.account_use_credit_limit = False
        debt = self._debt(self.wholesale)
        self.assertEqual((debt.invoiced, debt.uninvoiced, debt.state), (400, 160, 'no_limit'))

    def test_who_can_open(self):
        self._late_invoice(10, 5)
        accountant = new_test_user(self.env, login='trade_accountant', groups='account.group_account_invoice')
        for user in (self.manager, accountant):
            self.assertEqual(self._debt(self.wholesale, user).total, 400)
        with self.assertRaises(AccessError):
            self._debt(self.wholesale, self.salesman)
        debt = self.env['wholesale.customer.debt'].with_user(self.salesman).browse(self.wholesale.id)
        with self.assertRaises(AccessError):
            debt.read(['total'])
        with self.assertRaises(AccessError):
            debt.action_print()

    def test_open_the_statement(self):
        self._late_invoice(10, 5)
        action = self._debt(self.wholesale).action_open_customer_statement()
        statement = self.env[action['res_model']].with_user(self.manager).with_context(action['context']).create({})
        self.assertEqual(statement.partner_id, self.wholesale)

    def _print(self, debts, **context):
        """يضغط زر الطباعة ويعيد نص التقرير."""
        action = debts.with_context(**context).action_print()
        self.env.invalidate_all()
        return self.env['ir.actions.report'].with_user(self.manager)._render_qweb_html(
            action['report_name'], action['context']['active_ids'])[0].decode()

    def test_print(self):
        self._late_invoice(10, 5)
        self._late_invoice(10, 2, partner=self.retail)
        debts = self.env['wholesale.customer.debt'].with_user(self.manager)
        html = self._print(debts)
        self.assertIn(self.wholesale.name, html)
        self.assertIn(self.retail.name, html)
        # الفلتر الحالي، ثم عميل محدد.
        for printed in (
            self._print(debts, active_domain=[('partner_id', '=', self.wholesale.id)]),
            self._print(debts.browse(self.wholesale.id)),
        ):
            self.assertIn(self.wholesale.name, printed)
            self.assertNotIn(self.retail.name, printed)
            self.assertIn('400.00', printed)
        with self.assertRaisesRegex(UserError, 'لا يوجد عميل عليه دين'):
            debts.browse(self.half.id).action_print()

    def test_print_time(self):
        """وقت الطباعة بتوقيت المستخدم."""
        def now():
            return self.env['ir.qweb.field.datetime'].with_user(self.manager).value_to_html(
                fields.Datetime.now(), {'hide_seconds': True})

        self._late_invoice(10, 5)
        self.manager.tz = 'Africa/Cairo'
        before = now()
        html = self._print(self.env['wholesale.customer.debt'].with_user(self.manager))
        self.assertTrue(before in html or now() in html, before)

    def test_queries_do_not_grow_with_customers(self):
        def count_queries():
            for _attempt in range(2):                      # المرة الأولى تملأ ذاكرة أودو الثابتة
                self.env.invalidate_all()
                before = self.env.cr.sql_log_count
                self.env['wholesale.customer.debt'].with_user(self.manager).search([]).mapped('total')
            return self.env.cr.sql_log_count - before

        def add_customers(count):
            for partner in self.env['res.partner'].create([{'name': 'عميل %s' % n} for n in range(count)]):
                self._late_invoice(10, 1, partner=partner)
                self._confirmed(partner, 1)

        add_customers(2)
        few = count_queries()
        add_customers(15)
        self.assertLessEqual(count_queries(), few + 1)     # +1: دفعة جديدة من أرصدة الحسابات
