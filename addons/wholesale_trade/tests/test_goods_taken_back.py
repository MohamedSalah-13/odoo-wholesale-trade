from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesaleCommon


@tagged('post_install', '-at_install')
class TestGoodsTakenBack(WholesaleCommon):
    """سطر بكمية سالبة: بضاعة يأخذها المحل من العميل في الطلب نفسه.
    لو سعرها أعلى من سعر العميل فهي خصم مخفي، وقد تجعل الطلب كله بخسارة.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sugar = cls._product('سكر')
        cls.delivery = cls.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'taxes_id': [Command.clear()]})

    def _with_lines(self, *lines, partner=None, **first_line):
        """10 زيت (التكلفة 70، والجملة 80)، ومعها السطور الأخرى."""
        order = self._order(partner or self.wholesale, qty=10, **first_line)
        order.order_line = [Command.create(line) for line in lines]
        return order

    def _back(self, qty, price=None, product=None, **vals):
        vals = {'product_id': (product or self.product).id, 'product_uom_qty': -qty, **vals}
        if price is not None:
            vals['price_unit'] = price
        return vals

    def _assert_refused(self, order, message):
        with self.assertRaisesRegex(UserError, message):
            order.action_confirm()
        self.assertEqual(order.state, 'draft')

    def _assert_confirmed(self, order):
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def test_inflated_return_does_not_hide_a_loss(self):
        """10 قطع بـ 80 وقطعة راجعة بـ 200: الصافي 60 للقطعة، والتكلفة 70."""
        order = self._with_lines(self._back(1, 200))
        self.assertEqual(order.amount_untaxed, 600)
        self._assert_refused(order, 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s\n' % self.product.name)
        order.with_user(self.manager).action_confirm()
        self.assertEqual(order.state, 'sale')
        note = order.sudo().message_ids.filtered(lambda message: 'بصلاحية المدير' in (message.body or ''))
        self.assertIn('أصناف راجعة', note.body)

    def test_return_at_the_customer_price(self):
        for product, price in ((self.product, None), (self.sugar, None), (self.product, 75)):
            with self.subTest(product=product.name, price=price):
                self._assert_confirmed(self._with_lines(self._back(2, price, product)))
        retail = self._with_lines(self._back(1, 100), partner=self.retail)
        self._assert_confirmed(retail)
        self._assert_refused(self._with_lines(self._back(1, 101), partner=self.retail), 'أصناف راجعة')

    def test_order_of_returned_goods_only(self):
        """العميل رجّع بضاعة ولم يشترِ شيئًا."""
        for price, allowed in ((80, True), (85, False)):
            with self.subTest(price=price):
                order = self._order(self.wholesale, qty=-2, price_unit=price)
                if allowed:
                    self._assert_confirmed(order)
                else:
                    self._assert_refused(order, 'أصناف راجعة')

    def test_return_by_the_dozen(self):
        """الدستة 960، والقطعة 80."""
        self._assert_confirmed(self._with_lines(self._back(1, 960, product_uom_id=self.dozen.id)))
        self._assert_refused(self._with_lines(self._back(1, 961, product_uom_id=self.dozen.id)), 'أصناف راجعة')
        self._assert_refused(self._with_lines(self._back(12, 81)), 'أصناف راجعة')

    def test_return_with_vat(self):
        """السعر المكتوب شامل الضريبة: 80 = 70.18 قبلها. المقارنة قبل الضريبة في السطرين."""
        self.product.taxes_id = self._tax('ق.م 14% شاملة', 14, included=True)
        self._assert_confirmed(self._with_lines(self._back(3)))
        self._assert_refused(self._with_lines(self._back(3, 81)), 'أصناف راجعة')

    def test_piaster_of_rounding_is_not_a_loss(self):
        """80.10 شاملة = 70.263 قبل الضريبة. بعد تقريب قيمة السطر: 10 قطع ← 70.263 للقطعة، وقطعتان ← 70.265."""
        self.product.write({'wholesale_price': 80.10, 'taxes_id': self._tax('ق.م 14% شاملة', 14, included=True)})
        self._assert_confirmed(self._with_lines(self._back(2)))
        # باع قطعة واحدة (70.26) وأخذ دستة قديمة: الفرق 4 قروش في الدستة كلها.
        order = self._order(self.wholesale, qty=1)
        order.order_line = [Command.create(self._back(1, product_uom_id=self.dozen.id))]
        self._assert_confirmed(order)

    def test_return_with_a_discount_on_the_order(self):
        """خصم 2% على الطلب كله يسري على الراجع أيضًا، فيُخصم من سعره قبل المقارنة."""
        for price, allowed in ((80, True), (82, False)):
            with self.subTest(price=price):
                order = self._with_lines(self._back(1, price))
                self.env['sale.order.discount'].create({
                    'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': 0.02,
                }).action_apply_discount()
                if allowed:
                    self._assert_confirmed(order)
                else:
                    self._assert_refused(order, 'أصناف راجعة')

    def test_sold_cheap_and_taken_back_at_the_full_price(self):
        """باع 100 قطعة بـ 70 وأخذ 90 بـ 80: العميل أخذ 10 قطع ومعها 200 جنيه."""
        order = self._order(self.wholesale, qty=100, price_unit=70)
        order.order_line = [Command.create(self._back(90, 80))]
        self._assert_refused(order, 'أصناف راجعة')
        order.order_line[1].price_unit = 70
        self._assert_confirmed(order)

    def test_negative_service_is_a_discount(self):
        """الخدمة لا ترجع للمحل: -1 توصيل بـ 200 معناها خصم 200 من سعر الزيت."""
        self._assert_refused(self._with_lines(self._back(1, 200, self.delivery)), 'خصم يحتاج موافقة المدير: توصيل')
        self._assert_confirmed(self._with_lines({'product_id': self.delivery.id, 'product_uom_qty': 1}))

    def test_discount_without_goods(self):
        """خصم بلا بضاعة يُخصم منها: المحل يدفع للعميل بلا مقابل."""
        discount = {'name': 'خصم خاص', 'product_uom_qty': 1, 'price_unit': -200, 'tax_ids': False}
        only_discount = self.env['sale.order'].with_user(self.salesman).create({
            'partner_id': self.wholesale.id, 'order_line': [Command.create(discount)]})
        self._assert_refused(only_discount, 'خصم يحتاج موافقة المدير: خصم خاص')
        # نفس الكمية خرجت ورجعت، فلا تتبقى بضاعة تتحمل الخصم.
        self._assert_refused(self._with_lines(self._back(10), discount), 'خصم يحتاج موافقة المدير')
        transport = {'name': 'مصاريف نقل', 'product_uom_qty': 1, 'price_unit': 1, 'tax_ids': False}
        order = self.env['sale.order'].with_user(self.salesman).create({
            'partner_id': self.wholesale.id, 'order_line': [Command.create(transport), Command.create(discount)]})
        self._assert_refused(order, 'أقل من التكلفة: مصاريف نقل')
