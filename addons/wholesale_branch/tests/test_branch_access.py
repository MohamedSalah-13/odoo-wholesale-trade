from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import Form, new_test_user, tagged

from .common import BranchCommon


@tagged('post_install', '-at_install')
class TestBranchAccess(BranchCommon):
    """من يرى ماذا؟ لكل فرع أمر مسلَّم ومفوتر، وكل مستخدم يبحث عن مستندات عميل الجملة."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # "كل المستندات": صلاحية أودو نفسها لا تمنعهم من شيء، فالمنع يأتي من الفرع وحده.
        cls.cairo_seller, cls.mansoura_seller, cls.new_seller = [
            new_test_user(cls.env, login=login, groups='sales_team.group_sale_salesman_all_leads')
            for login in ('cairo_seller', 'mansoura_seller', 'new_seller')]
        cls.mansoura_keeper = new_test_user(
            cls.env, login='mansoura_keeper', groups='stock.group_stock_user')
        cls.accountant, cls.mansoura_accountant = [
            new_test_user(cls.env, login=login, groups='account.group_account_invoice')
            for login in ('accountant', 'mansoura_accountant')]
        cls.cairo.user_ids = [Command.link(cls.cairo_seller.id)]
        cls.mansoura.user_ids = [Command.link(user.id) for user in (
            cls.mansoura_seller, cls.mansoura_keeper, cls.mansoura_accountant)]

    def _sold(self, warehouse, qty=1):
        """أمر مسلَّم ومفوتر من هذا المخزن."""
        order = self._order_from(warehouse, qty=qty)
        order.action_confirm()
        self._deliver(order, qty, backorder=False)
        self._invoice(order)
        return order.sudo()

    def _seen(self, user, model, domain):
        self.env.flush_all()
        self.env.invalidate_all()
        return self.env[model].with_user(user).search(domain).sudo()

    def _orders_of(self, user):
        return self._seen(user, 'sale.order', [('partner_id', '=', self.wholesale.id)])

    # --- مستخدم الفرع يرى فرعه فقط

    def test_seller_sees_orders_of_their_branch_only(self):
        cairo, mansoura = self._sold(self.cairo_store, 2), self._sold(self.mansoura_shop, 3)
        for user, own, other in (
                (self.cairo_seller, cairo, mansoura), (self.mansoura_seller, mansoura, cairo)):
            with self.subTest(user=user.login):
                self.assertEqual(self._orders_of(user), own)
                self.assertEqual(
                    self._seen(user, 'sale.order.line', [('order_partner_id', '=', self.wholesale.id)]),
                    own.order_line)
                # وتقرير المبيعات لا يجمع له بيع الفرع الآخر.
                [[qty]] = self.env['sale.report'].with_user(user)._read_group(
                    [('partner_id', '=', self.wholesale.id)], aggregates=['product_uom_qty:sum'])
                self.assertEqual(qty, own.order_line.product_uom_qty)
                with self.assertRaises(AccessError):
                    other.with_user(user).read(['name'])
                with self.assertRaises(AccessError):
                    other.order_line.with_user(user).read(['name'])

    def test_storekeeper_sees_transfers_of_their_branch_only(self):
        cairo, mansoura = self._sold(self.cairo_store), self._sold(self.mansoura_shop)
        behind_the_shop = self._sold(self.mansoura_store)
        domain = [('partner_id', '=', self.wholesale.id)]
        self.assertEqual(
            self._seen(self.mansoura_keeper, 'stock.picking', domain), (mansoura | behind_the_shop).picking_ids)
        with self.assertRaises(AccessError):
            cairo.picking_ids.with_user(self.mansoura_keeper).read(['name'])

    def test_accountant_of_branch_sees_its_invoices_only(self):
        cairo, mansoura = self._sold(self.cairo_store, 2), self._sold(self.mansoura_shop, 3)
        user = self.mansoura_accountant
        domain = [('partner_id', '=', self.wholesale.id), ('move_type', '=', 'out_invoice')]
        self.assertEqual(self._seen(user, 'account.move', domain), mansoura.invoice_ids)
        self.assertEqual(
            self._seen(user, 'account.move.line', [('partner_id', '=', self.wholesale.id)]).move_id,
            mansoura.invoice_ids)
        [[quantity]] = self.env['account.invoice.report'].with_user(user)._read_group(
            [('partner_id', '=', self.wholesale.id)], aggregates=['quantity:sum'])
        self.assertEqual(quantity, 3)
        with self.assertRaises(AccessError):
            cairo.invoice_ids.with_user(user).read(['name'])

    def test_user_of_two_branches_sees_both(self):
        both = self._sold(self.cairo_store) | self._sold(self.mansoura_shop)
        self.cairo.user_ids = [Command.link(self.mansoura_seller.id)]
        self.assertEqual(self._orders_of(self.mansoura_seller), both)

    def test_change_of_users_works_at_once(self):
        """أودو يحفظ ما يراه كل مستخدم في ذاكرته، فنسأل قبل كل تغيير وبعده."""
        cairo, mansoura = self._sold(self.cairo_store), self._sold(self.mansoura_shop)
        seller = self.new_seller
        self.assertFalse(self._orders_of(seller))
        self.cairo.user_ids = [Command.link(seller.id)]
        self.assertEqual(self._orders_of(seller), cairo)
        self.cairo.user_ids = [Command.unlink(seller.id)]
        self.assertFalse(self._orders_of(seller))
        seller.branch_ids = self.mansoura          # من جهة المستخدم
        self.assertEqual(self._orders_of(seller), mansoura)
        seller.branch_ids = False
        self.assertFalse(self._orders_of(seller))
        # المدير يرى الكل، ثم فرعًا جديدًا ليس فيه شيء، ثم الكل بعد حذف الفرع.
        self.assertEqual(self._orders_of(self.manager), cairo | mansoura)
        new_branch = self.env['wholesale.branch'].create({
            'name': 'طنطا', 'user_ids': [Command.link(self.manager.id)]})
        self.assertFalse(self._orders_of(self.manager))
        new_branch.unlink()
        self.assertEqual(self._orders_of(self.manager), cairo | mansoura)

    # --- من يرى كل الفروع

    def test_manager_and_accountant_without_branch_see_all(self):
        both = self._sold(self.cairo_store) | self._sold(self.mansoura_shop)
        self.assertEqual(self._orders_of(self.manager), both)
        self.assertEqual(
            self._seen(self.accountant, 'account.move', [('partner_id', '=', self.wholesale.id)]), both.invoice_ids)

    def test_manager_of_branch_sees_it_only(self):
        self._sold(self.cairo_store)
        mansoura = self._sold(self.mansoura_shop)
        self.mansoura.user_ids = [Command.link(self.manager.id)]
        self.assertEqual(self._orders_of(self.manager), mansoura)
        # إغلاق الفرع لا يفتح له باقي الفروع.
        self.mansoura.active = False
        self.assertEqual(self._orders_of(self.manager), mansoura)

    def test_settings_admin_sees_all_even_inside_a_branch(self):
        both = self._sold(self.cairo_store) | self._sold(self.mansoura_shop)
        self.admin.group_ids = [Command.link(self.env.ref('sales_team.group_sale_salesman_all_leads').id)]
        self.mansoura.user_ids = [Command.link(self.admin.id)]
        self.assertEqual(self._orders_of(self.admin), both)
        self.assertEqual(self.admin._get_default_warehouse_id(), self.mansoura_shop)      # وأوامره تبدأ في فرعه

    def test_employee_without_branch_sees_no_branch(self):
        self._sold(self.cairo_store)
        no_branch = self._sold(self.env['stock.warehouse'].create({'name': 'مخزن بلا فرع', 'code': 'NOBR'}))
        self.assertEqual(self._orders_of(self.new_seller), no_branch)
        # ومستند بلا فرع يراه مستخدمو الفروع أيضًا.
        self.assertEqual(self._orders_of(self.mansoura_seller), no_branch)

    def test_customer_on_the_website_sees_orders_of_all_branches(self):
        both = self._sold(self.cairo_store) | self._sold(self.mansoura_shop)
        customer = new_test_user(self.env, login='branch_customer', groups='base.group_portal')
        customer.partner_id.parent_id = self.wholesale
        self.assertEqual(self._orders_of(customer), both)

    # --- الكتابة

    def test_other_branch_is_closed_for_writing_too(self):
        cairo = self._order_from(self.cairo_store).with_user(self.mansoura_seller)
        for change in (
                lambda: cairo.write({'client_order_ref': 'x'}), cairo.action_confirm, cairo.unlink,
                lambda: cairo.order_line.write({'product_uom_qty': 5})):
            with self.assertRaises(AccessError), self.cr.savepoint():
                change()
        with self.assertRaises(AccessError):
            self.env['sale.order'].with_user(self.mansoura_seller).create({
                'partner_id': self.wholesale.id, 'warehouse_id': self.cairo_store.id})

    def test_message_names_the_branch(self):
        cairo = self._sold(self.cairo_store)
        for record, user in (
                (cairo, self.mansoura_seller), (cairo.order_line, self.mansoura_seller),
                (cairo.picking_ids, self.mansoura_keeper), (cairo.invoice_ids, self.mansoura_accountant),
                (cairo.invoice_ids.line_ids, self.mansoura_accountant)):
            with self.subTest(model=record._name), self.assertRaisesRegex(AccessError, 'فرع: القاهرة، '):
                record.with_user(user).check_access('read')
        # ومنع سببه شيء آخر تبقى له رسالة أودو: البائع هنا يرى أوامره هو فقط.
        mine_only = new_test_user(self.env, login='mine_only', groups='sales_team.group_sale_salesman')
        self.cairo.user_ids = [Command.link(mine_only.id)]
        with self.assertRaises(AccessError) as error:
            cairo.with_user(mine_only).check_access('read')
        self.assertNotIn('فرع', str(error.exception))

    # --- المستند الجديد يبدأ في فرع المستخدم

    def test_new_order_starts_in_the_branch_of_its_seller(self):
        with Form(self.env['sale.order'].with_user(self.mansoura_seller)) as form:
            form.partner_id = self.wholesale
            self.assertEqual(form.branch_id, self.mansoura)
        self.assertEqual(form.record.warehouse_id, self.mansoura_shop)
        self.assertEqual(self._order(self.wholesale, user=self.cairo_seller).warehouse_id, self.cairo_store)
        # من لا فرع له يأخذ مخزن أودو، كما كان.
        self.assertEqual(self.manager._get_default_warehouse_id(), self.cairo_store)

    def test_customer_of_a_seller_in_another_branch(self):
        """العميل مسجّل عليه بائع القاهرة، ويشتري اليوم من المنصورة."""
        self.wholesale.user_id = self.cairo_seller
        form = Form(self.env['sale.order'].with_user(self.mansoura_seller))
        self.assertEqual(form.branch_id, self.mansoura)                   # قبل اختيار العميل
        form.partner_id = self.wholesale
        order = form.save()
        self.assertEqual((order.user_id, order.branch_id), (self.cairo_seller, self.mansoura))
        # من يعمل لكل الفروع يكتب الأمر للبائع في فرع البائع.
        self.assertEqual(self._order(self.wholesale, user=self.manager).branch_id, self.cairo)

    def test_warehouse_that_the_user_chose(self):
        no_branch = self.env['stock.warehouse'].create({'name': 'مخزن بلا فرع', 'code': 'NOBR'})
        for chosen, expected in (
                (self.mansoura_store, self.mansoura_store),
                (no_branch, self.mansoura_shop), (self.cairo_store, self.mansoura_shop)):   # ليس من مخازن فرعه
            self.mansoura_seller.property_warehouse_id = chosen
            self.assertEqual(self.mansoura_seller._get_default_warehouse_id(), expected)

    def test_new_transfer_starts_in_the_branch_of_the_storekeeper(self):
        def default_type(user):
            return self.env['stock.picking'].with_user(user).with_context(
                restricted_picking_type_code='incoming').default_get(['picking_type_id'])['picking_type_id']

        self.assertEqual(default_type(self.mansoura_keeper), self.mansoura_shop.in_type_id.id)
        self.assertEqual(default_type(self.storekeeper), self.cairo_store.in_type_id.id)

    # --- ما لا يجب أن يخفيه الفرع

    def test_debt_and_credit_limit_count_all_branches(self):
        self._sold(self.cairo_store, 5)                                   # فاتورة 400
        self._order_from(self.cairo_store, qty=2).action_confirm()        # مؤكد 160
        self.assertEqual(self._due(self.wholesale), (400, 160))
        self.wholesale.credit_limit = 600
        order = self._order(self.wholesale, user=self.mansoura_seller)    # 80، والمجموع 640
        self.assertEqual(order.branch_id, self.mansoura)
        self.env.invalidate_all()
        problem = self.wholesale.with_user(self.mansoura_seller)._get_credit_limit_problem(self.env.company, 80)
        self.assertIn('560', problem)
        self.wholesale.credit_limit = 640
        self.assertFalse(
            self.wholesale.with_user(self.mansoura_seller)._get_credit_limit_problem(self.env.company, 80))

    def test_debts_screen_and_statement_count_all_branches(self):
        self._sold(self.cairo_store, 5)
        self._sold(self.mansoura_shop, 1)
        self.mansoura.user_ids = [Command.link(self.manager.id)]
        self.assertEqual(self._debt(self.wholesale, user=self.manager).total, 480)
        self.env.invalidate_all()
        today = fields.Date.today()
        statement = self.env['wholesale.customer.statement'].with_user(self.manager).create({
            'partner_id': self.wholesale.id, 'date_from': today, 'date_to': today})
        self.assertEqual(statement._get_statement()['closing'], 480)

    # --- العمل اليومي

    def test_working_day_inside_one_branch(self):
        """بائع وأمين مخزن ومحاسب، كلهم من المنصورة، من أمر البيع حتى الدفع والمرتجع."""
        self._stock(self.mansoura_shop, 5)
        order = self._order(self.wholesale, qty=5, user=self.mansoura_seller)
        order.action_confirm()
        delivery = order.sudo().picking_ids.with_user(self.mansoura_keeper)
        self._validate(delivery)
        order.with_user(self.mansoura_seller)._create_invoices()
        invoice = order.sudo().invoice_ids.with_user(self.mansoura_accountant)
        invoice.action_post()
        self.env['account.payment.register'].with_user(self.mansoura_accountant).with_context(
            active_model='account.move', active_ids=invoice.ids).create({}).action_create_payments()
        self.assertIn(invoice.payment_state, ('paid', 'in_payment'))
        goods_back = self.env['stock.picking'].with_user(self.mansoura_keeper).browse(
            delivery.action_return()['res_id'])
        goods_back.move_ids.product_uom_qty = 2
        self._validate(goods_back)
        self.assertEqual(goods_back.branch_id, self.mansoura)
        self.assertEqual(order.order_line.qty_delivered, 3)

    def test_goods_sent_from_one_branch_to_another(self):
        """طلب توريد من مخزن القاهرة إلى محل المنصورة: كل أمين مخزن يعمل في تحويله فقط."""
        cairo_keeper = new_test_user(self.env, login='cairo_keeper', groups='stock.group_stock_user')
        self.cairo.user_ids = [Command.link(cairo_keeper.id)]
        self._buy(10, 70)
        self.mansoura_shop.resupply_wh_ids = [Command.link(self.cairo_store.id)]
        self.env['stock.warehouse.orderpoint'].create({
            'product_id': self.product.id, 'warehouse_id': self.mansoura_shop.id,
            'location_id': self.mansoura_shop.lot_stock_id.id,
            'route_id': self.mansoura_shop.resupply_route_ids.id,
            'product_min_qty': 4, 'product_max_qty': 4,
        }).action_replenish()
        moves = self.env['stock.move'].search([
            ('product_id', '=', self.product.id), ('state', 'not in', ('done', 'cancel'))])
        sent = moves.picking_id.filtered(lambda picking: picking.branch_id == self.cairo)
        received = moves.picking_id - sent
        self.assertEqual((len(sent), len(received), received.branch_id), (1, 1, self.mansoura))
        self.env.flush_all()
        self.env.invalidate_all()
        self._validate(sent.with_user(cairo_keeper))
        with self.assertRaises(AccessError):
            received.with_user(cairo_keeper).check_access('read')
        self.env.invalidate_all()
        self._validate(received.with_user(self.mansoura_keeper))
        self.assertEqual(
            self.product.with_context(warehouse_id=self.mansoura_shop.id).qty_available, 4)

    def _order_supplied_from_cairo(self):
        """أمر لبائع المنصورة تأتي بضاعته من مخزن القاهرة، ومعه تحويل القاهرة."""
        self._buy(10, 70)
        self.mansoura_shop.resupply_wh_ids = [Command.link(self.cairo_store.id)]
        route = self.mansoura_shop.resupply_route_ids
        route.sale_selectable = True
        self.env.ref('stock.route_warehouse0_mto').active = True
        order = self._order(self.wholesale, qty=2, user=self.mansoura_seller)
        order.order_line.route_ids = route | self.env.ref('stock.route_warehouse0_mto')
        order.with_user(self.manager).action_confirm()                    # البضاعة ليست في فرع البائع
        self.env.flush_all()
        self.env.invalidate_all()
        return order, order.sudo().picking_ids.filtered(lambda picking: picking.branch_id == self.cairo)

    def test_order_supplied_from_another_branch(self):
        """من يرى الأمر يرى كل تحويلاته، والتصديق لأمين مخزن الفرع الذي عنده البضاعة."""
        order, sent = self._order_supplied_from_cairo()
        with Form(order) as form:
            self.assertEqual(form.state, 'sale')
        self.assertEqual(order.picking_ids.sudo().branch_id, self.cairo | self.mansoura)
        with self.assertRaisesRegex(UserError, 'القاهرة'):
            sent.with_user(self.mansoura_keeper).sudo(False).button_validate()
        cairo_keeper = new_test_user(self.env, login='cairo_keeper', groups='stock.group_stock_user')
        self.cairo.user_ids = [Command.link(cairo_keeper.id)]
        self._validate(sent.with_user(cairo_keeper).sudo(False))

    def test_cancelled_order_stops_the_other_branch_too(self):
        """لو بقي تحويل القاهرة بعد إلغاء الأمر، تخرج بضاعة لا يطلبها أحد."""
        order, sent = self._order_supplied_from_cairo()
        order.sudo().action_unlock()
        self.env.invalidate_all()
        order.action_cancel()
        self.assertEqual((order.state, sent.state), ('cancel', 'cancel'))
