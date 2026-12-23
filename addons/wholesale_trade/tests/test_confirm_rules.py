from odoo.exceptions import UserError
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

    def test_below_cost_with_dozen(self):
        order = self._order(self.retail, product_uom=self.dozen.id, price_unit=839)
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

    def _refund(self, invoice, qty):
        refund = invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
        refund.invoice_line_ids.quantity = qty
        refund.action_post()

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

    def test_no_limit_means_no_block(self):
        order = self._order(self.wholesale, qty=1000)
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_confirmed_order_is_locked(self):
        order = self._order(self.wholesale)
        order.action_confirm()
        self.assertTrue(order.locked)
