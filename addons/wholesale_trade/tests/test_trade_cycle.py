from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestTradeCycle(WholesaleCommon):

    def test_buy_store_sell(self):
        """شراء 10 دستة، ثم بيع 30 قطعة، والباقي في المخزن 90."""
        self._buy(10, 840, uom=self.dozen)
        self.assertEqual(self.product.qty_available, 120)

        order = self._order(self.wholesale, qty=30)
        order.action_confirm()
        self._validate(order.sudo().picking_ids)
        self.assertEqual(self.product.qty_available, 90)

        invoice = self._invoice(order)
        self.assertEqual(invoice.amount_total, 2400)
        self._pay(invoice)
        self.assertEqual(self.wholesale.credit, 0)
