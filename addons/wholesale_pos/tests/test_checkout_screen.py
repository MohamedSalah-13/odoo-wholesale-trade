from contextlib import suppress
from unittest import SkipTest

from odoo.fields import Command
from odoo.tests import HttpCase, new_test_user, tagged

from .common import WholesalePosCommon

RETURN_TOO_HIGH = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'


@tagged('post_install', '-at_install')
class TestCheckoutScreen(WholesalePosCommon, HttpCase):
    """شاشة الكاشير في متصفح حقيقي: هل ما زال أودو يستدعي كود static/src بعد آخر تحديث له؟
    الخطوات في static/tests/tours/checkout_tour.js. والحسابات نفسها تختبرها الملفات الأخرى.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.session = None                          # HttpCase يستخدم الاسم نفسه لجلسة المتصفح، لا لوردية الكاشير
        cls.pos_manager = new_test_user(
            cls.env, login='trade_pos_manager', groups='base.group_user,point_of_sale.group_pos_manager')
        cls.sugar = cls._product(
            'سكر 1 كيلو', list_price=50, half_wholesale_price=45, wholesale_price=40, standard_price=30,
            available_in_pos=True)

    def start_tour(self, *args, **kwargs):
        """أول فتح لـ Chrome قد يأخذ دقيقة على جهاز بطيء، وأودو ينتظره 10 ثوانٍ ثم يتخطى الاختبار دون أن يفشل."""
        for _attempt in range(6):
            with suppress(SkipTest):
                return super().start_tour(*args, **kwargs)
        self.fail('لم يفتح Chrome. شغّل الاختبارات بهذا الأمر: docker compose run --rm tests')

    def _run_tour(self, name, user=None):
        """يعيد الطلبات التي تم بيعها فعلًا."""
        self.start_tour('/pos/ui/%s' % self.config.id, name, login=(user or self.cashier).login, timeout=180)
        return self.config.current_session_id.order_ids.filtered(lambda order: order.state != 'draft')

    def _lines(self, order):
        return [(line.product_id, line.qty, round(line.price_unit, 2)) for line in order.lines]

    def test_customer_price(self):
        order = self._run_tour('wholesale_customer_price')
        self.assertEqual(self._lines(order), [(self.product, 1, 80), (self.sugar, 12, 40)])

    def test_customer_price_with_preset_pricelist(self):
        """نوع الطلب "توصيل" وله قائمة أسعار خاصة: أودو لا يعيد التسعير عند تغيير العميل."""
        pricelist = self.env['product.pricelist'].create({'name': 'أسعار التوصيل'})
        preset = self.env['pos.preset'].create({'name': 'توصيل', 'pricelist_id': pricelist.id})
        self.config.write({
            'use_presets': True, 'default_preset_id': preset.id, 'available_preset_ids': [Command.set(preset.ids)]})
        order = self._run_tour('wholesale_customer_price')
        self.assertEqual(self._lines(order), [(self.product, 1, 80), (self.sugar, 12, 40)])

    def test_typed_price(self):
        order = self._run_tour('wholesale_typed_price')
        self.assertEqual(self._lines(order), [(self.product, 1, 85), (self.sugar, 1, 45)])

    def test_cashier_below_cost(self):
        order = self._run_tour('wholesale_cashier_below_cost')
        self.assertEqual(self._lines(order), [(self.product, 1, 75)])
        self.assertFalse(self._notes(order))

    def test_manager_approval(self):
        self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})
        order = self._run_tour('wholesale_manager_approval', self.pos_manager)
        self.assertEqual(order.amount_total, 15)                       # 2 × 60 - 55 - 50
        # ما رآه المدير في الشاشة هو ما سجّله السيرفر.
        for problem in ('أقل من التكلفة: زيت 1 لتر', 'سعر بيعها للعميل: سكر 1 كيلو', 'موافقة المدير: توصيل'):
            self.assertIn(problem, self._notes(order).body)

    def test_cashier_edit_payment(self):
        self.assertEqual(self._run_tour('wholesale_cashier_edit_payment').amount_total, 100)

    def test_cashier_credit_limit(self):
        """الحد 500. بيع آجل بـ 400 يتم، وبعده بـ 160 يُمنع."""
        self.wholesale.credit_limit = 500
        order = self._run_tour('wholesale_cashier_credit_limit')
        self.assertEqual(order.payment_ids.mapped(lambda payment: (payment.payment_method_id, payment.amount)),
                         [(self.on_account, 400)])
        self.assertEqual(self._total_due(), 400)

    def test_cashier_fast_payment(self):
        """الدفع بضغطة واحدة: الدفعة التي مُنعت لا تبقى على الطلب."""
        self.config.write({'use_fast_payment': True, 'fast_payment_method_ids': [Command.set(self.cash.ids)]})
        order = self._run_tour('wholesale_cashier_fast_payment')
        self.assertEqual(order.payment_ids.mapped('amount'), [75])

    def test_cashier_quotation_below_cost(self):
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self._order(self.wholesale, qty=10, price_unit=60)
        self.assertFalse(self._run_tour('wholesale_cashier_quotation_below_cost'))

    def test_cashier_quotation_with_combo(self):
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        offer = self._combo('عرض رمضان', 104, self.product, self.sugar)
        quotation = self._combo_order(offer, 2)
        order = self._run_tour('wholesale_cashier_quotation_combo')
        self.assertEqual(self._lines(order), [(offer, 2, 0), (self.product, 2, 69.33), (self.sugar, 2, 31)])
        self.assertEqual(order.lines.sale_order_line_id, quotation.order_line)
        self.assertFalse(order.lines.combo_parent_id)
        self.assertEqual(quotation.state, 'sale')
        self.assertFalse(self._notes(order))

    def test_cashier_order_turned_into_a_return(self):
        """10 زيت بـ 100 وخصم 20% على الأمر. حوّلها الكاشير إلى راجع: يأخذ العميل 800، لا 1200."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sale_order = self._order(self.retail, qty=10)
        self._discount(sale_order, 0.2)
        discount = sale_order.order_line[-1].product_id.sudo()
        discount.name = 'خصم'
        sale_order.action_confirm()
        order = self._run_tour('wholesale_cashier_order_turned_into_a_return')
        self.assertEqual(self._lines(order), [(self.product, -10, 100), (discount, -1, -200)])
        self.assertEqual(order.lines.sale_order_line_id, sale_order.order_line)
        self.assertEqual(order.amount_total, -800)
        self.assertFalse(self._notes(order))

    def test_cashier_return_beside_a_discounted_order(self):
        """أمر فيه 10 زيت بـ 100 وخصم 20%، وأضاف الكاشير 9 راجعة بـ 100: يخرج العميل بقطعة ومعها 100. ثم بـ 80."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sale_order = self._order(self.retail, qty=10)
        self._discount(sale_order, 0.2)
        discount = sale_order.order_line[-1].product_id.sudo()
        discount.name = 'خصم'
        sale_order.action_confirm()
        order = self._run_tour('wholesale_cashier_return_beside_a_discounted_order')
        self.assertEqual(self._lines(order), [(self.product, -9, 80), (self.product, 10, 100), (discount, 1, -200)])
        self.assertEqual(order.lines[1:].sale_order_line_id, sale_order.order_line)
        self.assertFalse(order.lines[0].sale_order_origin_id)
        self.assertFalse(self._notes(order))

    def test_manager_return_beside_a_discounted_order(self):
        """100 زيت جديدة و50 راجعة في الأمر، وخصم 20% على الفرق: 80 للقطعة. ومعها 40 راجعة بيد المدير بـ 90."""
        self.pos_manager.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sale_order = self._order(self.retail, qty=100)
        sale_order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -50})]
        self._discount(sale_order, 0.2)
        sale_order.order_line[-1].product_id.sudo().name = 'خصم'
        order = self._run_tour('wholesale_manager_return_beside_a_discounted_order', self.pos_manager)
        self.assertEqual(order.amount_total, 400)                      # 10000 - 5000 - 1000 - 3600
        # ما رآه المدير في الشاشة هو ما سجّله السيرفر.
        self.assertIn(RETURN_TOO_HIGH % self.product.name, self._notes(order).body)

    def test_cashier_sale_beside_a_return_order(self):
        """أمر فيه 90 زيت راجعة بـ 80، وباع الكاشير بيده 100 بـ 70: يخرج العميل بـ 10 قطع ومعها 200. ثم بـ 80."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sale_order = self._order(self.wholesale, qty=-90)
        sale_order.action_confirm()
        order = self._run_tour('wholesale_cashier_sale_beside_a_return_order')
        self.assertEqual(self._lines(order), [(self.product, 100, 80), (self.product, -90, 80)])
        self.assertFalse(order.lines[0].sale_order_origin_id)
        self.assertEqual(order.lines[1].sale_order_line_id, sale_order.order_line)
        self.assertFalse(self._notes(order))

    def test_manager_combo_beside_a_return_order(self):
        """أمر فيه 3 زيت راجعة بـ 100، وباع المدير بيده كومبو فيه زيت بـ 86.4: يخرج العميل بالكومبو ومعه 84 جنيهًا."""
        self.pos_manager.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self._offer()
        self._order(self.retail, qty=-3).action_confirm()
        order = self._run_tour('wholesale_manager_combo_beside_a_return_order', self.pos_manager)
        self.assertEqual(order.amount_total, -84)
        # ما رآه المدير في الشاشة هو ما سجّله السيرفر.
        self.assertIn(RETURN_TOO_HIGH % self.product.name, self._notes(order).body)

    def test_cashier_deposit_over_limit(self):
        """عربون 10% على عرض سعر بـ 800: الباقي يصبح دينًا فوق الحد (500)."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.wholesale.credit_limit = 500
        self._order(self.wholesale, qty=10)
        self.assertFalse(self._run_tour('wholesale_cashier_deposit_over_limit'))

    def test_cashier_refund_old_receipt(self):
        """اشترى زيتين بـ 100 في وردية سابقة، ثم أصبح سعره 80 (جملة). زيت من الإيصال يرجع بـ 100 كما دفعه."""
        receipt = self._sell(self.retail, 2, self.cash, price=100)
        self._close_session()
        self.config.open_ui()
        self.config.current_session_id.set_opening_control(0, '')
        self.retail.price_tier = 'wholesale'
        refund = self._run_tour('wholesale_cashier_refund_old_receipt')
        self.assertEqual(self._lines(refund), [(self.product, -1, 100)])
        self.assertEqual(refund.lines.refunded_orderline_id, receipt.lines)
        self.assertEqual(refund.payment_ids.mapped('amount'), [-100])
        self.assertFalse(self._notes(refund))

    def _discounted_receipt(self):
        """10 زيت بـ 100 وخصم 20% على أمر البيع، ومعها سكر أضافه الكاشير بـ 50: دفع العميل 850."""
        sale_order = self._order(self.retail, qty=10)
        self._discount(sale_order, 0.2)
        oil, discount = sale_order.order_line
        discount.product_id.sudo().name = 'خصم'
        sale_order.action_confirm()
        receipt = self._sell_lines(self.retail, self.cash, [
            (self.product, 10, 100, oil), (discount.product_id, 1, -200, discount), (self.sugar, 1, 50, None),
        ], sale_order)
        self.assertEqual(receipt.amount_total, 850)
        return receipt

    def test_cashier_refund_discounted_receipt(self):
        """رجع الزيت كله بلا سطر الخصم فيأخذ العميل 1000، ويُمنع. ثم رجع معه سطر الخصم فيأخذ 800."""
        receipt = self._discounted_receipt()
        refund = self._run_tour('wholesale_cashier_refund_discounted_receipt') - receipt
        self.assertEqual(refund.lines.refunded_orderline_id, receipt.lines[:2])
        self.assertEqual([line.qty for line in refund.lines], [-10, -1])
        self.assertEqual(refund.amount_total, -800)
        self.assertFalse(self._notes(refund))

    def test_cashier_refund_discounted_receipt_in_parts(self):
        """السكر بلا خصم. ثم 3 زيت مع 0.3 من الخصم، ثم 2 مع باقي الخصم كله، ثم 5 بلا خصم لأنه رجع من قبل."""
        receipt = self._discounted_receipt()
        refunds = (self._run_tour('wholesale_cashier_refund_in_parts') - receipt).sorted('id')
        self.assertEqual([[(line.product_id, line.qty) for line in refund.lines] for refund in refunds], [
            [(self.sugar, -1)],
            [(self.product, -3), (receipt.lines[1].product_id, -0.3)],
            [(self.product, -2), (receipt.lines[1].product_id, -0.7)],
            [(self.product, -5)]])
        self.assertEqual(sum(refunds.mapped('amount_total')), -850)
        self.assertFalse(self._notes(refunds))

    def test_manager_refund_discounted_receipt(self):
        """كومبو وخصم 12 بسطر توصيل. ما رآه المدير في الشاشة هو ما سجّله السيرفر."""
        offer = self._combo('عرض رمضان', 120, self.product, self.sugar)
        delivery = self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'available_in_pos': True, 'taxes_id': [Command.clear()]})
        receipt = self._sell_lines(self.retail, self.cash, [
            (offer, 1, 0, False), (self.product, 1, 80, False), (self.sugar, 1, 40, False),
            (delivery, 1, -12, False)], combos={1: 0, 2: 0})
        refund = self._run_tour('wholesale_manager_refund_discounted_receipt', self.pos_manager) - receipt
        self.assertEqual(refund.amount_total, -120)
        self.assertIn('أصناف راجعة بأكثر مما دفعه العميل بعد خصم الإيصال: عرض رمضان', self._notes(refund).body)

    def test_variant_price(self):
        """عصير بطعمين: السعر على الصنف كله، والتكلفة لكل طعم وحده."""
        flavour = self.env['product.attribute'].create({
            'name': 'الطعم', 'value_ids': [Command.create({'name': name}) for name in ('جوافة', 'مانجو')]})
        juice = self._product('عصير 1 لتر', available_in_pos=True).product_tmpl_id
        juice.attribute_line_ids = [Command.create({
            'attribute_id': flavour.id, 'value_ids': [Command.set(flavour.value_ids.ids)]})]
        guava, mango = juice.product_variant_ids
        guava.standard_price, mango.standard_price = 70, 85
        order = self._run_tour('wholesale_variant_price')
        self.assertEqual(self._lines(order), [(guava, 1, 90), (mango, 1, 90)])

    def test_lot_price(self):
        """صنف برقم تشغيلة: أودو يحسب سعره بكود آخر (pos_stock)، ولكل تشغيلة سطر."""
        # أودو نفسه يشترط صلاحية المخزون على الكاشير الذي يبيع برقم تشغيلة، وإلا رفض السيرفر حفظ البيع.
        self.cashier.group_ids += self.env.ref('stock.group_stock_user')
        tuna = self._product('تونة', tracking='lot', available_in_pos=True)
        order = self._run_tour('wholesale_lot_price')
        self.assertEqual(self._lines(order), [(tuna, 2, 90), (tuna, 1, 90)])
        self.assertEqual(order.lines.pack_lot_ids.mapped('lot_name'), ['T1', 'T2'])

    def test_weight_price(self):
        cheese = self._product(
            'جبنة رومي', to_weight=True, uom_id=self.env.ref('uom.product_uom_kgm').id, available_in_pos=True)
        order = self._run_tour('wholesale_weight_price')
        self.assertEqual(self._lines(order), [(cheese, 1.5, 90)])

    def _offer(self):
        """كومبو بـ 216: زيتان، ومعهما سكر أو جبنة. تكلفته مع السكر 164.16، ومع الجبنة 290."""
        self.sugar.standard_price = 24.16
        cheese = self._product('جبنة رومي', list_price=200, standard_price=150, available_in_pos=True)
        offer = self._combo('عرض رمضان', 216, self.product, self.sugar | cheese)
        offer.combo_ids[0].write({'qty_free': 2, 'qty_max': 2})
        offer.standard_price = 500                  # تكلفة قديمة من قبل أن يصبح كومبو: لا تُحسب
        return offer

    def test_cashier_combo(self):
        offer = self._offer()
        sold, returned = self._run_tour('wholesale_cashier_combo').sorted('id')
        self.assertEqual(self._lines(sold), [(offer, 2, 0), (self.product, 4, 86.4), (self.sugar, 2, 43.2)])
        self.assertEqual(sold.lines[0].combo_line_ids, sold.lines[1:])
        self.assertEqual(sold.amount_total, 328.32)
        self.assertEqual(self._lines(returned), [(self.product, -2, 80), (self.sugar, -1, 40)])
        self.assertFalse(self._notes(sold) + self._notes(returned))

    def test_manager_combo(self):
        """ما رآه المدير في الشاشة هو ما سجّله السيرفر."""
        self._offer()
        order = self._run_tour('wholesale_manager_combo', self.pos_manager)
        self.assertEqual(order.amount_total, 172.8)                    # 2 × 194.4 - 216
        for problem in ('أقل من التكلفة: عرض رمضان', 'سعر بيعها للعميل: عرض رمضان'):
            self.assertIn(problem, self._notes(order).body)

    def test_cashier_offline(self):
        """بدون اتصال بالسيرفر: النقدي يتم، والآجل وتحصيل أمر البيع يُمنعان."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sale_order = self._order(self.wholesale, qty=10)
        sale_order.action_confirm()
        orders = self._run_tour('wholesale_cashier_offline').sorted('id')
        self.assertEqual([self._lines(order) for order in orders], [[(self.product, 10, 80)], [(self.product, 1, 80)]])
        self.assertEqual(orders.payment_ids.payment_method_id, self.cash)
        self.assertEqual(orders[0].lines.sale_order_origin_id, sale_order)

    def test_manager_offline(self):
        """المدير وافق دون أن تعرف الشاشة رصيد العميل. عند عودة الاتصال يسجل السيرفر أنه تجاوز الحد (500)."""
        self.pos_manager.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.wholesale.credit_limit = 500
        self._order(self.wholesale, qty=10)
        order = self._run_tour('wholesale_manager_offline', self.pos_manager)
        self.assertEqual(order.payment_ids.mapped(lambda payment: (payment.payment_method_id, payment.amount)),
                         [(self.on_account, 800)])
        self.assertIn('حد الائتمان', self._notes(order).body)

    def test_cashier_qr_payment(self):
        """رمز QR الأوروبي يأتي مع أودو لكنه يشترط اليورو، فنتخطى هذا الشرط وحده. وباقي الخطوات أودو كما هو."""
        self.patch(self.registry['res.partner.bank'], '_get_error_messages_for_qr', lambda *args: None)
        account = self.env['res.partner.bank'].create({
            'account_number': 'BE15001559627230', 'partner_id': self.env.company.partner_id.id})
        journal = self.env['account.journal'].create({
            'name': 'QR', 'code': 'QR', 'type': 'bank', 'bank_account_id': account.id})
        qr = self.env['pos.payment.method'].create({
            'name': 'QR', 'type': 'bank', 'journal_id': journal.id,
            'payment_method_type': 'bank_qr_code', 'qr_code_method': 'sct_qr'})
        self.config.write({
            'payment_method_ids': [Command.link(qr.id)],
            'use_fast_payment': True, 'fast_payment_method_ids': [Command.set(qr.ids)]})
        order = self._run_tour('wholesale_cashier_qr_payment')
        self.assertEqual(self._lines(order), [(self.product, 1, 75)])
        self.assertCountEqual(order.payment_ids.mapped(lambda payment: (payment.payment_method_id, payment.amount)),
                              [(qr, 60), (self.cash, 15)])
