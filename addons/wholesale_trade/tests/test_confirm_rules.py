from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestConfirmRules(WholesaleCommon):

    def test_below_cost_is_blocked_for_salesman(self):
        order = self._order(self.retail, price_unit=69)
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            order.action_confirm()
        self.assertEqual(order.state, 'draft')

    def test_price_equal_to_cost_is_allowed(self):
        order = self._order(self.retail, price_unit=70)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_discount_counts_as_below_cost(self):
        order = self._order(self.wholesale, discount=20)
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            order.action_confirm()

    def test_discount_on_the_whole_order(self):
        """زر "خصم" يضيف سطرًا بالسالب. 2% = 78.40 للقطعة فيمر، و15% = 68 فيُمنع باسم الصنف نفسه."""
        for percent, allowed in ((0.02, True), (0.15, False)):
            with self.subTest(percent=percent):
                order = self._order(self.wholesale, qty=10)
                self.env['sale.order.discount'].create({
                    'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': percent,
                }).action_apply_discount()
                self.assertEqual(order.amount_untaxed, 800 * (1 - percent))
                if allowed:
                    order.action_confirm()
                    self.assertEqual(order.state, 'sale')
                else:
                    with self.assertRaisesRegex(UserError, 'أقل من التكلفة: %s\n' % self.product.name):
                        order.action_confirm()

    def test_discount_written_by_hand(self):
        """سطر بدون صنف كتب فيه البائع "خصم خاص" بالسالب: 200 من 800 = 60 للقطعة، والتكلفة 70."""
        for discount, allowed in ((-100, True), (-200, False)):
            with self.subTest(discount=discount):
                order = self._order(self.wholesale, qty=10)
                order.order_line = [Command.create(
                    {'name': 'خصم خاص', 'product_uom_qty': 1, 'price_unit': discount, 'tax_ids': False})]
                if allowed:
                    order.action_confirm()
                    self.assertEqual(order.state, 'sale')
                else:
                    with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
                        order.action_confirm()

    def test_below_cost_with_dozen(self):
        order = self._order(self.retail, product_uom_id=self.dozen.id, price_unit=839)
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            order.action_confirm()
        order.order_line.price_unit = 840
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_manager_can_approve_and_it_is_logged(self):
        order = self._order(self.retail, price_unit=50)
        order.with_user(self.manager).action_confirm()
        self.assertEqual(order.state, 'sale')
        self.assertTrue(order.sudo().message_ids.filtered(lambda m: 'بصلاحية المدير' in (m.body or '')))

    def test_credit_limit_cycle(self):
        self.wholesale.credit_limit = 1000
        first = self._order(self.wholesale, qty=10)       # 800
        first.action_confirm()
        second = self._order(self.wholesale, qty=5)       # 400، والإجمالي 1200
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            second.action_confirm()
        # إصدار الفاتورة ينقل المبلغ من "طلبات" إلى "فواتير"، فلا يجب أن يتغير المنع.
        invoice = self._invoice(first)
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            second.action_confirm()
        # بعد سداد 200 يصبح عليه 600، والطلب 400، أي 1000 بالضبط.
        self._pay(invoice, 200)
        second.action_confirm()
        self.assertEqual(second.state, 'sale')

    def test_returned_goods_free_the_limit(self):
        self.wholesale.credit_limit = 1000
        first = self._order(self.wholesale, qty=10)       # 800
        first.action_confirm()
        self._refund(self._invoice(first), 5)             # رجع نصفها، فعليه 400
        self.wholesale.invalidate_recordset()
        self.assertEqual((self.wholesale.credit, self.wholesale.credit_to_invoice), (400, 0))
        second = self._order(self.wholesale, qty=7)       # 560، والإجمالي 960
        second.action_confirm()
        self.assertEqual(second.state, 'sale')

    def test_return_does_not_hide_goods_not_invoiced_yet(self):
        """فوترنا 6 من 10 ورجع 2: يتبقى 4 لم تُفوتر، ولا يجب أن تختفي من الرصيد."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        invoice = order.sudo()._create_invoices()
        invoice.invoice_line_ids.quantity = 6
        invoice.action_post()
        self._refund(invoice, 2)
        self.wholesale.invalidate_recordset()
        self.assertEqual((self.wholesale.credit, self.wholesale.credit_to_invoice), (320, 320))

    def test_reissued_invoice_is_counted_once(self):
        """فاتورة أُلغيت بمرتجع كامل ثم صدرت من جديد: عليه قيمتها مرة واحدة فقط."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self._refund(self._invoice(order), 10)
        self._invoice(order)
        self.wholesale.invalidate_recordset()
        self.assertEqual((self.wholesale.credit, self.wholesale.credit_to_invoice), (800, 0))

    def test_paid_deposit_frees_the_limit(self):
        self.wholesale.credit_limit = 1000
        first = self._order(self.wholesale, qty=10)       # 800
        first.action_confirm()
        self._pay(self._deposit(first, 50))               # دفع 400، فعليه 400
        self.assertEqual(self._due(self.wholesale), (0, 400))
        second = self._order(self.wholesale, qty=7)       # 560، والإجمالي 960
        second.action_confirm()
        self.assertEqual(second.state, 'sale')

    def test_deposit_with_partial_invoices(self):
        """عربون 80 لم يُدفع، ثم فاتورة 6 قطع: مرة بدون خصم العربون، ومرة بعد خصمه."""
        for final, due in ((False, (560, 240)), (True, (480, 320))):
            with self.subTest(final=final):
                customer = self.env['res.partner'].create({'name': 'عميل عربون', 'price_tier': 'wholesale'})
                order = self._order(customer, qty=10)
                order.action_confirm()
                self._deposit(order, 10)
                self.assertEqual(self._due(customer), (80, 720))
                invoice = order.sudo()._create_invoices(final=final)
                invoice.invoice_line_ids.filtered(lambda line: line.quantity > 0).quantity = 6
                invoice.action_post()
                self.assertEqual(self._due(customer), due)

    def test_returned_deposit_is_owed_again(self):
        """رجّعنا العربون للعميل: يعود الطلب كله عليه."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        deposit = self._deposit(order, 50)
        self._refund(deposit, 1)
        self.assertEqual(self._due(self.wholesale), (0, 800))

    def test_confirming_many_orders_together(self):
        self.wholesale.credit_limit = 1000
        orders = self._order(self.wholesale, qty=7) + self._order(self.wholesale, qty=7)
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            orders.action_confirm()
        self.assertEqual(set(orders.mapped('state')), {'draft'})

    def test_branch_shares_company_limit(self):
        self.wholesale.credit_limit = 1000
        branch = self.env['res.partner'].create({'name': 'فرع', 'parent_id': self.wholesale.id})
        self._order(self.wholesale, qty=10).action_confirm()
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            self._order(branch, qty=5).action_confirm()

    def test_salesman_cannot_drop_the_debt(self):
        """زر "إغلاق الفواتير" يُسقط ما لم يُفوتر من دين العميل، فهو للمدير فقط."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        with self.assertRaisesRegex(UserError, 'لمدير المبيعات فقط'):
            order.action_close_invoicing()
        self.assertEqual(self._due(self.wholesale), (0, 800))
        order.with_user(self.manager).action_close_invoicing()
        self.assertEqual(self._due(self.wholesale), (0, 0))

    def test_no_limit_means_no_block(self):
        order = self._order(self.wholesale, qty=1000)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_confirmed_order_is_locked(self):
        order = self._order(self.wholesale)
        order.action_confirm()
        self.assertTrue(order.locked)
