from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestCost(WholesaleCommon):
    """التكلفة تتبع أسعار الشراء، وإلا يبيع التاجر بخسارة بدون تنبيه بعد زيادة سعر المورد."""

    def test_new_categories_use_average_cost(self):
        category = self.env['product.category'].create({'name': 'زيوت'})
        self.assertEqual(category.property_cost_method, 'average')

    def test_supplier_price_increase_blocks_old_selling_price(self):
        self._buy(10, 70)
        self.assertEqual(self.product.standard_price, 70)
        order = self._order(self.wholesale)                 # سعر الجملة 80
        self._buy(30, 90)                                   # (10×70 + 30×90) ÷ 40
        self.assertEqual(self.product.standard_price, 85)
        with self.assertRaisesRegex(UserError, 'أقل من التكلفة'):
            order.action_confirm()
        order.order_line.price_unit = 85
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_buying_by_dozen_updates_the_unit_cost(self):
        self._buy(2, 1200, uom=self.dozen)
        self.assertEqual(self.product.standard_price, 100)

    def test_supplier_bill_with_another_price(self):
        """المورد يفوتر بسعر غير سعر أمر الشراء بعد استلام البضاعة."""
        purchase = self._buy(10, 70)
        purchase.action_create_invoice()
        bill = purchase.invoice_ids
        bill.invoice_date = fields.Date.today()
        bill.invoice_line_ids.price_unit = 95
        bill.action_post()
        self.assertEqual(self.product.standard_price, 95)

    def test_selling_before_receiving(self):
        """بيع قبل تسجيل الاستلام: الرصيد السالب لا يفسد التكلفة."""
        order = self._order(self.wholesale, qty=5)
        order.action_confirm()
        self._validate(order.sudo().picking_ids)
        self.assertEqual(self.product.qty_available, -5)
        self._buy(10, 80)
        self.assertEqual(self.product.standard_price, 80)
