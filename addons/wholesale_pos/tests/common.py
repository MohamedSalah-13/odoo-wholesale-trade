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
        cls.cash = cls.config.payment_method_ids.filtered(lambda method: method.type == 'cash')[:1]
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

    def _refund_receipt(self, receipt, *lines):
        """مرتجع نقدي بأسعار الإيصال، كما تفعل شاشة المرتجع. lines: (سطر الإيصال، الكمية الراجعة)."""
        receipt_lines = [line for line, qty in lines]
        return self._sell_lines(
            receipt.partner_id, self.cash, [(line.product_id, -qty, line.price_unit, False) for line, qty in lines], refund_of=receipt,
            refunded_lines=receipt_lines, combos={
                index: receipt_lines.index(line.combo_parent_id)
                for index, line in enumerate(receipt_lines) if line.combo_parent_id in receipt_lines})

    def _collect_order(self, order, *extra_lines, combos=None):
        """يؤكد أمر البيع ويحصّله الكاشير كله. extra_lines: ما أضافه الكاشير بنفسه (الصنف، الكمية، السعر).
        combos: مثل _sell_lines، والترتيب داخل extra_lines.
        """
        order.action_confirm()
        order_lines = [(line.product_id, line.product_uom_qty, line.price_unit, line) for line in order.order_line]
        return self._sell_lines(
            order.partner_id, self.cash, order_lines + [(*line, None) for line in extra_lines], order,
            combos={len(order_lines) + piece: len(order_lines) + combo for piece, combo in (combos or {}).items()})

    def _sell_lines(self, partner, method, lines, sale_order=None, invoice=False, refund_of=None, combos=None,
                    refunded_lines=None):
        """يرسل طلبًا للسيرفر بالشكل نفسه الذي ترسله شاشة الكاشير، ومعه ضريبة الصنف.
        lines: (الصنف، الكمية، السعر، سطر أمر البيع). None مكان السطر: صنف أضافه الكاشير بنفسه مع أمر البيع.
        method=None: الطلب محفوظ ولم يُدفع بعد.
        combos: {ترتيب سطر الصنف: ترتيب سطر الكومبو الذي هو جزء منه}.
        refunded_lines: السطر الذي يرجعه كل سطر. وبدونها نبحث عنه بالصنف في refund_of.
        """
        uuid, untaxed, total = str(uuid4()), 0, 0
        sign = -1 if refund_of else 1                      # شاشة الكاشير ترسل قيم سطور المرتجع موجبة
        commands, uuids = [], [str(uuid4()) for _line in lines]
        for index, (product, qty, price, order_line) in enumerate(lines):
            refunded_line = refunded_lines[index] if refunded_lines else refund_of and refund_of.lines.filtered(
                lambda line: line.product_id == product)
            taxed_line = order_line or refunded_line
            taxes = taxed_line.tax_ids if taxed_line else self.product.taxes_id
            amounts = taxes.compute_all(price, quantity=qty, product=product, partner=partner)
            untaxed += amounts['total_excluded']
            total += amounts['total_included']
            commands.append(Command.create({
                'product_id': product.id, 'qty': qty, 'price_unit': price, 'discount': 0,
                'price_subtotal': sign * amounts['total_excluded'],
                'price_subtotal_incl': sign * amounts['total_included'],
                'tax_ids': [Command.set(taxes.ids)], 'uuid': uuids[index],
                'sale_order_origin_id': sale_order and order_line is not None and sale_order.id,
                'sale_order_line_id': order_line.id if order_line else False,
                'refunded_orderline_id': refunded_line and refunded_line.id}))
        self.env['pos.order'].with_user(self.cashier).sync_from_ui([{
            'uuid': uuid, 'name': 'Order %s' % uuid, 'state': 'paid' if method else 'draft',
            'is_refund': bool(refund_of),
            'session_id': self.config.current_session_id.id, 'user_id': self.cashier.id, 'partner_id': partner.id,
            'to_invoice': invoice, 'sequence_number': 1,
            'amount_total': total, 'amount_paid': total if method else 0,
            'amount_tax': total - untaxed, 'amount_return': 0, 'lines': commands,
            # السطر الجديد لا رقم له بعد، فتربط الشاشة أصناف الكومبو بسطره الرئيسي بهذا الشكل.
            'relations_uuid_mapping': {'pos.order.line': {
                uuids[piece]: {'combo_parent_id': uuids[combo]} for piece, combo in (combos or {}).items()}},
            'payment_ids': [Command.create({'payment_method_id': method.id, 'amount': total})] if method else [],
        }])
        order = self.env['pos.order'].search([('uuid', '=', uuid)])
        self.assertEqual(order.state, 'paid' if method else 'draft')
        self.wholesale.invalidate_recordset()
        return order

    @classmethod
    def _combo(cls, name, price, *choices, **vals):
        return super()._combo(name, price, *choices, available_in_pos=True, **vals)

    def _change_payment(self, order, *payments):
        """الكاشير رجع إلى شاشة الدفع بعد التصديق وغيّر المدفوعات. payments: (طريقة الدفع، المبلغ)."""
        self.env['pos.order'].with_user(self.cashier).sync_from_ui([{
            'uuid': order.uuid, 'name': order.name, 'state': 'paid', 'session_id': self.session.id,
            'partner_id': order.partner_id.id, 'to_invoice': False, 'amount_return': 0, 'lines': [],
            'payment_ids': [Command.delete(payment.id) for payment in order.payment_ids] + [
                Command.create({'payment_method_id': method.id, 'amount': amount}) for method, amount in payments]}])
        self.wholesale.invalidate_recordset()

    def _pos_deposit(self, order, price, partner=None):
        """عربون نقدي يدفعه العميل في الكاشير على أمر بيع."""
        # أودو نفسه يشترط صلاحية المبيعات على الكاشير الذي يأخذ العربون.
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        return self._sell(
            partner or self.wholesale, 1, self.cash, price=price, sale_order=order,
            product=self.config.down_payment_product_id)

    def _screen_data(self, record):
        """السجل كما يصل إلى شاشة الكاشير."""
        data = self.session.with_user(self.cashier).load_data({'models': [record._name]})
        return next(row for row in data[record._name]['records'] if row['id'] == record.id)

    def _total_due(self):
        return round(sum(self._due(self.wholesale)), 2)

    def _close_session(self):
        session = self.config.current_session_id
        cash = sum(session.order_ids.payment_ids.filtered(
            lambda payment: payment.payment_method_id == self.cash).mapped('amount'))
        session.close_session_from_ui({self.cash.id: cash})
        self.assertEqual(session.state, 'closed')

    def _problem(self, amount, order=None, qty=0, paid=0, partner=None, pos_order=None):
        """ما تسأله شاشة الكاشير قبل الدفع. order: أمر بيع يحصّل منه qty قطعة قيمتها paid، أو عربونًا (qty=0).
        pos_order: طلب محفوظ من قبل ويعدّل الكاشير طريقة دفعه.
        """
        settled = [(order.id, qty and order.order_line.id, qty or 1, paid)] if order else []
        partner = self.wholesale if partner is None else partner
        return partner.with_user(self.cashier).get_pos_credit_problem(
            amount, self.config.id, settled, pos_order and pos_order.uuid)

    def _below_cost(self, order, *pos_lines, pos_order=None, by_hand=()):
        """ما تسأله الشاشة عن أسعار أمر بيع. pos_lines: (رقم سطر الأمر، الكمية، القيمة قبل الضريبة).
        by_hand: ما باعه الكاشير بيده بجانب الأمر (الصنف، الكمية، القيمة قبل الضريبة).
        """
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sold_by_hand = [[(product.id, *values) for product, *values in by_hand]] if by_hand else []
        return order.with_user(self.cashier).get_pos_below_cost_problem(
            pos_lines, pos_order and pos_order.uuid, *sold_by_hand)

    def _notes(self, order):
        return order.message_ids.filtered(lambda message: 'تم البيع من الكاشير رغم' in (message.body or ''))
