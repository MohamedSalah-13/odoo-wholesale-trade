from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestChangeAfterConfirm(WholesaleCommon):
    """طلب مؤكد فتح المدير قفله: كل تعديل يُفحص بقواعد التأكيد نفسها."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # تغيير الكمية في طلب مؤكد يرسل رسالة للمتابعين، وأودو يرفض إرسالها من مستخدم بلا بريد.
        cls.salesman.email = 'salesman@example.com'
        cls.sugar = cls._product('سكر')
        # أول خصم على الطلب كله يحتاج هذا الصنف، والبائع لا يستطيع إنشاءه.
        cls.env.company.sale_discount_product_id = cls.env['product.product'].create({
            'name': 'خصم', 'type': 'service', 'invoice_policy': 'order', 'taxes_id': [Command.clear()]})

    def _unlocked(self, price=None, confirm_as=None):
        """طلب 10 زيت بـ 80 (التكلفة 70) مؤكد، وفتح المدير قفله. price: سعر كتبه البائع بيده."""
        order = self._order(self.wholesale, qty=10)
        if price:
            order.order_line.price_unit = price
        order.with_user(confirm_as or self.salesman).action_confirm()
        order.with_user(self.manager).action_unlock()
        self.assertFalse(order.locked)
        return order

    def _assert_refused(self, message, change):
        with self.assertRaisesRegex(UserError, message):
            change()

    def _notes(self, order):
        return order.sudo().message_ids.filtered(
            lambda message: 'تم التعديل بصلاحية المدير' in (message.body or ''))

    def test_only_the_manager_unlocks(self):
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self.assertTrue(order.locked)
        self._assert_refused('لمدير المبيعات فقط', order.action_unlock)
        self._assert_refused('لمدير المبيعات فقط', lambda: order.write({'locked': False}))
        self.assertTrue(order.locked)
        order.with_user(self.manager).action_unlock()
        self.assertFalse(order.locked)

    def test_price_below_cost_after_unlock(self):
        order = self._unlocked()
        self._assert_refused('أقل من التكلفة', lambda: order.order_line.write({'price_unit': 69}))
        self._assert_refused('أقل من التكلفة', lambda: order.write(
            {'order_line': [Command.update(order.order_line.id, {'discount': 20})]}))
        # عبر الـ API: سطر من عرض سعر لم يُفحص، نُقل إلى الطلب المؤكد.
        quotation = self._order(self.wholesale, qty=1)
        quotation.order_line.price_unit = 1
        self._assert_refused('أقل من التكلفة', lambda: quotation.order_line.write({'order_id': order.id}))
        order.order_line.price_unit = 75
        self.assertEqual(order.amount_total, 750)

    def test_quantity_over_the_limit_after_unlock(self):
        self.wholesale.credit_limit = 1000
        order = self._unlocked()                          # 800
        self._assert_refused('حد الائتمان', lambda: order.order_line.write({'product_uom_qty': 13}))
        order.order_line.product_uom_qty = 12             # 960
        self.assertEqual(self._due(self.wholesale), (0, 960))

    def test_inflated_return_after_unlock(self):
        order = self._unlocked()
        returned = {'product_id': self.product.id, 'product_uom_qty': -1, 'price_unit': 200}
        self._assert_refused('أصناف راجعة', lambda: order.write({'order_line': [Command.create(returned)]}))
        # عبر الـ API: السطر وحده، ورقم الطلب فيه أو في الـ context.
        lines = self.env['sale.order.line'].with_user(self.salesman)
        self._assert_refused('أصناف راجعة', lambda: lines.create({**returned, 'order_id': order.id}))
        self._assert_refused('أصناف راجعة', lambda: lines.with_context(default_order_id=order.id).create(returned))
        self.assertEqual(len(order.order_line), 1)

    def test_discount_after_unlock(self):
        """زر "خصم" على طلب مؤكد: 15% = 68 للقطعة، و2% = 78.40."""
        def apply(discount_type, percent):
            self.env['sale.order.discount'].with_user(self.salesman).create({
                'sale_order_id': order.id, 'discount_type': discount_type, 'discount_percentage': percent,
            }).action_apply_discount()
        for discount_type in ('so_discount', 'sol_discount'):
            with self.subTest(discount_type=discount_type):
                order = self._unlocked()
                self._assert_refused('أقل من التكلفة', lambda: apply(discount_type, 0.15))
                apply(discount_type, 0.02)
                self.assertEqual(order.amount_untaxed, 784)

    def test_invoice_moved_to_another_customer(self):
        """الدين ينتقل إلى عميل عليه 700 وحده 1000."""
        other = self.env['res.partner'].create({'name': 'عميل آخر', 'credit_limit': 1000})
        self._order(other, qty=7, price_unit=100).action_confirm()
        order = self._unlocked()
        self._assert_refused('حد الائتمان', lambda: order.write({'partner_invoice_id': other.id}))

    def test_price_tier_changed_after_unlock(self):
        """تغيير نوع السعر يعيد تسعير السطور: 800 تصبح 1000."""
        self.wholesale.credit_limit = 800
        order = self._unlocked()
        self._assert_refused('حد الائتمان', lambda: order.write({'price_tier': 'retail'}))
        self.assertEqual(order.amount_total, 800)

    def test_prices_turned_into_tax_included(self):
        """أودو 20 يخفي اختيار "شامل الضريبة" بعد التأكيد ولا يمنعه على السيرفر: 79 تصبح 69.30 قبل الضريبة."""
        self.product.taxes_id = self._tax('ق.م 14%', 14, included=None)
        order = self._order(self.wholesale, qty=10, price_unit=79)
        order.action_confirm()
        self._assert_refused('أقل من التكلفة', lambda: order.write({'document_tax_mode': 'tax_included'}))

    def test_storekeeper_delivers_an_extra_product(self):
        """أودو يضيف للصنف الزائد سطرًا في الطلب باسم أمين المخزن، والتسليم لا يتوقف."""
        self.wholesale.credit_limit = 640
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -2})]
        order.action_confirm()
        storekeeper = new_test_user(self.env, login='trade_storekeeper', groups='stock.group_stock_user')
        delivery = order.picking_ids.filtered(lambda picking: picking.picking_type_code == 'outgoing')
        delivery.with_user(storekeeper).move_ids = [Command.create({
            'product_id': self.sugar.id, 'product_uom_qty': 1, 'uom_id': self.unit.id,
            'location_id': delivery.location_id.id, 'location_dest_id': delivery.location_dest_id.id})]
        self._validate(delivery.with_user(storekeeper))
        self.assertIn(self.sugar, order.order_line.product_id)

    def test_swapping_products_in_one_save(self):
        """الحد يساوي الطلب بالضبط. زيت أقل وسكر أكثر في حفظ واحد: الدين في النهاية لم يزد."""
        self.wholesale.credit_limit = 800
        order = self._unlocked()
        order.write({'order_line': [
            Command.create({'product_id': self.sugar.id, 'product_uom_qty': 10}),
            Command.update(order.order_line.id, {'product_uom_qty': 0})]})
        self.assertEqual(self._due(self.wholesale), (0, 800))

    def test_approved_loss_can_only_get_smaller(self):
        """المدير وافق على 10 قطع بـ 60 (التكلفة 70)، ثم ارتفعت التكلفة إلى 75."""
        order = self._unlocked(price=60, confirm_as=self.manager)
        self.product.standard_price = 75
        order.client_order_ref = 'رقم أمر العميل'
        order.order_line.name = 'زيت عباد الشمس'
        self._assert_refused('أقل من التكلفة', lambda: order.order_line.write({'price_unit': 59}))
        self._assert_refused('أقل من التكلفة', lambda: order.order_line.write({'product_uom_qty': 11}))
        order.order_line.product_uom_qty = 9
        order.order_line.price_unit = 65
        self.assertEqual(order.amount_untaxed, 585)

    def test_manager_change_is_logged(self):
        order = self._unlocked()
        manager_order = order.with_user(self.manager)
        manager_order.order_line.price_unit = 75
        self.assertFalse(self._notes(order))
        manager_order.order_line.price_unit = 60
        self.assertIn('أقل من التكلفة', self._notes(order).body)
        # المدير وافق على الخسارة، فلا تُسجَّل مرة أخرى مع كل حفظ.
        manager_order.client_order_ref = 'رقم أمر العميل'
        manager_order.order_line.name = 'زيت عباد الشمس'
        self.assertEqual(len(self._notes(order)), 1)

    def test_confirming_without_the_button(self):
        """عبر الـ API يستطيع البائع كتابة الحالة مباشرة، في طلب موجود أو جديد."""
        order = self._order(self.wholesale, qty=10, price_unit=60)
        self._assert_refused('أقل من التكلفة', lambda: order.write({'state': 'sale'}))
        self.assertEqual(order.state, 'draft')
        self.wholesale.credit_limit = 1000
        for message, line in (('أقل من التكلفة', {'product_uom_qty': 1, 'price_unit': 60}),
                              ('حد الائتمان', {'product_uom_qty': 13})):
            with self.subTest(message=message):
                self._assert_refused(message, lambda: self.env['sale.order'].with_user(self.salesman).create({
                    'partner_id': self.wholesale.id, 'state': 'sale',
                    'order_line': [Command.create({'product_id': self.product.id, **line})]}))
