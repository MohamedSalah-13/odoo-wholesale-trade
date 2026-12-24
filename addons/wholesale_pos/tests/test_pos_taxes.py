from datetime import timedelta

from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon


@tagged('post_install', '-at_install')
class TestPosTaxes(WholesalePosCommon):
    """قواعد الكاشير نفسها، ومعها ضريبة القيمة المضافة 14%."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.vat = cls._tax('ق.م 14%', 14)                              # تُضاف على السعر
        cls.vat_included = cls._tax('ق.م 14% شاملة', 14, included=True)  # السعر شامل الضريبة
        cls.product.taxes_id = cls.vat

    def test_on_account_debt_includes_vat(self):
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account)                # 800 + 112
        self.assertEqual(self._total_due(), 912)
        self.assertFalse(self._problem(88))
        self.assertIn('حد الائتمان', self._problem(88.01))
        self._close_session()
        self.assertEqual(self._total_due(), 912)

    def test_invoiced_on_account_with_vat_is_counted_once(self):
        self._sell(self.wholesale, 10, self.on_account, invoice=True)
        self.assertEqual(self._total_due(), 912)
        self._close_session()
        self.assertEqual(self._total_due(), 912)

    def test_many_sales_with_piasters_keep_the_same_debt(self):
        """إغلاق الوردية يجمع كل الطلبات في قيد واحد، ولا يجب أن يضيع قرش أو يزيد."""
        for taxes in (self.vat, self.vat_included):
            self.product.taxes_id = taxes
            for qty, price in ((3, 81.37), (7, 83.33), (1, 80.01), (11, 85.55)):
                self._sell(self.wholesale, qty, self.on_account, price=price)
        before = self._total_due()
        self.assertEqual(before, round(sum(self.session.order_ids.mapped('amount_total')), 2))
        self._close_session()
        self.assertEqual(self._total_due(), before)
        statement = self.env['wholesale.customer.statement'].with_user(self.manager).create(
            {'partner_id': self.wholesale.id})._get_statement()
        self.assertEqual(round(statement['closing'], 2), before)

    def test_vat_does_not_hide_selling_below_cost(self):
        """69 + الضريبة = 78.66، وهي أعلى من التكلفة 70، لكن الضريبة ليست ربحًا."""
        self.assertIn('أقل من التكلفة', self._notes(self._sell(self.retail, 1, self.cash, price=69)).body)
        self.assertFalse(self._notes(self._sell(self.retail, 1, self.cash, price=70)))

    def test_below_cost_with_vat_included(self):
        self.product.taxes_id = self.vat_included
        for qty in (1, 7, 1000):
            self.assertIn('أقل من التكلفة', self._notes(self._sell(self.retail, qty, self.cash, price=79.7)).body)
            self.assertFalse(self._notes(self._sell(self.retail, qty, self.cash, price=79.8)))    # = 70

    def test_sale_order_with_vat_is_not_counted_twice(self):
        self.wholesale.credit_limit = 1000
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self.assertEqual(self._total_due(), 912)
        self.assertFalse(self._problem(912, order, 10, 912))
        self.assertFalse(self._notes(self._sell(self.wholesale, 10, self.on_account, sale_order=order)))
        self.assertEqual(self._total_due(), 912)
        self._close_session()
        self.assertEqual(self._total_due(), 912)

    def test_deposit_leaves_the_rest_with_vat(self):
        """عرض سعر 912 دُفع منه جزء: الباقي بالضريبة يصبح دينًا."""
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        self.assertFalse(self._problem(0, order, paid=412))
        self.assertIn('حد الائتمان', self._problem(0, order, paid=411.99))

    def _confirmed(self, qty=10, **line_vals):
        order = self._order(self.wholesale, qty=qty, **line_vals)
        order.action_confirm()
        return order

    def test_saved_then_cancelled_order_keeps_the_debt(self):
        """الكاشير فتح أمر البيع وحفظه ثم حذفه، ولم يدفع أحد: الدين باقٍ كما هو."""
        self.wholesale.credit_limit = 1000
        order = self._confirmed()
        pos_order = self._sell(self.wholesale, 10, None, sale_order=order)
        self.assertEqual(self._total_due(), 912)
        pos_order.with_context(active_ids=pos_order.ids).action_pos_order_cancel()
        self.assertEqual(self._total_due(), 912)
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            self._confirmed()

    def test_cancelled_order_can_be_collected_again(self):
        """الكاشير حذف طلبه، فيجب أن يظهر أمر البيع في قائمة التحصيل بالباقي منه."""
        order = self._confirmed()
        pos_order = self._sell(self.wholesale, 10, None, sale_order=order)
        pos_order.with_context(active_ids=pos_order.ids).action_pos_order_cancel()
        self.assertAlmostEqual(order.amount_unpaid, 912)
        self._sell(self.wholesale, 4, self.cash, sale_order=order)
        self.assertAlmostEqual(order.amount_unpaid, 547.2)
        self._sell(self.wholesale, 6, self.cash, sale_order=order)
        self.assertEqual(order.amount_unpaid, 0)

    def test_selling_more_than_the_order_is_new_debt(self):
        """الأمر 10 قطع (912)، والكاشير باع 15 (1368): الزيادة 456 دين جديد."""
        self.wholesale.credit_limit = 1000
        order = self._confirmed()
        self.assertIn('456', self._problem(1368, order, 15, 1368))
        self.assertIn('456', self._notes(self._sell(self.wholesale, 15, self.on_account, sale_order=order)).body)
        self.assertEqual(self._total_due(), 1368)

    def test_selling_more_than_what_is_left_of_the_order(self):
        """6 قطع فاتورتها صدرت (547.20) وبقي 4 (364.80)، والكاشير باع 10 (912)."""
        self.wholesale.credit_limit = 1000
        order = self._confirmed()
        invoice = order.sudo()._create_invoices()
        invoice.invoice_line_ids.quantity = 6
        invoice.action_post()
        self.assertFalse(self._problem(364.8, order, 4, 364.8))
        self.assertIn('حد الائتمان', self._problem(912, order, 10, 912))
        self._sell(self.wholesale, 10, self.on_account, sale_order=order)
        self.assertEqual(self._total_due(), 1459.2)                    # 547.20 + 912

    def test_discount_at_the_checkout_leaves_no_debt(self):
        """البضاعة كلها خرجت ودُفع ثمنها بعد خصم 5%: لا يبقى على العميل شيء."""
        self._sell(self.wholesale, 10, self.cash, price=76, sale_order=self._confirmed())
        self.assertEqual(self._total_due(), 0)
        self._sell(self.wholesale, 4, self.cash, price=76, sale_order=self._confirmed())
        self.assertEqual(self._total_due(), 547.2)                     # بقي 6 قطع بسعر الأمر

    def test_dozens_sold_as_pieces_leave_no_piasters(self):
        order = self._confirmed(product_uom_id=self.dozen.id, price_unit=1000)
        self.assertEqual(self._total_due(), 11400)
        self._sell(self.wholesale, 120, self.cash, price=83.33, sale_order=order)
        self.assertEqual(self._total_due(), 0)

    def test_deposit_paid_at_the_checkout_then_invoiced(self):
        """عربون 273.60 نقدًا في الكاشير، ثم فاتورة 6 قطع مخصوم منها العربون. الباقي 912 - 273.60."""
        order = self._confirmed()
        self._pos_deposit(order, 240)
        self.assertEqual(self._total_due(), 638.4)
        invoice = order.sudo()._create_invoices(final=True)
        invoice.invoice_line_ids.filtered(lambda line: line.quantity > 0).quantity = 6
        invoice.action_post()
        self.assertEqual(invoice.amount_total, 273.6)
        self.assertEqual(self._due(self.wholesale), (273.6, 364.8))

    def test_deposit_then_the_rest_at_the_checkout(self):
        """عربون من الكاشير أو بفاتورة من المكتب، ثم تحصيل الباقي بالآجل من الكاشير مخصومًا منه العربون."""
        for from_office in (False, True):
            with self.subTest(from_office=from_office):
                before = self._total_due()
                self.wholesale.credit_limit = before + 912             # يكفي هذا الطلب بالضبط
                order = self._confirmed()
                if from_office:
                    self._pay(self._deposit(order, 30))
                else:
                    self._pos_deposit(order, 240)
                self.assertAlmostEqual(self._total_due() - before, 638.4)
                goods = order.order_line.filtered('product_uom_qty')
                deposit = order.order_line.filtered(lambda line: line.is_downpayment and not line.display_type)
                pos_order = self._sell_lines(self.wholesale, self.on_account, [
                    (self.product, 10, 80, goods),
                    (self.config.down_payment_product_id, -1, 240, deposit)], order)
                self.assertAlmostEqual(pos_order.amount_total, 638.4)
                self.assertAlmostEqual(self._total_due() - before, 638.4)
                self.assertFalse(self._notes(pos_order))

    def test_more_of_one_product_and_less_of_another(self):
        """الأمر 10 زيت و10 سكر (1824). الكاشير باع 15 زيت و5 سكر بالقيمة نفسها: 5 زيت دين جديد."""
        self.wholesale.credit_limit = 2000
        sugar = self._product('سكر', taxes_id=self.vat)
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': sugar.id, 'product_uom_qty': 10})]
        order.action_confirm()
        self.assertEqual(self._total_due(), 1824)
        oil_line, sugar_line = order.order_line
        pos_order = self._sell_lines(self.wholesale, self.on_account, [
            (self.product, 15, 80, oil_line), (sugar, 5, 80, sugar_line)], order)
        self.assertIn('456', self._notes(pos_order).body)
        self.assertEqual(self._total_due(), 2280)                      # 1824 آجل + 5 سكر لم تُسلَّم

    def test_quotation_debt_is_by_quantity(self):
        """عرض السعر بعد تأكيده دينه بالكمية: الخصم في الكاشير ليس دينًا، والصنف الذي لم يُسلَّم دين."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        quotation = self._order(self.wholesale, qty=10)
        self._sell(self.wholesale, 5, self.on_account, price=79.99)    # 455.94
        self.wholesale.credit_limit = 455.94
        self.assertFalse(self._problem(0, quotation, 10, 866.4))       # 76 للقطعة، نقدًا
        self.assertFalse(self._notes(self._sell(self.wholesale, 10, self.cash, price=76, sale_order=quotation)))
        self.assertEqual(self._total_due(), 455.94)
        sugar = self._product('سكر', taxes_id=self.vat)
        quotation = self._order(self.wholesale, qty=10)
        quotation.order_line = [Command.create({'product_id': sugar.id, 'product_uom_qty': 10})]
        oil_line, sugar_line = quotation.order_line
        pos_order = self._sell_lines(self.wholesale, self.cash, [
            (self.product, 15, 80, oil_line), (sugar, 5, 80, sugar_line)], quotation)
        self.assertIn('456', self._notes(pos_order).body)
        self.assertEqual(self._total_due(), 911.94)                    # 5 سكر لم تُسلَّم

    def test_goods_taken_back_in_the_same_order(self):
        """الأمر 10 قطع جديدة و2 راجعة. الكاشير سلّم 5 وأخذ القطعتين: بقي 5."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -2})]
        order.action_confirm()
        self.assertEqual(self._total_due(), 729.6)
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        sold, returned = order.order_line
        pos_order = self._sell_lines(self.wholesale, self.cash, [
            (self.product, 5, 80, sold), (self.product, -2, 80, returned)], order)
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._total_due(), 456)

    def test_used_deposit_refunded_at_the_checkout_is_owed_again(self):
        """العربون (273.60) خُصم من الفاتورة، والعميل دفع الباقي، ثم رُدّ له العربون نقدًا: عليه 273.60."""
        for from_office in (True, False):
            with self.subTest(from_office=from_office):
                before = self._total_due()
                order = self._confirmed()
                deposit = self._pos_deposit(order, 240)
                if from_office:
                    invoice = order.sudo()._create_invoices(final=True)
                    invoice.action_post()
                    self._pay(invoice)
                else:
                    goods = order.order_line.filtered('product_uom_qty')
                    deposit_line = order.order_line.filtered(
                        lambda line: line.is_downpayment and not line.display_type)
                    self._sell_lines(self.wholesale, self.cash, [
                        (self.product, 10, 80, goods),
                        (self.config.down_payment_product_id, -1, 240, deposit_line)], order)
                self.assertAlmostEqual(self._total_due(), before)
                self._sell(self.wholesale, -1, self.cash, price=240,
                           product=self.config.down_payment_product_id, refund_of=deposit)
                self.assertAlmostEqual(self._total_due() - before, 273.6)

    def test_return_from_the_office_is_not_new_debt(self):
        """زر "إرجاع" في طلب الكاشير من شاشة المكتب: بضاعة رجعت نقدًا، لا تحتاج حد ائتمان."""
        self._sell(self.wholesale, 5, self.on_account)                 # 456
        self.wholesale.credit_limit = 456
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.cashier.group_ids += self.env.ref('point_of_sale.group_pos_manager')
        pos_order = self._sell(self.wholesale, 10, self.cash, sale_order=self._order(self.wholesale, qty=10))
        refund = pos_order.with_user(self.cashier)._refund()
        self.assertTrue(refund.lines.sale_order_origin_id)
        self.env['pos.make.payment'].with_user(self.cashier).with_context(
            active_id=refund.id, active_ids=refund.ids).create({
                'amount': refund.amount_total, 'payment_method_id': self.cash.id}).check()
        self.assertEqual(refund.state, 'paid')
        self.assertFalse(self._notes(refund))
        self.assertEqual(self._total_due(), 456)

    def test_delivered_goods_stay_owed_after_a_refund_at_the_checkout(self):
        """صنف يُفوتر حسب المسلَّم: المكتب سلّم 6، والكاشير باع 4 ثم أرجعها وباعها من جديد. الستة ما زالت عليه."""
        self.product.invoice_policy = 'delivery'
        order = self._confirmed()
        picking = order.with_user(self.env.user).picking_ids
        picking.move_ids.quantity = 6
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=[]).button_validate()
        pos_order = self._sell(self.wholesale, 4, self.cash, sale_order=order)
        self.assertEqual(self._total_due(), 547.2)
        self._sell(self.wholesale, -4, self.cash, refund_of=pos_order)
        self.assertEqual(self._total_due(), 547.2)
        self._sell(self.wholesale, 4, self.cash, sale_order=order)
        self.assertEqual(self._total_due(), 547.2)

    def test_the_rest_of_a_delivered_order_is_new_debt(self):
        """صنف يُفوتر حسب المسلَّم: المكتب سلّم 6 من 10، فعليه 547.2. الأربعة الباقية بالآجل (364.8) دين جديد."""
        self.product.invoice_policy = 'delivery'
        order = self._confirmed()
        picking = order.with_user(self.env.user).picking_ids
        picking.move_ids.quantity = 6
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=picking.ids).button_validate()
        self.wholesale.credit_limit = 600
        self.wholesale.invalidate_recordset()
        self.assertEqual(self._total_due(), 547.2)
        self.assertFalse(self._problem(0, order, qty=4, paid=364.8))
        self.assertIn('حد الائتمان', self._problem(364.8, order, qty=4, paid=364.8))
        self.assertIn('حد الائتمان', self._problem(912, order, qty=10, paid=912))
        self.wholesale.credit_limit = 912
        self.assertFalse(self._problem(364.8, order, qty=4, paid=364.8))
        self._sell(self.wholesale, 4, self.on_account, sale_order=order)
        self.assertEqual(self._total_due(), 912)

    def test_online_payment_is_checked_without_a_cashier(self):
        """العميل دفع من هاتفه، فأودو يكمل الطلب باسم الزائر وليس الكاشير. لا يجب أن يفشل بعد الدفع."""
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        pos_order = self._sell(self.wholesale, 1, None, sale_order=order)
        visitor = pos_order.with_user(self.env.ref('base.public_user')).sudo()
        self.assertIn('حد الائتمان', ''.join(visitor._get_wholesale_problems()))

    def test_returned_goods_sold_again_at_the_checkout(self):
        """زيت مفوتر رجع منه 2 وبيعا نقدًا من الكاشير، والسكر (912) لم يُسلَّم بعد: لا يختفي من دينه شيء."""
        sugar = self._product('سكر', taxes_id=self.vat)
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': sugar.id, 'product_uom_qty': 10})]
        order.action_confirm()
        invoice = order.sudo()._create_invoices()
        invoice.invoice_line_ids.filtered(lambda line: line.product_id == sugar).unlink()
        invoice.action_post()
        self._refund(invoice, 2)
        self.assertEqual(self._total_due(), 1641.6)                    # 8 زيت + 10 سكر
        self._sell(self.wholesale, 2, self.cash, sale_order=order)
        self.assertEqual(self._total_due(), 1641.6)

    def test_deposit_paid_at_the_checkout_then_a_return(self):
        """العربون خُصم في الفاتورة (638.40)، ثم رجعت قطعتان (182.40)."""
        order = self._confirmed()
        self._pos_deposit(order, 240)
        invoice = order.sudo()._create_invoices(final=True)
        invoice.action_post()
        self.assertEqual(self._due(self.wholesale), (638.4, 0))
        refund = invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
        refund.invoice_line_ids.filtered(lambda line: line.product_id != self.product).unlink()
        refund.invoice_line_ids.quantity = 2
        refund.action_post()
        self.assertEqual(self._due(self.wholesale), (456, 0))

    def test_deposit_refunded_at_the_checkout_is_owed_again(self):
        order = self._confirmed()
        deposit = self._pos_deposit(order, 240)
        self.assertEqual(self._total_due(), 638.4)
        self._sell(self.wholesale, -1, self.cash, price=240,
                   product=self.config.down_payment_product_id, refund_of=deposit)
        self.assertEqual(self._total_due(), 912)

    def test_goods_returned_at_the_checkout_are_not_owed(self):
        order = self._confirmed()
        pos_order = self._sell(self.wholesale, 10, self.cash, sale_order=order)
        self._sell(self.wholesale, -2, self.cash, refund_of=pos_order)
        self.assertEqual(self._total_due(), 0)

    def test_part_of_an_order_returned_then_sold_again(self):
        """أخذ 5 من 10، فعليه الباقي (456). ما يرجع منها ليس دينًا، ولو بيع من جديد يُباع قبل الباقي."""
        for with_receipt, returned, sold_again, due in (
                (True, 5, 5, 456), (True, 2, 1, 456), (True, 2, 5, 182.4), (True, 5, 10, 0),
                (False, 5, 5, 456)):                                   # بلا إيصال: بزر +/-
            with self.subTest(with_receipt=with_receipt, returned=returned, sold_again=sold_again):
                before, order = self._total_due(), self._confirmed()
                sale = self._sell(self.wholesale, 5, self.cash, sale_order=order)
                self._sell(self.wholesale, -returned, self.cash, **(
                    {'refund_of': sale} if with_receipt else {'sale_order': order}))
                self.assertAlmostEqual(self._total_due() - before, 456)
                self._sell(self.wholesale, sold_again, self.cash, sale_order=order)
                self.assertAlmostEqual(self._total_due() - before, due)

    def test_returned_goods_sold_again_on_account_are_new_debt(self):
        """رجعت 5 من 10، فعليه الخمسة الباقية (456). لو أخذ الراجعة بالآجل يصبح عليه 912."""
        order = self._confirmed()
        sale = self._sell(self.wholesale, 5, self.cash, sale_order=order)
        self._sell(self.wholesale, -5, self.cash, refund_of=sale)
        self.wholesale.credit_limit = 911
        self.assertFalse(self._problem(0, order, 5, 456))              # نقدًا
        self.assertIn('حد الائتمان', self._problem(456, order, 5, 456))
        self.assertIn('حد الائتمان', self._problem(912, order, 10, 912))
        self.wholesale.credit_limit = 912
        self.assertFalse(self._problem(456, order, 5, 456))
        self.assertFalse(self._problem(912, order, 10, 912))
        self.assertFalse(self._notes(self._sell(self.wholesale, 5, self.on_account, sale_order=order)))
        self.assertEqual(self._total_due(), 912)
        self._close_session()
        self.assertEqual(self._total_due(), 912)

    def test_saved_order_counts_from_the_time_it_is_paid(self):
        """طلب حفظه الكاشير أولًا ودفعه العميل آخر الكل: الترتيب بوقت الدفع، وليس برقم الطلب."""
        order = self._confirmed()
        saved, sale = (self._sell(self.wholesale, 5, self.cash, sale_order=order) for _ in range(2))
        refund = self._sell(self.wholesale, -5, self.cash, refund_of=sale)
        self.assertEqual(self._total_due(), 0)                         # أخذ العشرة، ثم رجعت 5
        saved.date_order = refund.date_order + timedelta(minutes=1)
        self.assertEqual(self._total_due(), 456)                       # أخذ 5 ورجعت، ثم أخذ 5

    def test_product_tax_reaches_the_screen(self):
        self.product.taxes_id = self.vat_included
        tax = self._screen_data(self.vat_included)
        self.assertEqual(self._screen_data(self.product.product_tmpl_id)['taxes_id'], self.vat_included.ids)
        self.assertEqual((tax['amount'], tax['price_include']), (14, True))
