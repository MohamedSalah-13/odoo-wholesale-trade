from odoo.exceptions import UserError
from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesaleCommon

SOLD = 'أصناف سعرها أقل من التكلفة: %s'
RETURNED = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'
DISCOUNT = 'خصم يحتاج موافقة المدير: %s'


@tagged('post_install', '-at_install')
class TestCombo(WholesaleCommon):
    """الكومبو: عدة أصناف بسعر واحد، يوزّعه أودو على أصنافه بنسبة أسعارها وليس بنسبة تكلفتها.
    هنا زيت (التكلفة 70، القطاعي 100، الجملة 80) وسكر (التكلفة 30، القطاعي 50، الجملة 40).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # تغيير الكمية في طلب مؤكد يرسل رسالة للمتابعين، وأودو يرفض إرسالها من مستخدم بلا بريد.
        cls.salesman.email = 'salesman@example.com'
        cls.sugar = cls._product(
            'سكر 1 كيلو', list_price=50, half_wholesale_price=45, wholesale_price=40, standard_price=30)
        cls.delivery = cls.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'taxes_id': [Command.clear()]})
        cls.combo = cls._combo('عرض رمضان', 120, cls.product, cls.sugar)

    def _offer(self, price, qty=1, **options):
        """طلب كومبو سعره price. options: انظر _combo_order."""
        self.combo.list_price = price
        return self._combo_order(self.combo, qty, **options)

    def _assert_confirmed(self, order):
        order.action_confirm()
        self.assertEqual(order.state, 'sale')

    def _assert_refused(self, change, *problems):
        """البائع يُمنع، ويرى هذه المشاكل وحدها."""
        with self.assertRaises(UserError) as error:
            change()
        self.assertEqual(str(error.exception).split('\n')[1:-1], list(problems))

    def _unlocked(self, order, confirm_as=None):
        order.with_user(confirm_as or self.salesman).action_confirm()
        order.with_user(self.manager).action_unlock()
        return order

    def test_the_whole_combo_is_compared_with_its_cost(self):
        """تكلفته 100. بـ 104 ربح، مع أن نصيب الزيت 69.33 أقل من تكلفته. وبـ 99 خسارة."""
        order = self._offer(104)
        self.assertEqual(order.order_line.mapped('price_unit'), [0, 69.33, 34.67])
        self._assert_confirmed(order)
        self._assert_confirmed(self._offer(100))
        self._assert_refused(self._offer(99).action_confirm, SOLD % 'عرض رمضان')
        # خصم السطر: البائع يكتبه في سطر الكومبو، وأودو ينسخه إلى أصنافه.
        self._assert_confirmed(self._offer(125, discount=20))
        self._assert_refused(self._offer(125, discount=21).action_confirm, SOLD % 'عرض رمضان')

    def test_every_line_is_compared_alone(self):
        """ربح سطر لا يخفي خسارة سطر آخر، ولو كان كومبو من النوع نفسه."""
        oil = {'product_id': self.product.id, 'price_unit': 100}
        self._assert_refused(self._offer(99, lines=[oil]).action_confirm, SOLD % 'عرض رمضان')
        self._assert_refused(self._offer(150, lines=[{**oil, 'price_unit': 69}]).action_confirm, SOLD % 'زيت 1 لتر')
        order = self._offer(120)
        self._add_combo(order, self.combo, discount=20)                              # 96
        self._assert_refused(order.action_confirm, SOLD % 'عرض رمضان')

    def test_many_combos_and_many_pieces(self):
        """زيت و3 سكر: التكلفة 160. السكر في 3 اختيارات، أو في سطر واحد كميته 3."""
        big = self._combo('عرض العائلة', 160, self.product, *[self.sugar] * 3)
        for qty in (1, 2, 7):
            for price, allowed in ((160, True), (159.8, False)):
                with self.subTest(qty=qty, price=price):
                    big.list_price = price
                    order = self._combo_order(big, qty)
                    self.assertAlmostEqual(order.amount_untaxed, price * qty)
                    if allowed:
                        self._assert_confirmed(order)
                    else:
                        self._assert_refused(order.action_confirm, SOLD % 'عرض العائلة')
        for price, allowed in ((96, True), (95.9, False)):
            with self.subTest(price=price):
                order = self._offer(price)                                           # الزيت 64، والسكر 32
                order.order_line[2].product_uom_qty = 3
                if allowed:
                    self._assert_confirmed(order)
                else:
                    self._assert_refused(order.action_confirm, SOLD % 'عرض رمضان')

    def test_vat_included(self):
        """السعر 114 شامل 14% ضريبة = 100 قبلها. لكن كل صنف وحده 33.33، والمجموع 99.99."""
        vat = self._tax('ق.م 14% شاملة', 14, included=True)
        goods = [self._product(name, standard_price=cost, taxes_id=[Command.set(vat.ids)])
                 for name, cost in (('زيت', 40), ('سكر', 30), ('أرز', 30))]
        offer = self._combo('عرض شامل', 114, *goods)
        order = self._combo_order(offer)
        self.assertEqual(order.order_line.mapped('price_subtotal'), [0, 33.33, 33.33, 33.33])
        self._assert_confirmed(order)
        # 113.70 أعلى من التكلفة، والضريبة ليست ربحًا: 99.75 قبلها.
        offer.list_price = 113.7
        self._assert_refused(self._combo_order(offer).action_confirm, SOLD % 'عرض شامل')

    def test_old_cost_of_the_combo_itself(self):
        """صنف عادي له تكلفة، ثم حوّله صاحبه إلى كومبو: تكلفته الآن تكلفة أصنافه فقط."""
        self.combo.standard_price = 500
        self._assert_confirmed(self._offer(150))

    def test_discount_on_the_whole_order(self):
        """104 بعد خصم 3% = 100.88، وبعد خصم 5% = 98.80."""
        for percent, allowed in ((0.03, True), (0.05, False)):
            with self.subTest(percent=percent):
                order = self._offer(104, 10)
                self._discount(order, percent)
                self.assertAlmostEqual(order.amount_untaxed, 1040 * (1 - percent))
                if allowed:
                    self._assert_confirmed(order)
                else:
                    self._assert_refused(order.action_confirm, SOLD % 'عرض رمضان')

    def test_approved_loss_can_only_get_smaller(self):
        """المدير وافق على كومبو بـ 96 (التكلفة 100). بعدها يعدّل البائع ما يشاء، دون أن تزيد الخسارة."""
        order = self._unlocked(self._offer(96), confirm_as=self.manager)
        note = order.sudo().message_ids.filtered(lambda message: 'بصلاحية المدير' in (message.body or ''))
        self.assertIn(SOLD % 'عرض رمضان', note.body)
        combo_line, oil, sugar = order.order_line
        self.assertEqual((oil.price_unit, sugar.price_unit), (64, 32))
        order.client_order_ref = 'رقم أمر العميل'
        self._assert_refused(lambda: oil.write({'price_unit': 63}), SOLD % 'عرض رمضان')
        two_combos = [Command.update(line.id, {'product_uom_qty': 2}) for line in order.order_line]
        self._assert_refused(lambda: order.write({'order_line': two_combos}), SOLD % 'عرض رمضان')
        # نقل 4 جنيهات من صنف إلى صنف: سعر الكومبو كما هو.
        order.write({'order_line': [
            Command.update(oil.id, {'price_unit': 60}), Command.update(sugar.id, {'price_unit': 36})]})
        self.assertEqual(order.amount_untaxed, 96)
        # رفع البائع السعر إلى 98، فلا يعود إلى 96.
        oil.price_unit = 62
        self._assert_refused(lambda: oil.write({'price_unit': 60}), SOLD % 'عرض رمضان')

    def test_combo_added_to_a_confirmed_order(self):
        """شاشة الطلب ترسل السطر الرئيسي وأصنافه في حفظ واحد، وتربطها برقم مؤقت."""
        for price, allowed in ((104, True), (99, False)):
            with self.subTest(price=price):
                order = self._unlocked(self._order(self.retail))
                oil, sugar = self.combo.combo_ids.combo_item_ids
                change = {'order_line': [
                    Command.create({'product_id': self.combo.id, 'virtual_id': 'offer', 'price_unit': 0}),
                    Command.create({'product_id': self.product.id, 'combo_item_id': oil.id,
                                    'linked_virtual_id': 'offer', 'price_unit': round(price * 2 / 3, 2)}),
                    Command.create({'product_id': self.sugar.id, 'combo_item_id': sugar.id,
                                    'linked_virtual_id': 'offer', 'price_unit': round(price / 3, 2)})]}
                if allowed:
                    order.write(change)
                    self.assertAlmostEqual(order.amount_untaxed, 100 + price)
                    self._assert_confirmed(order.copy())
                else:
                    self._assert_refused(lambda: order.write(change), SOLD % 'عرض رمضان')

    def test_combo_taken_back(self):
        """يرجع بمجموع أسعار أصنافه لهذا العميل على الأكثر، مهما كان نصيب كل صنف من السعر."""
        self.product.wholesale_price, self.sugar.wholesale_price = 70, 50            # ونصيب الزيت من 120: 80
        for partner, limit in ((self.retail, 150), (self.half, 135), (self.wholesale, 120)):
            with self.subTest(partner=partner.name):
                self._assert_confirmed(self._offer(limit, -2, partner=partner))
                self._assert_refused(
                    self._offer(limit + 1, -2, partner=partner).action_confirm, RETURNED % 'عرض رمضان')

    def test_taken_back_from_a_cheap_combo(self):
        """باع الكومبو بالتكلفة (100) وأخذ منه الزيت بـ 100: العميل أخذ السكر مجانًا."""
        oil_back = {'product_id': self.product.id, 'product_uom_qty': -1, 'price_unit': 100}
        self._assert_refused(self._offer(100, lines=[oil_back]).action_confirm, RETURNED % 'زيت 1 لتر')
        self._assert_confirmed(self._offer(100, lines=[{**oil_back, 'price_unit': 66.67}]))
        # والعكس: باع الزيت وحده بـ 70، وأخذه في كومبو. أقصى سعر للكومبو 70 + 50.
        cheap_oil = {'product_id': self.product.id, 'price_unit': 70}
        self._assert_refused(self._offer(121, -1, lines=[cheap_oil]).action_confirm, RETURNED % 'عرض رمضان')
        self._assert_confirmed(self._offer(120, -1, lines=[cheap_oil]))

    def test_combo_with_a_service(self):
        """التوصيل بلا تكلفة عند البيع. ولا يرجع للمحل، فلا يُردّ إلا ثمن الزيت."""
        offer = self._combo('زيت مع التوصيل', 70, self.product, self.delivery)
        self._assert_confirmed(self._combo_order(offer))
        offer.list_price = 100
        self._assert_confirmed(self._combo_order(offer, -1))
        offer.list_price = 101
        self._assert_refused(self._combo_order(offer, -1).action_confirm, RETURNED % 'زيت مع التوصيل')
        services = self._combo('توصيل فقط', 50, self.delivery)
        self._assert_refused(self._combo_order(services, -1).action_confirm, DISCOUNT % 'توصيل فقط')

    def test_optional_product_is_not_part_of_the_combo(self):
        """أودو يربط الصنف الاختياري بسطر الكومبو أيضًا، لكن سعره له وحده: ربح الكومبو لا يغطي خسارته."""
        order = self._offer(150)
        order.order_line = [Command.create({
            'product_id': self.product.id, 'price_unit': 60, 'linked_line_id': order.order_line[0].id})]
        self._assert_refused(order.action_confirm, SOLD % 'زيت 1 لتر')

    def test_links_written_by_the_api(self):
        """لا يهرب سطر من الفحص: مربوط بطلب آخر، أو بنفسه، أو سطره الرئيسي كميته مختلفة."""
        other = self._offer(150)
        order = self._offer(150)
        combo_line, oil, sugar = order.order_line
        oil.price_unit = 60
        for linked_line in (other.order_line[0], oil):
            oil.linked_line_id = linked_line
            self._assert_refused(order.action_confirm, SOLD % 'زيت 1 لتر')
        oil.linked_line_id = combo_line
        self._assert_confirmed(order)                                                # 60 + 50
        for qty, name in ((1000, 'عرض رمضان'), (0, 'زيت 1 لتر')):
            with self.subTest(qty=qty):
                order = self._offer(99)
                order.order_line[0].product_uom_qty = qty
                self._assert_refused(order.action_confirm, SOLD % name)
        # السكر في الكومبو راجع: أخذه المحل بأقل من سعره بـ 16.67، وهذا لا يغطي خسارة الزيت (66.67).
        order = self._offer(100)
        order.order_line[2].product_uom_qty = -1
        self._assert_refused(order.action_confirm, SOLD % 'عرض رمضان')
