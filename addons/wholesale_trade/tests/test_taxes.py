from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestTaxes(WholesaleCommon):
    """نفس قواعد البرنامج، ومعها ضريبة القيمة المضافة 14%."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vat = cls._tax('ق.م 14%', 14)                              # تُضاف على السعر
        cls.vat_included = cls._tax('ق.م 14% شاملة', 14, included=True)  # السعر شامل الضريبة
        cls.product.taxes_id = cls.vat

    def _confirmed(self, qty, **line_vals):
        order = self._order(self.wholesale, qty=qty, **line_vals)
        order.action_confirm()
        return order

    def _statement(self):
        return self.env['wholesale.customer.statement'].with_user(self.manager).create(
            {'partner_id': self.wholesale.id})._get_statement()

    # ------------------------------------------------------------ السعر والفاتورة

    def test_vat_is_added_to_the_tier_price(self):
        order = self._confirmed(3)
        self.assertEqual(order.order_line.price_unit, 80)
        self.assertEqual((order.amount_untaxed, order.amount_tax, order.amount_total), (240, 33.6, 273.6))
        invoice = self._invoice(order)
        self.assertEqual((invoice.amount_untaxed, invoice.amount_tax, invoice.amount_total), (240, 33.6, 273.6))
        self._pay(invoice)
        self.assertEqual(self._due(self.wholesale), (0, 0))

    def test_vat_included_keeps_the_written_price(self):
        """العميل يدفع 80 بالضبط، والضريبة تُستخرج منها."""
        self.product.taxes_id = self.vat_included
        order = self._confirmed(3)
        self.assertEqual(order.order_line.price_unit, 80)
        self.assertEqual((order.amount_untaxed, order.amount_tax, order.amount_total), (210.53, 29.47, 240))
        self.assertEqual(self._invoice(order).amount_total, 240)

    def test_dozen_with_vat_included(self):
        self.product.taxes_id = self.vat_included
        order = self._confirmed(2, product_uom_id=self.dozen.id)
        self.assertEqual((order.order_line.price_unit, order.amount_total), (960, 1920))

    def test_exempt_customer_does_not_pay_the_included_vat(self):
        """عميل معفى: تُطرح الضريبة من السعر الشامل، ولا يدفعها ولا نبيع له بأقل من التكلفة بدون تنبيه."""
        self.product.taxes_id = self.vat_included
        exempt = self._tax('معفى', 0)
        self.wholesale.property_account_position_id = self.env['account.fiscal.position'].create({'name': 'معفى'})
        exempt.fiscal_position_ids = self.wholesale.property_account_position_id
        exempt.original_tax_ids = self.vat_included
        order = self._order(self.wholesale, qty=10)
        self.assertEqual(order.order_line.tax_ids, exempt)
        self.assertEqual((round(order.order_line.price_unit, 2), order.amount_total), (70.18, 701.75))
        order.action_confirm()                                         # 70.18 أعلى من التكلفة 70
        self.product.standard_price = 71
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            self._confirmed(1)

    # ------------------------------------------------------------ البيع تحت التكلفة

    def test_vat_does_not_hide_selling_below_cost(self):
        """69 + الضريبة = 78.66، وهي أعلى من التكلفة 70، لكن الضريبة ليست ربحًا."""
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            self._confirmed(1, price_unit=69)
        self.assertEqual(self._confirmed(1, price_unit=70).state, 'sale')

    def test_below_cost_with_vat_included(self):
        """79.80 شاملة = 70 بدون ضريبة، وهي التكلفة بالضبط."""
        self.product.taxes_id = self.vat_included
        for qty in (1, 7, 1000):
            with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
                self._confirmed(qty, price_unit=79.7)
            self.assertEqual(self._confirmed(qty, price_unit=79.8).state, 'sale')

    def test_below_cost_after_discount_with_vat_included(self):
        self.product.taxes_id = self.vat_included
        self.assertEqual(self._confirmed(10, price_unit=100, discount=20).state, 'sale')    # 80
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            self._confirmed(10, price_unit=100, discount=21)                                 # 79

    def test_withholding_does_not_look_like_a_loss(self):
        """خصم 1% من المنبع يقلل ما يدفعه العميل، ولا يقلل سعر البيع."""
        withholding = self._tax('خصم 1%', -1)
        self.product.taxes_id = self.vat + withholding
        order = self._confirmed(10, price_unit=70)
        self.assertEqual((order.amount_untaxed, order.amount_total), (700, 791))             # 700 + 98 - 7
        self._invoice(order)
        self.assertEqual(self._due(self.wholesale), (791, 0))
        self.assertEqual(self._statement()['closing'], 791)

    # ------------------------------------------------------------ حد الائتمان

    def test_credit_limit_includes_vat(self):
        self.wholesale.credit_limit = 911.99
        order = self._order(self.wholesale, qty=10)                    # 800 + 112
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            order.action_confirm()
        self.wholesale.credit_limit = 912
        order.action_confirm()
        self.assertEqual(self._due(self.wholesale), (0, 912))
        invoice = self._invoice(order)
        self.assertEqual(self._due(self.wholesale), (912, 0))
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            self._confirmed(1)
        self._pay(invoice, 91.2)                                       # ثمن قطعة واحدة بالضريبة
        self.assertEqual(self._confirmed(1).state, 'sale')

    def test_returned_goods_free_the_limit_with_vat(self):
        invoice = self._invoice(self._confirmed(10))
        self._refund(invoice, 5)
        self.assertEqual(self._due(self.wholesale), (456, 0))

    def test_partial_invoice_and_return_with_vat(self):
        """فوترنا 6 من 10 ورجع 2: عليه 4 مفوترة و4 لم تُفوتر، والقطعة بـ 91.20."""
        order = self._confirmed(10)
        invoice = order.sudo()._create_invoices()
        invoice.invoice_line_ids.quantity = 6
        invoice.action_post()
        self._refund(invoice, 2)
        self.assertEqual(self._due(self.wholesale), (364.8, 364.8))

    def test_debt_is_the_same_before_and_after_invoicing(self):
        """كسور القروش: الدين يبقى إجمالي الطلب قبل الفاتورة وبعدها.
        مع التقريب الإجمالي (ليس الافتراضي) يجمع أودو السطور بعد تقريبها، فقد يزيد قرشًا قبل الفاتورة.
        """
        for method, piasters in (('round_per_line', 0), ('round_globally', 0.01)):
            for taxes in (self.vat, self.vat_included):
                with self.subTest(method=method, tax=taxes.name):
                    self.env.company.tax_calculation_rounding_method = method
                    self.product.taxes_id = taxes
                    customer = self.env['res.partner'].create({'name': 'عميل كسور', 'price_tier': 'wholesale'})
                    order = self.env['sale.order'].with_user(self.salesman).create({
                        'partner_id': customer.id,
                        'order_line': [Command.create({
                            'product_id': self.product.id, 'product_uom_qty': qty, 'price_unit': price})
                            for qty, price in ((3, 81.37), (7, 83.33), (1, 80.01), (11, 85.55), (1, 80.04))]})
                    customer.credit_limit = order.amount_total         # الحد يساوي الطلب بالضبط
                    order.action_confirm()
                    credit, to_invoice = self._due(customer)
                    self.assertEqual(credit, 0)
                    self.assertAlmostEqual(to_invoice, order.amount_total, delta=piasters + 0.001)
                    invoice = self._invoice(order)
                    self.assertEqual(invoice.amount_total, order.amount_total)
                    self.assertEqual(self._due(customer), (order.amount_total, 0))
                    self._pay(invoice)
                    self.assertEqual(self._due(customer), (0, 0))

    def test_deposit_is_not_counted_twice(self):
        """عربون 30% بفاتورة: الدين الكلي يظل قيمة الطلب، ثم ينقص بما دُفع."""
        order = self._confirmed(10)                                    # 912
        deposit = self._deposit(order, 30)
        self.assertEqual(deposit.amount_total, 273.6)
        self.assertEqual(sum(self._due(self.wholesale)), 912)
        self._pay(deposit)
        self.assertEqual(sum(self._due(self.wholesale)), 638.4)
        final = order.sudo()._create_invoices(final=True)
        final.action_post()
        self.assertEqual(final.amount_total, 638.4)
        self.assertEqual(self._due(self.wholesale), (638.4, 0))

    def test_corrected_invoice_is_not_a_return(self):
        """فاتورة 4 قطع فيها غلطة، فضغط المحاسب "عكس وإنشاء فاتورة". البضاعة لم ترجع: الدين 912 طول الوقت."""
        order = self._confirmed(10)
        invoice = order.sudo()._create_invoices()
        invoice.invoice_line_ids.quantity = 4
        invoice.action_post()
        self.env['account.move.reversal'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({
                'journal_id': invoice.journal_id.id}).modify_moves()
        self.assertEqual(self._due(self.wholesale), (0, 912))          # البديل ما زال مسودة
        (order.sudo().invoice_ids - invoice).filtered(lambda move: move.state == 'draft').action_post()
        self.assertEqual(self._due(self.wholesale), (364.8, 547.2))

    def test_draft_invoice_keeps_the_debt(self):
        """خصم 5% على مسودة فاتورة: قبل ترحيلها يظل الطلب كله على العميل، ثم تُحسب الفاتورة."""
        invoice = self._confirmed(10).sudo()._create_invoices()
        invoice.invoice_line_ids.discount = 5
        self.assertEqual(self._due(self.wholesale), (0, 912))
        invoice.action_post()
        self.assertEqual(self._due(self.wholesale), (866.4, 0))

    def test_goods_taken_back_in_the_same_order(self):
        """10 قطع جديدة وقطعتان راجعتان في طلب واحد: 912 - 182.40."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -2})]
        order.action_confirm()
        self.assertEqual(self._due(self.wholesale), (0, 729.6))
        order.sudo()._create_invoices(final=True).action_post()
        self.assertEqual(self._due(self.wholesale), (729.6, 0))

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

    def test_deposit_bigger_than_the_invoice(self):
        """عربون 456 دُفع، ثم سُلّمت 4 قطع (364.80): أودو يصدر إشعار دائن بالفرق، وفيه بضاعة خرجت ولم ترجع."""
        self.product.invoice_policy = 'delivery'
        order = self._confirmed(10)
        self._pay(self._deposit(order, 50))
        self._deliver(order, 4, backorder=True)
        invoice = order.with_user(self.env.user)._create_invoices(final=True)
        self.assertEqual((invoice.move_type, invoice.amount_total), ('out_refund', 91.2))
        invoice.action_post()
        self.assertEqual(self._due(self.wholesale), (-91.2, 547.2))    # 912 - 456

    def _return_goods(self, picking, qty):
        goods_back = self.env['stock.picking'].browse(picking.action_return()['res_id'])
        goods_back.move_ids.product_uom_qty = qty
        self._validate(goods_back)

    def test_return_between_two_deliveries(self):
        """صنف يُفوتر حسب المسلَّم: سُلّم 6 وفُوترت، ورجع 2 بإشعار دائن، ثم سُلّم الباقي 4. معه 8 لم يدفعها."""
        self.product.invoice_policy = 'delivery'
        order = self._confirmed(10)
        picking = self._deliver(order, 6, backorder=True)
        invoice = self._invoice(order)
        self._return_goods(picking, 2)
        self._refund(invoice, 2)
        self.assertEqual(self._due(self.wholesale), (364.8, 364.8))
        self._deliver(order, 4, backorder=False)
        self.assertEqual(self._due(self.wholesale), (364.8, 364.8))

    def test_order_closed_with_less_or_more_goods(self):
        """صنف يُفوتر حسب المسلَّم: طلب 10 قطع وخرج 8 أو 12 وانتهى التسليم. الدين ما خرج فعلًا."""
        self.product.invoice_policy = 'delivery'
        for qty, total in ((8, 729.6), (12, 1094.4)):
            with self.subTest(delivered=qty):
                order = self._confirmed(10)
                self.assertEqual(self._due(self.wholesale), (0, 912))
                picking = self._deliver(order, qty, backorder=False)
                self.assertEqual(self._due(self.wholesale), (0, total))
                self._pay(self._invoice(order))
                self.assertEqual(self._due(self.wholesale), (0, 0))
                picking.action_return()                                # فتح شاشة الإرجاع ولم يكملها
                self.assertEqual(self._due(self.wholesale), (0, 0))
                self._return_goods(picking, 2)
                self.assertEqual(self._due(self.wholesale), (0, 0))    # رجعت قطعتان، ولم يصدر إشعار الدائن بعد

    # ------------------------------------------------------------ كشف الحساب

    def test_statement_with_vat(self):
        invoice = self._invoice(self._confirmed(10))                   # 912
        self._pay(invoice, 300)
        self._refund(invoice, 1)                                       # 91.20
        statement = self._statement()
        self.assertEqual((statement['debit'], round(statement['credit'], 2)), (912, 391.2))
        self.assertEqual(round(statement['closing'], 2), 520.8)
        self.assertEqual(self._due(self.wholesale)[0], 520.8)

    def test_order_with_taxed_and_exempt_products(self):
        """شوال دقيق معفى مع زيت خاضع للضريبة في نفس الطلب."""
        flour = self._product('دقيق', taxes_id=[Command.set(self._tax('معفى', 0).ids)])
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': flour.id, 'product_uom_qty': 10})]
        order.action_confirm()
        self.assertEqual((order.amount_untaxed, order.amount_tax, order.amount_total), (1600, 112, 1712))
        self._invoice(order)
        self.assertEqual(self._due(self.wholesale), (1712, 0))

    # ------------------------------------------------------------ التكلفة

    def test_recoverable_vat_is_not_part_of_the_cost(self):
        self._buy(10, 75, taxes=self._tax('مشتريات 14%', 14, 'purchase'))
        self.assertEqual(self.product.standard_price, 75)

    def test_recoverable_vat_included_in_the_supplier_price(self):
        self._buy(10, 85.5, taxes=self._tax('مشتريات 14% شاملة', 14, 'purchase', included=True))
        self.assertEqual(self.product.standard_price, 75)

    def test_company_setting_for_included_prices(self):
        """اختيار "الأسعار: شامل الضريبة" في الإعدادات يسري على البيع والشراء معًا."""
        self.env.company.account_price_include = 'tax_included'
        sale, purchase = self._tax('بيع 14%', 14, included=None), self._tax('شراء 14%', 14, 'purchase', included=None)
        self.product.taxes_id = sale
        self._buy(10, 85.5, taxes=purchase)                            # 75 + 10.50
        self.assertEqual(self.product.standard_price, 75)
        order = self._confirmed(1, price_unit=85.5)
        self.assertEqual((order.amount_untaxed, order.amount_total), (75, 85.5))
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            self._confirmed(1)                                         # 80 شاملة = 70.18

    def test_unregistered_trader_pays_the_vat_from_his_pocket(self):
        """تاجر غير مسجل في الضريبة لا يستردها، فيكتب سعر الشراء شاملًا: 70 + 9.80. والبيع بـ 79 خسارة."""
        self.product.taxes_id = False
        purchase = self._buy(10, 79.8)
        self._supplier_bill(purchase)
        self.assertEqual(self.product.standard_price, 79.8)
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            self._confirmed(1, price_unit=79)
        self.assertEqual(self._confirmed(1).state, 'sale')             # سعر الجملة 80

    def test_supplier_bill_with_vat(self):
        """فاتورة المورد بنفس السعر لا تغيّر التكلفة، وبسعر آخر تغيّرها. والضريبة خارج الحساب."""
        tax = self._tax('مشتريات 14%', 14, 'purchase')
        purchase = self._buy(10, 70, taxes=tax)
        self._supplier_bill(purchase)
        self.assertEqual(self.product.standard_price, 70)
        self.product = self._product('زيت 2 لتر')
        bill = self._supplier_bill(self._buy(10, 70, taxes=tax), price=95)
        self.assertEqual((bill.amount_untaxed, bill.amount_tax), (950, 133))
        self.assertEqual(self.product.standard_price, 95)

    def test_supplier_discount_lowers_the_cost(self):
        self._buy(10, 100, taxes=self._tax('مشتريات 14%', 14, 'purchase'), discount=10)
        self.assertEqual(self.product.standard_price, 90)
