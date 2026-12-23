from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestTradeCycle(WholesaleCommon):

    def _validate(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')

    def test_buy_store_sell(self):
        """شراء 10 دستة، ثم بيع 30 قطعة، والباقي في المخزن 90."""
        supplier = self.env['res.partner'].create({'name': 'مورد'})
        purchase = self.env['purchase.order'].create({
            'partner_id': supplier.id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_qty': 10,
                'product_uom': self.dozen.id, 'price_unit': 840})],
        })
        purchase.button_confirm()
        self._validate(purchase.picking_ids)
        self.assertEqual(self.product.qty_available, 120)

        order = self._order(self.wholesale, qty=30)
        order.action_confirm()
        self._validate(order.sudo().picking_ids)
        self.assertEqual(self.product.qty_available, 90)

        invoice = self._invoice(order)
        self.assertEqual(invoice.amount_total, 2400)
        self._pay(invoice)
        self.assertEqual(self.wholesale.credit, 0)
