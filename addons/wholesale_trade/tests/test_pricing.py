from odoo.exceptions import ValidationError
from odoo.tests import Form, tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestPricing(WholesaleCommon):

    def test_price_follows_customer_tier(self):
        self.assertEqual(self._order(self.retail).order_line.price_unit, 100)
        self.assertEqual(self._order(self.half).order_line.price_unit, 90)
        self.assertEqual(self._order(self.wholesale).order_line.price_unit, 80)

    def test_missing_tier_price_uses_normal_price(self):
        self.product.wholesale_price = 0
        self.assertEqual(self._order(self.wholesale).order_line.price_unit, 100)

    def test_dozen_price(self):
        line = self._order(self.wholesale, qty=2, product_uom_id=self.dozen.id).order_line
        self.assertEqual(line.price_unit, 960)
        self.assertEqual(line.price_subtotal, 1920)

    def test_change_customer_or_tier_updates_price(self):
        order = self._order(self.retail)
        order.partner_id = self.wholesale
        self.assertEqual(order.order_line.price_unit, 80)
        order.price_tier = 'half_wholesale'
        self.assertEqual(order.order_line.price_unit, 90)

    def test_manual_price_is_kept(self):
        order = self._order(self.retail)
        order.order_line.price_unit = 95
        order.price_tier = 'wholesale'
        self.assertEqual(order.order_line.price_unit, 95)

    def test_old_order_keeps_its_price(self):
        order = self._order(self.wholesale)
        order.action_confirm()
        self.wholesale.price_tier = 'retail'
        self.assertEqual(order.price_tier, 'wholesale')
        self.assertEqual(order.order_line.price_unit, 80)

    def test_branch_takes_company_tier(self):
        branch = self.env['res.partner'].create({
            'name': 'فرع', 'parent_id': self.wholesale.id, 'type': 'delivery'})
        self.assertEqual(branch.price_tier, 'wholesale')
        self.assertEqual(self._order(branch).order_line.price_unit, 80)

    def test_price_on_screen_before_saving(self):
        """Form تحاكي ما يفعله البائع في الشاشة خطوة بخطوة."""
        with Form(self.env['sale.order'].with_user(self.salesman)) as form:
            form.partner_id = self.half
            with form.order_line.new() as line:
                line.product_id = self.product
                self.assertEqual(line.price_unit, 90)

    def test_negative_price_rejected(self):
        with self.assertRaises(ValidationError):
            self.product.wholesale_price = -1
