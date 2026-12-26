from odoo.fields import Command
from odoo.tests import new_test_user

from odoo.addons.wholesale_trade.tests.common import WholesaleCommon


class BranchCommon(WholesaleCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin = new_test_user(
            cls.env, login='branch_admin', groups='base.group_system,stock.group_stock_manager')
        cls.storekeeper = new_test_user(
            cls.env, login='branch_storekeeper', groups='stock.group_stock_manager')
        # القاهرة لها مخزن الشركة الأول، وهو ما يأخذه أمر البائع وحده.
        # والمنصورة لها مخزنان: المحل، ومخزن خلفه.
        cls.cairo_store = cls.salesman._get_default_warehouse_id()
        cls.mansoura_shop, cls.mansoura_store = cls.env['stock.warehouse'].create([
            {'name': 'محل المنصورة', 'code': 'MNSH'}, {'name': 'مخزن المنصورة', 'code': 'MNST'}])
        # البائع يعمل في الفرعين. والمدير وأمين المخزن بلا فرع.
        cls.cairo, cls.mansoura = cls.env['wholesale.branch'].create([
            {'name': 'القاهرة', 'warehouse_ids': [Command.link(cls.cairo_store.id)],
             'user_ids': [Command.link(cls.salesman.id)]},
            {'name': 'المنصورة', 'warehouse_ids': [
                Command.link(cls.mansoura_shop.id), Command.link(cls.mansoura_store.id)],
             'user_ids': [Command.link(cls.salesman.id)]},
        ])

    def _stock(self, warehouse, qty, product=None):
        self.env['stock.quant']._update_available_quantity(product or self.product, warehouse.lot_stock_id, qty)

    def _order_from(self, warehouse, qty=1):
        """أمر بيع لعميل الجملة تخرج بضاعته من هذا المخزن، وبضاعته موجودة فيه."""
        self._stock(warehouse, qty)
        # البائع له فروع، فلا يبيع من مخزن بلا فرع.
        order = self._order(self.wholesale, qty=qty, user=self.salesman if warehouse.branch_id else self.manager)
        order.warehouse_id = warehouse
        return order

    def _credit_note(self, invoice):
        return invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
