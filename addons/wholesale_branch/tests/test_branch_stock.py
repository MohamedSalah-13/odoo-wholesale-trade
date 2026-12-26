from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged

from .common import BranchCommon


@tagged('post_install', '-at_install')
class TestBranchStock(BranchCommon):
    """البائع يبيع من مخازن فرعه، وما لا يوجد فيها يحتاج مدير المبيعات. لكل اختبار صنف جديد بلا مخزون."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.seller = new_test_user(
            cls.env, login='stock_seller', groups='sales_team.group_sale_salesman_all_leads')
        cls.mansoura.user_ids = [Command.link(cls.seller.id)]
        cls.product = cls._product('سكر 1 كيلو')

    def _sale(self, qty, user=None, **line_vals):
        return self._order(self.wholesale, qty=qty, user=user or self.seller, **line_vals)

    def _refused(self, order, *words):
        """البائع لا يستطيع التأكيد، والرسالة فيها هذه الكلمات بالترتيب."""
        with self.assertRaisesRegex(UserError, '.*'.join(words)):
            order.action_confirm()
        self.env.invalidate_all()
        self.assertEqual(order.state, 'draft')

    def _notes(self, order):
        return ' '.join(str(body) for body in order.sudo().message_ids.mapped('body'))

    # --- المخزن

    def test_seller_chooses_only_warehouses_of_their_branch(self):
        no_branch = self.env['stock.warehouse'].create({'name': 'المخزن الرئيسي', 'code': 'MAIN'})
        order = self._sale(1)
        self.assertEqual(order.warehouse_id, self.mansoura_shop)
        order.warehouse_id = self.mansoura_store
        for warehouse in (self.cairo_store, no_branch):
            with self.subTest(warehouse=warehouse.name), self.assertRaisesRegex(UserError, 'محل المنصورة'):
                order.warehouse_id = warehouse
            self.env.invalidate_all()
            with self.subTest(new_order_in=warehouse.name), self.assertRaises(UserError):
                order.copy({'warehouse_id': warehouse.id})
        self.assertEqual(order.warehouse_id, self.mansoura_store)

    def test_list_of_warehouses_on_the_order(self):
        def listed(user):
            domain = self.env['sale.order'].with_user(user)._fields['warehouse_id'].get_description(
                self.env(user=user), ['domain'])['domain']
            return self.env['stock.warehouse'].search(domain)

        own = self.mansoura_shop | self.mansoura_store
        self.assertEqual(listed(self.seller), own)
        self.assertEqual(listed(self.manager) & (own | self.cairo_store), own | self.cairo_store)

    def test_manager_chooses_any_warehouse(self):
        order = self._sale(1, user=self.manager)
        for warehouse in (self.mansoura_shop, self.cairo_store):
            order.warehouse_id = warehouse
            self.assertEqual(order.warehouse_id, warehouse)

    def test_branch_without_warehouses_yet(self):
        """الموظفون يُضافون إلى الفرع قبل ربط مخازنه، والبيع لا يتوقف بينهما."""
        no_branch = self.env['stock.warehouse'].create({'name': 'محل طنطا', 'code': 'TNTA'})
        seller = new_test_user(self.env, login='tanta_seller', groups='sales_team.group_sale_salesman_all_leads')
        seller.property_warehouse_id = no_branch
        tanta = self.env['wholesale.branch'].create({'name': 'طنطا', 'user_ids': [Command.link(seller.id)]})
        order = self._sale(1, user=seller)
        self.assertEqual(order.warehouse_id, no_branch)
        order.action_confirm()                                            # بلا فرع، فلا تُفحص الكمية
        tanta.warehouse_ids = no_branch
        self.assertEqual(self._sale(1, user=seller).branch_id, tanta)

    # --- الكمية عند التأكيد

    def test_goods_that_the_branch_does_not_have(self):
        self._stock(self.mansoura_shop, 4)
        self._stock(self.cairo_store, 20)
        self._sale(4).action_confirm()
        self._refused(self._sale(1), 'لا تكفي في فرع المنصورة', 'سكر 1 كيلو', 'المطلوب 1 ', 'الموجود 0', 'القاهرة 20')

    def test_all_warehouses_of_the_branch_count(self):
        """المحل فيه 1 والمخزن خلفه فيه 3. البضاعة في الفرع، فلا داعي للمدير."""
        self._stock(self.mansoura_shop, 1)
        self._stock(self.mansoura_store, 3)
        self._refused(self._sale(5), 'المطلوب 5 ', 'الموجود 4')
        self._sale(4).action_confirm()

    def test_manager_approves_and_it_is_logged(self):
        order = self._sale(3)
        self._refused(order, 'اطلب من مدير المبيعات')
        order.with_user(self.manager).action_confirm()
        self.assertEqual(order.state, 'sale')
        self.assertIn('لا تكفي في فرع المنصورة', self._notes(order))

    def test_one_message_for_all_problems(self):
        self._refused(self._sale(3, price_unit=50), 'أقل من التكلفة', 'سكر 1 كيلو\nأصناف لا تكفي')

    def test_customer_on_the_website_sees_no_quantities(self):
        customer = new_test_user(self.env, login='stock_customer', groups='base.group_portal')
        customer.partner_id.parent_id = self.wholesale
        # الموقع يؤكد باسم العميل وبصلاحية كاملة.
        with self.assertRaisesRegex(UserError, 'مندوب المبيعات') as refusal:
            self._sale(3).with_user(customer).sudo().action_confirm()
        self.assertNotRegex(str(refusal.exception), 'سكر|المنصورة|3')

    def test_same_product_in_two_lines_and_in_dozens(self):
        self._stock(self.mansoura_shop, 13)
        order = self._sale(1, product_uom_id=self.dozen.id)
        # وما يرجعه العميل في الأمر نفسه لا يُطرح: البضاعة تخرج له قبل أن يُفحص الراجع.
        order.order_line = [
            Command.create({'product_id': self.product.id, 'product_uom_qty': qty}) for qty in (2, -4)]
        self._refused(order, 'المطلوب 14 ', 'الموجود 13')
        order.order_line[1].product_uom_qty = 1
        order.action_confirm()

    def test_orders_confirmed_together(self):
        self._stock(self.mansoura_shop, 5)
        orders = self._sale(3) | self._sale(3)
        with self.assertRaisesRegex(UserError, '%s.*\n.*الموجود 2' % orders[1].name):
            orders.action_confirm()

    def test_what_has_no_stock_is_not_checked(self):
        """خدمة، وصنف لا تُتابع كميته، وبضاعة يرجعها العميل."""
        self._stock(self.mansoura_shop, 1)
        service = self._product('توصيل', type='service', is_storable=False, standard_price=0)
        loose = self._product('أكياس', is_storable=False)
        order = self._sale(1)
        order.order_line = [
            Command.create({'product_id': service.id, 'product_uom_qty': 1}),
            Command.create({'product_id': loose.id, 'product_uom_qty': 50}),
            Command.create({'product_id': self._product('سكر راجع').id, 'product_uom_qty': -2})]
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_product_bought_for_each_order(self):
        """الشراء عند الطلب على الصنف نفسه قرار الشركة. لكن لو اختاره البائع في السطر، فالبضاعة ليست في الفرع."""
        make_to_order = self.env.ref('stock.route_warehouse0_mto')
        make_to_order.active = True
        make_to_order.sale_selectable = make_to_order.product_selectable = True
        order = self._sale(2, route_ids=[Command.link(make_to_order.id)])
        self._refused(order, 'المطلوب 2 ')
        order.order_line.route_ids = False
        self.env['product.supplierinfo'].create({
            'product_tmpl_id': self.product.product_tmpl_id.id, 'partner_id': self.retail.id, 'price': 70})
        self.product.route_ids = make_to_order
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_warehouse_without_branch_is_not_checked(self):
        order = self._sale(3, user=self.manager)
        order.warehouse_id = self.env['stock.warehouse'].create({'name': 'المخزن الرئيسي', 'code': 'MAIN'})
        order.action_confirm()
        self.assertNotIn('لا تكفي', self._notes(order))

    # --- التعديل بعد التأكيد

    def test_more_goods_after_confirming(self):
        self._stock(self.mansoura_shop, 5)
        order = self._sale(3)
        order.action_confirm()
        order.sudo().action_unlock()
        order.order_line.product_uom_qty = 5                              # 3 محجوزة له و2 متاحة
        with self.assertRaisesRegex(UserError, 'تعديل.*\n.*المطلوب 6 .*الموجود 5'):
            order.order_line.product_uom_qty = 6
        self.env.invalidate_all()
        self.assertEqual(order.order_line.product_uom_qty, 5)
        with self.assertRaisesRegex(UserError, 'أكياس'):
            order.order_line = [Command.create({'product_id': self._product('أكياس').id, 'product_uom_qty': 1})]

    def test_what_the_manager_approved_stays_approved(self):
        self._stock(self.mansoura_shop, 5)
        order = self._sale(9)
        order.with_user(self.manager).action_confirm()
        order.sudo().action_unlock()
        self.env.invalidate_all()
        order.order_line.product_uom_qty = 8
        order.order_line.price_unit = 85
        self.assertEqual(order.order_line.product_uom_qty, 8)
        with self.assertRaisesRegex(UserError, 'المطلوب 9 .*الموجود 5'):
            order.order_line.product_uom_qty = 9

    def test_delivered_goods_are_not_needed_again(self):
        self._stock(self.mansoura_shop, 5)
        order = self._sale(5)
        order.action_confirm()
        self._deliver(order, 3, backorder=True)
        order.sudo().action_unlock()
        self._stock(self.mansoura_shop, 1)
        self.env.invalidate_all()
        order.order_line.product_uom_qty = 6                              # بقي 3: 2 محجوزة و1 متاحة
        self.assertEqual(order.order_line.product_uom_qty, 6)
        with self.assertRaisesRegex(UserError, 'المطلوب 4 .*الموجود 3'):
            order.order_line.product_uom_qty = 7
