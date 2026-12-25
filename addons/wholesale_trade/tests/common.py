from odoo import fields
from odoo.fields import Command
from odoo.tests import TransactionCase, new_test_user
from odoo.tools import SQL

from ..report.customer_debt import AGES


class WholesaleCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.account_use_credit_limit = True
        cls.salesman = new_test_user(cls.env, login='trade_salesman', groups='sales_team.group_sale_salesman')
        cls.manager = new_test_user(cls.env, login='trade_manager', groups='sales_team.group_sale_manager')
        # مستخدمو المحلات غالبًا بلا بريد إلكتروني، ولا يجب أن يوقف ذلك البيع.
        (cls.salesman | cls.manager).email = False
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.dozen = cls.env.ref('uom.product_uom_dozen')
        # التكلفة 70، القطاعي 100، نص الجملة 90، الجملة 80. بدون ضرائب لتسهيل الحساب.
        cls.product = cls._product('زيت 1 لتر')
        cls.retail, cls.half, cls.wholesale = cls.env['res.partner'].create([
            {'name': 'عميل قطاعي', 'price_tier': 'retail'},
            {'name': 'عميل نص جملة', 'price_tier': 'half_wholesale'},
            {'name': 'عميل جملة', 'price_tier': 'wholesale'},
        ])

    @classmethod
    def _product(cls, name, **vals):
        return cls.env['product.product'].create({
            'name': name, 'type': 'consu', 'is_storable': True,
            'list_price': 100, 'half_wholesale_price': 90, 'wholesale_price': 80, 'standard_price': 70,
            'taxes_id': [Command.clear()], 'supplier_taxes_id': [Command.clear()], **vals})

    @classmethod
    def _combo(cls, name, price, *choices, **vals):
        """صنف كومبو. choices: لكل اختيار صنف واحد، أو أصناف يختار البائع واحدًا منها."""
        return cls.env['product.product'].create({
            'name': name, 'type': 'combo', 'list_price': price, 'taxes_id': [Command.clear()],
            'combo_ids': [Command.create({
                'name': products[0].name,
                'combo_item_ids': [Command.create({'product_id': product.id}) for product in products],
            }) for products in choices], **vals})

    @classmethod
    def _tax(cls, name, amount, kind='sale', included=False):
        """ضريبة نسبة مئوية لها حساب خاص، كضريبة القيمة المضافة.
        included: السعر المكتوب شامل الضريبة؟ None = حسب إعداد الشركة.
        """
        account = cls.env['account.account'].create({
            'name': name, 'code': 'T%05d' % cls.env['account.account'].search_count([]),
            'account_type': 'liability_current'})
        lines = [Command.create({'repartition_type': 'base'}),
                 Command.create({'repartition_type': 'tax', 'account_id': account.id})]
        return cls.env['account.tax'].create({
            'name': name, 'amount': amount, 'type_tax_use': kind,
            'price_include_override': included is not None and ('tax_included' if included else 'tax_excluded'),
            'invoice_repartition_line_ids': lines, 'refund_repartition_line_ids': lines})

    def _due(self, partner):
        """(فواتير لم تُدفع، بيع مؤكد لم يُفوتر) كما يحسبهما البرنامج لحد الائتمان.
        كل اختبار يسأل عن الدين يتأكد هنا أن شاشة ديون العملاء تعرض الرقم نفسه.
        """
        partner.invalidate_recordset()
        invoiced, uninvoiced = round(partner.credit, 2), round(partner.credit_to_invoice, 2)
        debt = self._debt(partner)
        if round(invoiced + uninvoiced, 2) > 0:
            self.assertEqual((debt.invoiced, debt.uninvoiced), (invoiced, uninvoiced))
            self.assertAlmostEqual(debt.total, invoiced + uninvoiced)
            self.assertAlmostEqual(sum(self._ages(debt).values()), invoiced, msg='أعمار الفواتير لا تساوي مجموعها')
        else:
            self.assertFalse(debt, 'عميل ليس عليه دين ظهر في شاشة الديون')
        return invoiced, uninvoiced

    def _debt(self, partner, user=None):
        """سطر العميل في شاشة ديون العملاء، محسوبًا من جديد."""
        self.env.invalidate_all()
        return self.env['wholesale.customer.debt'].with_user(user or self.manager).search(
            [('partner_id', '=', partner.id)])

    def _ages(self, debt):
        """{خانة العمر: المبلغ}"""
        return {age: debt[age] for age in AGES}

    def _order(self, partner, qty=1, user=None, **line_vals):
        return self.env['sale.order'].with_user(user or self.salesman).create({
            'partner_id': partner.id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': qty, **line_vals})],
        })

    def _combo_order(self, combo, qty=1, partner=None, lines=(), **line_vals):
        """طلب كومبو، ومعه سطور أخرى."""
        order = self.env['sale.order'].with_user(self.salesman).create({
            'partner_id': (partner or self.retail).id})
        self._add_combo(order, combo, qty, **line_vals)
        order.order_line = [Command.create(line) for line in lines]
        return order

    def _add_combo(self, order, combo, qty=1, **line_vals):
        """سطر رئيسي للكومبو، ثم سطر لأول صنف من كل اختيار. وأودو يوزّع عليها سعره."""
        line_vals = {'order_id': order.id, 'product_uom_qty': qty, **line_vals}
        combo_line = order.order_line.create({'product_id': combo.id, **line_vals})
        order.order_line.create([
            {'product_id': item.product_id.id, 'combo_item_id': item.id, 'linked_line_id': combo_line.id, **line_vals}
            for item in combo.combo_ids.mapped(lambda choice: choice.combo_item_ids[0])])
        return combo_line

    def _discount(self, order, percent):
        """زر "خصم" على الطلب كله. مثال: 0.03 = 3%."""
        self.env['sale.order.discount'].create({
            'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': percent,
        }).action_apply_discount()

    def _buy(self, qty, price, uom=None, taxes=None, **line_vals):
        """أمر شراء مؤكد ومستلم في المخزن."""
        purchase = self.env['purchase.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'مورد'}).id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_qty': qty, 'price_unit': price,
                'uom_id': (uom or self.unit).id, 'tax_ids': [Command.set(taxes.ids if taxes else [])],
                **line_vals})],
        })
        purchase.button_confirm()
        self._validate(purchase.picking_ids)
        return purchase

    def _supplier_bill(self, purchase, price=None):
        purchase.action_create_invoice()
        bill = purchase.invoice_ids
        bill.invoice_date = fields.Date.today()
        if price:
            bill.invoice_line_ids.price_unit = price
        bill.action_post()
        return bill

    def _validate(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')

    def _deliver(self, order, qty, backorder):
        # أودو يرفض التسليم الجزئي من مستخدم بلا بريد، فيسلّم مستخدم آخر.
        order = order.with_user(self.env.user)
        picking = order.picking_ids.filtered(lambda picking: picking.state not in ('done', 'cancel'))
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        picking.with_context(
            skip_backorder=True, picking_ids_not_to_backorder=[] if backorder else picking.ids).button_validate()
        self.assertEqual(picking.state, 'done')
        return picking

    def _return_goods(self, picking, qty):
        """زر "إرجاع" في التسليم. ولو ضُغط في المرتجع نفسه، فالبضاعة تخرج للعميل من جديد."""
        goods_back = self.env['stock.picking'].browse(picking.action_return()['res_id'])
        goods_back.move_ids.product_uom_qty = qty
        self._validate(goods_back)

    def _invoice(self, order, qty=None):
        invoice = order.sudo()._create_invoices()
        if qty:
            invoice.invoice_line_ids.quantity = qty
        invoice.action_post()
        return invoice

    def _refund(self, invoice, qty, price=None):
        refund = invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
        refund.invoice_line_ids.quantity = qty
        if price:
            refund.invoice_line_ids.price_unit = price
        refund.action_post()

    def _correct(self, invoice):
        """زر "عكس وإنشاء الفاتورة". البديل يبقى مسودة."""
        self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'journal_id': invoice.journal_id.id}).modify_moves()

    def _deposit(self, order, percent):
        """فاتورة عربون بنسبة من الطلب، مرحّلة ولم تُدفع."""
        before = order.sudo().invoice_ids
        self.env['sale.advance.payment.inv'].with_context(
            active_model='sale.order', active_ids=order.ids).create({
                'advance_payment_method': 'percentage', 'amount': percent}).create_invoices()
        deposit = order.sudo().invoice_ids - before
        deposit.action_post()
        return deposit

    def _pay(self, invoice, amount=None):
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})
        if amount:
            wizard.amount = amount
        wizard.action_create_payments()


class OrderStepsCommon(WholesaleCommon):
    """خطوات المكتب على أمر بيع من 10 قطع بـ 80، ودين العميل بعدها."""

    # الاختبار كله يحدث في لحظة واحدة، والبرنامج يعرف ترتيب الخطوات من هذه الأوقات.
    TIMES = {'account_move': 'create_date', 'stock_move': 'date'}
    # سُلّم 5 وفُوترت، ثم رجعت وصدر بها إشعار دائن: عليه الخمسة الباقية فقط.
    HALF_CAME_BACK = 'deliver 5', 'invoice 5', 'take_back 5', 'credit 5', (0, 400)

    def _assert_debts(self, *steps):
        """ينفذ الخطوات بالترتيب لعميل جديد، وبين كل خطوتين ساعة. الخطوة 'deliver 5' = _step_deliver(5).
        والرقمان (0, 400) = الدين المتوقع هنا: (فواتير لم تُدفع، بيع مؤكد لم يُفوتر).
        """
        self.customer = self.wholesale.copy()
        order = self._order(self.customer, qty=10)
        order.action_confirm()
        self.order = order.with_user(self.env.user)
        done = []
        for step in steps:
            if isinstance(step, tuple):
                self.assertEqual(self._due(self.customer), step, 'بعد: %s' % ', '.join(done))
                continue
            self._an_hour_passes()
            name, *numbers = step.split()
            getattr(self, '_step_%s' % name)(*map(int, numbers))
            done.append(step)

    def _an_hour_passes(self):
        self.env.flush_all()
        for table, column in self.TIMES.items():
            self.env.cr.execute(SQL(
                "UPDATE %(table)s SET %(column)s = %(column)s - INTERVAL '1 hour'",
                table=SQL.identifier(table), column=SQL.identifier(column)))
        self.env.invalidate_all()

    def _last_picking(self, kind):
        return self.order.picking_ids.filtered(
            lambda picking: picking.state == 'done' and picking.picking_type_code == kind).sorted('id')[-1:]

    def _last_invoice(self):
        return self.order.invoice_ids.filtered(lambda move: move.move_type == 'out_invoice').sorted('id')[-1:]

    def _step_deliver(self, qty):
        self._deliver(self.order, qty, backorder=True)

    def _step_take_back(self, qty):
        self._return_goods(self._last_picking('outgoing'), qty)

    def _step_deliver_again(self, qty):
        """خرج ما رجع نفسه من جديد."""
        self._return_goods(self._last_picking('incoming'), qty)

    def _step_exchange(self, qty):
        """زر "استبدال" في المرتجع: يخرج بدل ما رجع."""
        picking = self.env['stock.picking'].browse(self._last_picking('incoming').action_exchange()['res_id'])
        self.assertEqual(picking.move_ids.product_uom_qty, qty)
        self._validate(picking)

    def _step_invoice(self, qty):
        self._invoice(self.order, qty)

    def _step_credit(self, qty, price=None):
        """إشعار دائن عادي من آخر فاتورة."""
        self._refund(self._last_invoice(), qty, price)

    def _step_correct(self):
        self._correct(self._last_invoice())

    def _step_post_the_draft(self):
        self._last_invoice().action_post()
