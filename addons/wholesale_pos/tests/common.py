from uuid import uuid4

from odoo.fields import Command
from odoo.tests import new_test_user

from odoo.addons.wholesale_trade.tests.common import WholesaleCommon


class WholesalePosCommon(WholesaleCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cashier = new_test_user(
            cls.env, login='trade_cashier', groups='base.group_user,point_of_sale.group_pos_user')
        journal, methods = cls.env['pos.config']._create_journal_and_payment_methods()
        cls.config = cls.env['pos.config'].create({
            'name': 'كاشير الاختبار', 'journal_id': journal.id, 'payment_method_ids': [Command.set(methods)],
            'down_payment_product_id': cls.env.ref('pos_sale.default_downpayment_product').id})
        cls.cash = cls.config.payment_method_ids.filtered('is_cash_count')[:1]
        cls.on_account = cls.config.payment_method_ids.filtered(lambda method: method.type == 'pay_later')[:1]
        cls.product.available_in_pos = True
        cls.config.open_ui()
        cls.session = cls.config.current_session_id
        cls.session.set_opening_control(0, '')

    def _sell(self, partner, qty, method, price=80, sale_order=None, product=None, **options):
        """طلب كاشير من صنف واحد. sale_order: أمر البيع الذي يحصّله."""
        product = product or self.product
        # أودو ينشئ سطر العربون في أمر البيع بعد وصول الطلب، فلا يُرسل رقمه.
        order_line = sale_order and sale_order.order_line.filtered(
            lambda line: line.product_id == product and not line.is_downpayment)
        return self._sell_lines(partner, method, [(product, qty, price, order_line)], sale_order, **options)

    def _sell_lines(self, partner, method, lines, sale_order=None, invoice=False, refund_of=None):
        """يرسل طلبًا للسيرفر بالشكل نفسه الذي ترسله شاشة الكاشير، ومعه ضريبة الصنف.
        lines: (الصنف، الكمية، السعر، سطر أمر البيع). method=None: الطلب محفوظ ولم يُدفع بعد.
        """
        taxes = self.product.taxes_id
        untaxed = total = 0
        commands = []
        for product, qty, price, order_line in lines:
            amounts = taxes.compute_all(price, quantity=qty, product=product, partner=partner)
            untaxed += amounts['total_excluded']
            total += amounts['total_included']
            commands.append(Command.create({
                'product_id': product.id, 'qty': qty, 'price_unit': price, 'discount': 0,
                'price_subtotal': amounts['total_excluded'], 'price_subtotal_incl': amounts['total_included'],
                'tax_ids': [Command.set(taxes.ids)], 'uuid': str(uuid4()),
                'sale_order_origin_id': sale_order and sale_order.id,
                'sale_order_line_id': order_line.id if order_line else False,
                'refunded_orderline_id': refund_of and refund_of.lines.id}))
        result = self.env['pos.order'].with_user(self.cashier).sync_from_ui([{
            'uuid': str(uuid4()), 'name': 'Order %s' % uuid4(), 'state': 'paid' if method else 'draft',
            'session_id': self.session.id, 'user_id': self.cashier.id, 'partner_id': partner.id,
            'to_invoice': invoice, 'sequence_number': 1, 'last_order_preparation_change': '{}',
            'amount_total': total, 'amount_paid': total if method else 0,
            'amount_tax': total - untaxed, 'amount_return': 0, 'lines': commands,
            'payment_ids': [Command.create({'payment_method_id': method.id, 'amount': total})] if method else [],
        }])
        order = self.env['pos.order'].browse(result['pos.order'][0]['id'])
        self.assertIn(order.state, ('paid', 'invoiced') if method else ('draft',))
        self.wholesale.invalidate_recordset()
        return order

    def _pos_deposit(self, order, price, partner=None):
        """عربون نقدي يدفعه العميل في الكاشير على أمر بيع."""
        # أودو نفسه يشترط صلاحية المبيعات على الكاشير الذي يأخذ العربون.
        self.cashier.groups_id += self.env.ref('sales_team.group_sale_salesman_all_leads')
        return self._sell(
            partner or self.wholesale, 1, self.cash, price=price, sale_order=order,
            product=self.config.down_payment_product_id)

    def _total_due(self):
        return round(sum(self._due(self.wholesale)), 2)

    def _close_session(self):
        cash = sum(self.session.order_ids.payment_ids.filtered(
            lambda payment: payment.payment_method_id == self.cash).mapped('amount'))
        self.session.post_closing_cash_details(cash)
        self.session.close_session_from_ui()
        self.assertEqual(self.session.state, 'closed')

    def _problem(self, amount, order=None, qty=0, paid=0, partner=None):
        """ما تسأله شاشة الكاشير قبل الدفع. order: أمر بيع يحصّل منه qty قطعة قيمتها paid، أو عربونًا (qty=0)."""
        settled = [(order.id, qty and order.order_line.id, qty or 1, paid)] if order else []
        partner = self.wholesale if partner is None else partner
        return partner.with_user(self.cashier).get_pos_credit_problem(amount, self.config.id, settled)

    def _notes(self, order):
        return order.message_ids.filtered(lambda message: 'تم البيع من الكاشير رغم' in (message.body or ''))
