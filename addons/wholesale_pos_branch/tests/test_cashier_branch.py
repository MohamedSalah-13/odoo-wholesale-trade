from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from odoo.addons.wholesale_pos.tests.common import WholesalePosCommon


@tagged('post_install', '-at_install')
class TestCashierBranch(WholesalePosCommon):
    """محل القاهرة، وكاشير قد يكون من فرعه أو من فرع آخر أو بلا فرع. العميل دفع، فالبيع يكتمل في كل حالة."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.other_store = cls.env['stock.warehouse'].create({'name': 'محل المنصورة', 'code': 'MNSH'})
        cls.cairo, cls.mansoura = cls.env['wholesale.branch'].create([
            {'name': name, 'warehouse_ids': [Command.link(warehouse.id)], 'user_ids': [Command.link(cls.salesman.id)]}
            for name, warehouse in (
                ('القاهرة', cls.config.picking_type_id.warehouse_id), ('المنصورة', cls.other_store))])

    def _start(self, stock_moves, branch):
        """وردية تخرج بضاعتها مع كل بيع ('real') أو عند إغلاقها ('closing')، وكاشيرها من هذا الفرع."""
        self._close_session()
        self.env.company.point_of_sale_update_stock_quantities = stock_moves
        if branch:
            branch.user_ids = [Command.link(self.cashier.id)]
        self.config.with_user(self.cashier).open_ui()
        self.config.current_session_id.set_opening_control(0, '')
        return self.config.current_session_id

    def _close_as_cashier(self, session):
        cash = sum(session.order_ids.payment_ids.filtered(
            lambda payment: payment.payment_method_id == self.cash).mapped('amount'))
        self.env.invalidate_all()
        session.with_user(self.cashier).close_session_from_ui({self.cash.id: cash})
        self.assertEqual(session.state, 'closed')

    def _check_day(self, stock_moves, branch):
        session = self._start(stock_moves, branch)
        stock = self.product.qty_available
        receipt = self._sell(self.wholesale, 5, self.cash)
        self.env.invalidate_all()
        self._sell(self.wholesale, 2, self.cash, invoice=True)
        self._sell(self.wholesale, 1, self.on_account)
        self._refund_receipt(receipt, (receipt.lines, 3))
        self._close_as_cashier(session)
        pickings = self.env['stock.picking'].search([('pos_session_id', '=', session.id)])
        self.assertEqual(set(pickings.mapped('state')), {'done'})
        self.assertEqual(pickings.branch_id, self.cairo)
        self.assertEqual(self.product.qty_available, stock - 5)   # 5 + 2 + 1 - 3

    def test_cashier_of_the_shop(self):
        self._check_day('real', self.cairo)

    def test_cashier_of_the_shop_stock_at_closing(self):
        self._check_day('closing', self.cairo)

    def test_cashier_of_another_branch(self):
        self._check_day('real', self.mansoura)

    def test_cashier_of_another_branch_stock_at_closing(self):
        self._check_day('closing', self.mansoura)

    def test_cashier_without_branch(self):
        self._check_day('real', None)

    def test_cashier_without_branch_stock_at_closing(self):
        self._check_day('closing', None)

    def test_order_sent_twice_leaves_the_store_once(self):
        """الشاشة ترسل الطلب مرة ثانية لو تغيّرت طريقة الدفع. والكاشير لا يرى التحويل الأول."""
        self.session = self._start('real', None)
        receipt = self._sell(self.wholesale, 5, self.cash)
        self.env.invalidate_all()
        self.assertFalse(receipt.with_user(self.cashier).picking_ids)
        self._change_payment(receipt, (self.on_account, 400))
        self.env.invalidate_all()
        self.assertEqual(len(receipt.picking_ids), 1)

    def test_order_supplied_from_another_branch(self):
        """أمر من محل القاهرة كانت بضاعته ستأتي من المنصورة، ثم أخذها العميل من المحل ودفع: يُلغى تحويل المنصورة."""
        self._start('real', self.cairo)
        shop = self.config.picking_type_id.warehouse_id
        shop.resupply_wh_ids = [Command.link(self.other_store.id)]
        shop.resupply_route_ids.sale_selectable = True
        make_to_order = self.env.ref('stock.route_warehouse0_mto')
        make_to_order.active = True
        order = self._order(self.wholesale, qty=2)
        order.order_line.route_ids = shop.resupply_route_ids | make_to_order
        order.with_user(self.manager).action_confirm()                    # البضاعة ليست في فرع البائع
        planned = order.picking_ids
        self.assertEqual(planned.branch_id, self.cairo | self.mansoura)
        self.env.flush_all()
        self.env.invalidate_all()
        self._sell_lines(order.partner_id, self.cash, [
            (line.product_id, line.product_uom_qty, line.price_unit, line) for line in order.order_line], order)
        self.env.invalidate_all()
        self.assertEqual(set(planned.mapped('state')), {'cancel'})
        self.assertEqual(order.order_line.qty_delivered, 2)

    def test_paid_quotation_for_goods_that_the_branch_does_not_have(self):
        """العميل دفع عربونًا أو دفع الكل، والفلوس في الدرج، فالبيع يكتمل ولو البضاعة ليست في الفرع."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self._start('real', self.cairo)
        deposit, paid = self._order(self.wholesale, qty=2), self._order(self.wholesale, qty=2)
        with self.assertRaisesRegex(UserError, 'لا تكفي في فرع القاهرة'):
            deposit.action_confirm()
        self._pos_deposit(deposit, 50)
        self._sell_lines(self.wholesale, self.cash, [
            (self.product, 2, 80, paid.order_line), (self.product, 3, 80, None)], paid)
        self.assertEqual((deposit | paid).mapped('state'), ['sale', 'sale'])

    def test_cashier_collects_orders_of_their_branch(self):
        """الشاشة تعرض على الكاشير أوامر فرعه، فيحصّلها ويخرج التسليم من مخزنه."""
        self._start('real', self.cairo)
        self.env['stock.quant']._update_available_quantity(
            self.product, self.config.picking_type_id.warehouse_id.lot_stock_id, 2)
        mine, other = self._order(self.wholesale, qty=2), self._order(self.wholesale, qty=2)
        other.warehouse_id = self.other_store
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(
            self.env['sale.order'].with_user(self.cashier).search([('id', 'in', (mine | other).ids)]).ids, mine.ids)
        receipt = self._collect_order(mine)
        self.assertEqual(receipt.sudo().picking_ids.branch_id, self.cairo)
        self.assertEqual(mine.order_line.qty_delivered, 2)
