from uuid import uuid4

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged

from odoo.addons.wholesale_trade.tests.common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestWholesalePos(WholesaleCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cashier = new_test_user(
            cls.env, login='trade_cashier', groups='base.group_user,point_of_sale.group_pos_user')
        journal, methods = cls.env['pos.config']._create_journal_and_payment_methods()
        cls.config = cls.env['pos.config'].create({
            'name': 'كاشير الاختبار', 'journal_id': journal.id, 'payment_method_ids': [Command.set(methods)]})
        cls.cash = cls.config.payment_method_ids.filtered('is_cash_count')[:1]
        cls.on_account = cls.config.payment_method_ids.filtered(lambda method: method.type == 'pay_later')[:1]
        cls.product.available_in_pos = True
        cls.config.open_ui()
        cls.session = cls.config.current_session_id
        cls.session.set_opening_control(0, '')

    def _sell(self, partner, qty, method, price=80, invoice=False, sale_order=None):
        """يرسل طلبًا للسيرفر بالشكل نفسه الذي ترسله شاشة الكاشير."""
        total = qty * price
        result = self.env['pos.order'].with_user(self.cashier).sync_from_ui([{
            'uuid': str(uuid4()), 'name': 'Order %s' % uuid4(), 'state': 'paid',
            'session_id': self.session.id, 'user_id': self.cashier.id, 'partner_id': partner.id,
            'to_invoice': invoice, 'sequence_number': 1, 'last_order_preparation_change': '{}',
            'amount_total': total, 'amount_paid': total, 'amount_tax': 0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': self.product.id, 'qty': qty, 'price_unit': price, 'discount': 0,
                'price_subtotal': total, 'price_subtotal_incl': total, 'tax_ids': [Command.clear()],
                'uuid': str(uuid4()),
                'sale_order_origin_id': sale_order and sale_order.id,
                'sale_order_line_id': sale_order and sale_order.order_line.id})],
            'payment_ids': [Command.create({'payment_method_id': method.id, 'amount': total})],
        }])
        order = self.env['pos.order'].browse(result['pos.order'][0]['id'])
        self.assertIn(order.state, ('paid', 'invoiced'))
        self.wholesale.invalidate_recordset()
        return order

    def _due(self):
        self.wholesale.invalidate_recordset()
        return self.wholesale.credit + self.wholesale.credit_to_invoice

    def _close_session(self):
        cash = sum(self.session.order_ids.payment_ids.filtered(
            lambda payment: payment.payment_method_id == self.cash).mapped('amount'))
        self.session.post_closing_cash_details(cash)
        self.session.close_session_from_ui()
        self.assertEqual(self.session.state, 'closed')

    def _problem(self, amount):
        return self.wholesale.with_user(self.cashier).get_pos_credit_problem(amount, self.config.id)

    def _notes(self, order):
        return order.message_ids.filtered(lambda message: 'تم البيع من الكاشير رغم' in (message.body or ''))

    def test_prices_are_sent_to_the_screen(self):
        data = self.session.with_user(self.cashier).load_data([])
        product = next(p for p in data['product.product']['data'] if p['id'] == self.product.id)
        self.assertEqual((product['half_wholesale_price'], product['wholesale_price']), (90, 80))
        self.assertIn('price_tier', data['res.partner']['fields'])

    def test_on_account_counts_before_and_after_closing(self):
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account)       # 800 آجل
        self._sell(self.wholesale, 5, self.cash)              # نقدي، لا يُحسب على العميل
        self.assertEqual(self._due(), 800)
        self.assertFalse(self._problem(200))
        self.assertIn('حد الائتمان', self._problem(201))
        self._close_session()
        self.assertEqual(self._due(), 800, 'إغلاق الوردية لا يجب أن يضاعف الدين أو يخفيه')

    def test_invoiced_on_account_is_counted_once(self):
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account, invoice=True)
        self.assertEqual(self._due(), 800)
        self._close_session()
        self.assertEqual(self._due(), 800)

    def test_pos_debt_blocks_sales_order(self):
        """العميل نفسه يشتري من الكاشير ومن المندوب: الحد واحد."""
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account)
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            self._order(self.wholesale, qty=3).action_confirm()

    def test_confirmed_sale_order_is_not_counted_twice(self):
        """أمر بيع مؤكد حصّله الكاشير بالآجل: الدين نفسه، لم يزد."""
        self.wholesale.credit_limit = 1000
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self.assertEqual(self._due(), 800)
        partner = self.wholesale.with_user(self.cashier)
        self.assertFalse(partner.get_pos_credit_problem(800, self.config.id, [(order.id, 800)]))
        self.assertIn('حد الائتمان', partner.get_pos_credit_problem(1010, self.config.id, [(order.id, 800)]))
        pos_order = self._sell(self.wholesale, 10, self.on_account, sale_order=order)
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._due(), 800)

    def test_quotation_paid_in_cash_is_never_refused(self):
        # أودو نفسه يشترط صلاحية المبيعات على الكاشير الذي يحصّل عروض الأسعار.
        self.cashier.groups_id += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        pos_order = self._sell(self.wholesale, 10, self.cash, sale_order=order)
        self.assertEqual(order.state, 'sale')
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._due(), 0)

    def test_deposit_leaves_the_rest_as_debt(self):
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        partner = self.wholesale.with_user(self.cashier)
        self.assertIn('700', partner.get_pos_credit_problem(0, self.config.id, [(order.id, 100)]))
        self.assertFalse(partner.get_pos_credit_problem(0, self.config.id, [(order.id, 300)]))

    def test_salesman_cannot_fake_the_paid_mark(self):
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10).with_user(self.salesman)
        for fake in (True, 1, 'PAID_IN_POS'):
            with self.assertRaisesRegex(UserError, 'حد الائتمان'):
                order.with_context(wholesale_paid_in_pos=fake).action_confirm()

    def test_approved_exceptions_are_logged(self):
        self.wholesale.credit_limit = 1000
        self.assertFalse(self._notes(self._sell(self.wholesale, 10, self.on_account)))
        over_limit = self._notes(self._sell(self.wholesale, 10, self.on_account))
        self.assertIn('حد الائتمان', over_limit.body)
        below_cost = self._notes(self._sell(self.wholesale, 1, self.cash, price=60))
        self.assertIn('أقل من التكلفة', below_cost.body)

    def test_cost_after_a_purchase_reaches_the_checkout(self):
        self._buy(10, 90)
        data = self.session.with_user(self.cashier).load_data([])
        product = next(p for p in data['product.product']['data'] if p['id'] == self.product.id)
        self.assertEqual(product['standard_price'], 90)
        self.assertIn('أقل من التكلفة', self._notes(self._sell(self.wholesale, 1, self.cash)).body)

    def test_statement_shows_pos_sales(self):
        self._sell(self.wholesale, 10, self.on_account)
        self._close_session()
        statement = self.env['wholesale.customer.statement'].with_user(self.manager).create(
            {'partner_id': self.wholesale.id})._get_statement()
        self.assertEqual([row['label'] for row in statement['rows']], ['بيع آجل من الكاشير'])
        self.assertEqual(statement['closing'], 800)
