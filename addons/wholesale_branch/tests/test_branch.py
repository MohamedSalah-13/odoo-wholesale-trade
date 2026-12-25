from psycopg2 import IntegrityError

from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import Form, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.wholesale_trade.tests.common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestBranch(WholesaleCommon):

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
        cls.cairo, cls.mansoura = cls.env['wholesale.branch'].create([
            {'name': 'القاهرة', 'warehouse_ids': [Command.link(cls.cairo_store.id)]},
            {'name': 'المنصورة', 'warehouse_ids': [
                Command.link(cls.mansoura_shop.id), Command.link(cls.mansoura_store.id)]},
        ])

    def _order_from(self, warehouse, qty=1):
        """أمر بيع لعميل الجملة تخرج بضاعته من هذا المخزن."""
        order = self._order(self.wholesale, qty=qty)
        order.warehouse_id = warehouse
        return order

    def _credit_note(self, invoice):
        return invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])

    # --- الفرع على المستندات

    def test_order_takes_branch_of_its_warehouse(self):
        order = self._order(self.retail)
        self.assertEqual(order.warehouse_id, self.cairo_store)
        # البائع لا يملك صلاحية المخازن، ويقرأ اسم الفرع مع ذلك.
        self.assertEqual(order.branch_id.name, 'القاهرة')
        order.warehouse_id = self.mansoura_store
        self.assertEqual(order.branch_id, self.mansoura)

    def test_salesman_sees_branch_before_saving(self):
        with Form(self.env['sale.order'].with_user(self.salesman)) as form:
            form.partner_id = self.retail
            self.assertEqual(form.branch_id, self.cairo)

    def test_warehouse_without_branch_gives_no_branch(self):
        warehouse = self.env['stock.warehouse'].create({'name': 'مخزن بلا فرع', 'code': 'NOBR'})
        self.assertFalse(self._order_from(warehouse).branch_id)

    def test_delivery_and_goods_back_take_branch(self):
        order = self._order_from(self.mansoura_shop, qty=5)
        order.action_confirm()
        delivery = self._deliver(order, 5, backorder=False)
        self.assertEqual(delivery.branch_id, self.mansoura)
        self._return_goods(delivery, 2)
        self.assertEqual(order.sudo().picking_ids.mapped('branch_id'), self.mansoura)
        self.assertEqual(len(order.sudo().picking_ids), 2)

    def test_receipt_takes_branch_of_receiving_warehouse(self):
        purchase = self.env['purchase.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'مورد'}).id,
            'picking_type_id': self.mansoura_store.in_type_id.id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_qty': 10, 'price_unit': 70})],
        })
        purchase.button_confirm()
        self.assertEqual(purchase.picking_ids.branch_id, self.mansoura)

    def test_invoice_deposit_and_credit_note_take_branch(self):
        order = self._order_from(self.mansoura_shop, qty=10)
        order.action_confirm()
        deposit = self._deposit(order, 10)
        self.assertEqual(deposit.branch_id, self.mansoura)
        invoice = self._invoice(order)
        self.assertEqual(invoice.branch_id, self.mansoura)
        self.assertEqual(self._credit_note(invoice).branch_id, self.mansoura)

    def test_orders_of_two_branches_get_two_invoices(self):
        same_branch = self._order_from(self.mansoura_shop) | self._order_from(self.mansoura_store)
        same_branch.action_confirm()
        # أودو يجمع أوامر العميل في فاتورة واحدة، وهذا يبقى داخل الفرع الواحد.
        self.assertEqual(len(same_branch.sudo()._create_invoices()), 1)

        cairo_order, mansoura_order = self._order_from(self.cairo_store), self._order_from(self.mansoura_shop)
        (cairo_order | mansoura_order).action_confirm()
        self.assertEqual(len((cairo_order | mansoura_order).sudo()._create_invoices()), 2)
        self.assertEqual(cairo_order.sudo().invoice_ids.branch_id, self.cairo)
        self.assertEqual(mansoura_order.sudo().invoice_ids.branch_id, self.mansoura)

    def test_invoice_without_order_keeps_branch_written_on_it(self):
        invoice = self.env['account.move'].create({
            'move_type': 'out_invoice', 'partner_id': self.retail.id,
            'invoice_line_ids': [Command.create({
                'product_id': self.product.id, 'quantity': 1, 'price_unit': 100})],
        })
        self.assertFalse(invoice.branch_id)
        invoice.branch_id = self.cairo
        invoice.action_post()
        self.assertEqual(invoice.branch_id, self.cairo)
        self.assertEqual(self._credit_note(invoice).branch_id, self.cairo)

    def test_old_documents_follow_their_warehouse(self):
        """محل عمل سنة ثم عرّف فروعه: القديم يأخذ فرع مخزنه، ولو نُقل المخزن لفرع آخر انتقل معه."""
        warehouse = self.env['stock.warehouse'].create({'name': 'محل طنطا', 'code': 'TANT'})
        order = self._order_from(warehouse, qty=3)
        order.action_confirm()
        invoice = self._invoice(order)
        documents = order, order.sudo().picking_ids, invoice
        self.assertEqual(len(documents[1]), 1)
        for document in documents:
            self.assertFalse(document.branch_id)

        tanta = self.env['wholesale.branch'].create({
            'name': 'طنطا', 'warehouse_ids': [Command.link(warehouse.id)]})
        for document in documents:
            self.assertEqual(document.branch_id, tanta)

        warehouse.branch_id = self.mansoura
        for document in documents:
            self.assertEqual(document.branch_id, self.mansoura)

    # --- تعريف الفروع

    def test_warehouse_belongs_to_one_branch(self):
        self.cairo.warehouse_ids = [Command.link(self.mansoura_store.id)]
        self.assertEqual(self.mansoura_store.branch_id, self.cairo)
        self.assertEqual(self.mansoura.warehouse_ids, self.mansoura_shop)

    def test_admin_fills_branch_screen(self):
        with Form(self.env['wholesale.branch'].with_user(self.admin)) as form:
            form.name = 'طنطا'
            form.user_ids.add(self.salesman)
            form.user_ids.add(self.manager)
        self.assertEqual(form.record.user_ids, self.salesman | self.manager)
        self.assertEqual(form.record.company_id, self.env.company)

    def test_user_may_be_in_several_branches(self):
        (self.cairo | self.mansoura).user_ids = [Command.link(self.salesman.id)]
        self.assertEqual(
            self.env['wholesale.branch'].search([('user_ids', 'in', self.salesman.ids)]),
            self.cairo | self.mansoura)

    def test_only_settings_admin_changes_branches(self):
        Branch = self.env['wholesale.branch']
        for user in self.salesman, self.manager, self.storekeeper:
            self.assertEqual(Branch.with_user(user).search([('name', '=', 'القاهرة')]), self.cairo)
            with self.assertRaises(AccessError):
                Branch.with_user(user).create({'name': 'فرع جديد'})
            with self.assertRaises(AccessError):
                self.cairo.with_user(user).user_ids = [Command.link(user.id)]
            with self.assertRaises(AccessError):
                self.cairo.with_user(user).unlink()
        branch = Branch.with_user(self.admin).create({
            'name': 'فرع جديد', 'warehouse_ids': [Command.link(self.mansoura_store.id)]})
        self.assertEqual(self.mansoura_store.branch_id, branch)

    def test_storekeeper_cannot_move_warehouse_to_another_branch(self):
        warehouse = self.mansoura_store.with_user(self.storekeeper)
        with self.assertRaises(AccessError):
            warehouse.branch_id = self.cairo
        with self.assertRaises(AccessError):
            warehouse.branch_id = False
        with self.assertRaises(AccessError):
            warehouse.create({'name': 'مخزن جديد', 'code': 'NEW1', 'branch_id': self.cairo.id})
        # شاشة المخزن ترسل الفرع كما هو مع أي تعديل آخر، وهذا لا يُمنع.
        warehouse.write({'name': 'مخزن المنصورة الخلفي', 'branch_id': self.mansoura.id})
        warehouse.create({'name': 'مخزن جديد', 'code': 'NEW2', 'branch_id': False})
        self.assertEqual(self.mansoura_store.branch_id, self.mansoura)

    def test_branch_with_warehouses_is_not_deleted(self):
        with self.assertRaises(UserError):
            self.cairo.unlink()
        order = self._order(self.retail)
        # الأرشفة لا تمسح الفرع من أوامره.
        self.cairo.active = False
        self.assertEqual(order.branch_id, self.cairo)
        # شاشة الفرع ترسل هذا الأمر عند رفع المخزن منه.
        self.cairo.warehouse_ids = [Command.unlink(self.cairo_store.id)]
        self.assertTrue(self.cairo_store.exists(), 'رفع المخزن من الفرع حذف المخزن نفسه')
        self.assertFalse(order.branch_id)
        self.cairo.unlink()

    def test_branch_name_is_unique(self):
        with mute_logger('odoo.sql_db'), self.assertRaises(IntegrityError):
            self.env['wholesale.branch'].create({'name': 'القاهرة'})
