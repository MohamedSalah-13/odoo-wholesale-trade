from odoo.fields import Command
from odoo.tests import TransactionCase, new_test_user


class WholesaleCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.account_use_credit_limit = True
        cls.salesman = new_test_user(cls.env, login='trade_salesman', groups='sales_team.group_sale_salesman')
        cls.manager = new_test_user(cls.env, login='trade_manager', groups='sales_team.group_sale_manager')
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.dozen = cls.env.ref('uom.product_uom_dozen')
        # التكلفة 70، القطاعي 100، نص الجملة 90، الجملة 80. بدون ضرائب لتسهيل الحساب.
        cls.product = cls.env['product.product'].create({
            'name': 'زيت 1 لتر', 'type': 'consu', 'is_storable': True,
            'list_price': 100, 'half_wholesale_price': 90, 'wholesale_price': 80, 'standard_price': 70,
            'taxes_id': [Command.clear()], 'supplier_taxes_id': [Command.clear()],
        })
        cls.retail, cls.half, cls.wholesale = cls.env['res.partner'].create([
            {'name': 'عميل قطاعي', 'price_tier': 'retail'},
            {'name': 'عميل نص جملة', 'price_tier': 'half_wholesale'},
            {'name': 'عميل جملة', 'price_tier': 'wholesale'},
        ])

    def _order(self, partner, qty=1, user=None, **line_vals):
        return self.env['sale.order'].with_user(user or self.salesman).create({
            'partner_id': partner.id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': qty, **line_vals})],
        })

    def _buy(self, qty, price, uom=None):
        """أمر شراء مؤكد ومستلم في المخزن."""
        purchase = self.env['purchase.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'مورد'}).id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_qty': qty, 'price_unit': price,
                'product_uom': (uom or self.unit).id, 'taxes_id': [Command.clear()]})],
        })
        purchase.button_confirm()
        self._validate(purchase.picking_ids)
        return purchase

    def _validate(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')

    def _invoice(self, order):
        invoice = order.sudo()._create_invoices()
        invoice.action_post()
        return invoice

    def _pay(self, invoice, amount=None):
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})
        if amount:
            wizard.amount = amount
        wizard.action_create_payments()
