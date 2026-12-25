from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon

SOLD = 'أصناف سعرها أقل من التكلفة: %s'
RETURNED = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'
DISCOUNT = 'خصم يحتاج موافقة المدير: %s'


@tagged('post_install', '-at_install')
class TestPosComboOrders(WholesalePosCommon):
    """الكاشير يحصّل عرض سعر أو أمر بيع فيه كومبو. الشاشة تحمّل سطوره منفصلة: الكومبو نفسه بصفر، ثم كل صنف بنصيبه.
    هنا زيت (التكلفة 70، القطاعي 100) وسكر (التكلفة 30، القطاعي 50)، فنصيب الزيت ثلثا سعر الكومبو.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sugar = cls._product(
            'سكر 1 كيلو', list_price=50, half_wholesale_price=45, wholesale_price=40, standard_price=30,
            available_in_pos=True)
        cls.combo = cls._combo('عرض رمضان', 120, cls.product, cls.sugar)

    def _offer(self, price, qty=1, confirm_as=None, **options):
        """عرض سعر لكومبو سعره price، ويصبح أمر بيع لو أكده confirm_as."""
        self.combo.list_price = price
        order = self._combo_order(self.combo, qty, **options)
        if confirm_as:
            order.with_user(confirm_as).action_confirm()
        return order

    def _collect(self, order, *cart):
        """ما تقوله الشاشة عند الضغط على "تصديق". cart: (الكمية، القيمة) لكل سطر في الأمر بترتيبه، أو None لو حذفه."""
        return self._below_cost(order, *[(line.id, *values) for line, values in zip(order.order_line, cart) if values])

    def _sell_offer(self, order, *cart):
        """يدفع العميل. cart: (الكمية، السعر) لكل سطر. ويعيد الملاحظة على البيعة، أو False."""
        pos_order = self._sell_lines(order.partner_id, self.cash, [
            (line.product_id, *values, line) for line, values in zip(order.order_line, cart) if values], order)
        return self._notes(pos_order).body or False

    def test_the_whole_combo_is_compared_with_its_cost(self):
        """تكلفته 100. بـ 104 ربح، مع أن نصيب الزيت 69.33 أقل من تكلفته. وبـ 99 خسارة."""
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(104, confirm_as=confirm_as)
                self.assertFalse(self._collect(order, (1, 0), (1, 69.33), (1, 34.67)))
                self.assertFalse(self._sell_offer(order, (1, 0), (1, 69.33), (1, 34.67)))
                self.assertEqual(order.state, 'sale')
        order = self._offer(99)
        self.assertEqual(self._collect(order, (1, 0), (1, 66), (1, 33)), SOLD % 'عرض رمضان')
        # العرض كله يتأكد بعد الدفع، ولو دُفع منه عربون فقط.
        self.assertEqual(self._collect(order), SOLD % 'عرض رمضان')
        self.assertIn(SOLD % 'عرض رمضان', self._sell_offer(order, (1, 0), (1, 66), (1, 33)))

    def test_lower_price_at_the_checkout(self):
        """كومبو بـ 120: ينزل الكاشير حتى 100، من أي صنف. والسطر الرئيسي قد يحذفه."""
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(120, confirm_as=confirm_as)
                self.assertFalse(self._collect(order, (1, 0), (1, 60), (1, 40)))
                self.assertFalse(self._collect(order, (1, 0), (1, 80), (1, 20)))
                self.assertFalse(self._collect(order, None, (1, 60), (1, 40)))
                self.assertEqual(self._collect(order, (1, 0), (1, 59), (1, 40)), SOLD % 'عرض رمضان')
                self.assertEqual(self._collect(order, (1, -21), (1, 80), (1, 40)), SOLD % 'عرض رمضان')
        self.assertIn(SOLD % 'عرض رمضان', self._sell_offer(order, (1, 0), (1, 59), (1, 40)))

    def test_every_combo_is_compared_alone(self):
        """ربح كومبو لا يخفي خسارة كومبو آخر، ولا خسارة صنف وحده."""
        order = self._offer(120, lines=[{'product_id': self.product.id}])
        self._add_combo(order, self.combo)
        fine = (1, 0), (1, 80), (1, 40)
        self.assertFalse(self._collect(order, *fine, (1, 100), *fine))
        self.assertEqual(self._collect(order, *fine, (1, 100), (1, 0), (1, 59), (1, 40)), SOLD % 'عرض رمضان')
        self.assertEqual(self._collect(order, *fine, (1, 69), *fine), SOLD % 'زيت 1 لتر')

    def test_approved_loss_is_for_the_approved_price_and_quantity(self):
        """مدير المبيعات وافق على 5 كومبو، كل واحد بـ 96."""
        order = self._offer(96, 5, confirm_as=self.manager)
        self.assertFalse(self._collect(order, (5, 0), (5, 320), (5, 160)))
        self.assertFalse(self._collect(order, (5, 0), (5, 300), (5, 180)))                    # المجموع نفسه
        self.assertFalse(self._collect(order, None, (5, 320), None))
        self.assertEqual(self._collect(order, None, (5, 315), None), SOLD % 'عرض رمضان')
        self.assertEqual(self._collect(order, (5, 0), (5, 315), (5, 160)), SOLD % 'عرض رمضان')
        self.assertEqual(self._collect(order, (6, 0), (6, 384), (6, 192)), SOLD % 'عرض رمضان')
        self.assertFalse(self._sell_offer(order, (2, 0), (2, 64), (2, 32)))
        self.assertFalse(self._collect(order, (3, 0), (3, 192), (3, 96)))
        self.assertEqual(self._collect(order, (4, 0), (4, 256), (4, 128)), SOLD % 'عرض رمضان')
        self.assertFalse(self._collect(order, (4, 0), (4, 260), (4, 128)))                    # الرابع بـ 100

    def test_order_cancelled_while_open_in_the_checkout(self):
        """المدير وافق على 96، ثم أُلغي الأمر: لم تعد عليه موافقة."""
        order = self._offer(96, confirm_as=self.manager).with_user(self.manager)
        order.action_unlock()
        order.action_cancel()
        self.assertEqual(order.state, 'cancel')
        self.assertEqual(self._collect(order, (1, 0), (1, 64), (1, 32)), SOLD % 'عرض رمضان')
        self.assertFalse(self._collect(order, (1, 0), (1, 68), (1, 32)))

    def test_some_of_the_pieces(self):
        """أخذ الزيت اليوم والسكر غدًا. من تكلفة الكومبو (100) يحمل الزيت 66.67 والسكر 33.33، بنسبة سعرهما.
        لولا ذلك لباع الكاشير الزيت بـ 69.33 (أقل من تكلفته)، ثم السكر بتكلفته 30، فتكون البيعتان بـ 99.33.
        """
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(104, confirm_as=confirm_as)
                self.assertFalse(self._collect(order, None, (1, 69.33), None))
                self.assertFalse(self._collect(order, None, (1, 66.67), None))
                self.assertEqual(self._collect(order, None, (1, 66), None), SOLD % 'عرض رمضان')
                self.assertEqual(self._collect(order, None, None, (1, 33)), SOLD % 'عرض رمضان')
                self.assertFalse(self._sell_offer(order, (1, 0), (1, 69.33), None))
                self.assertFalse(self._collect(order, None, None, (1, 34.67)))
                self.assertFalse(self._collect(order, None, None, (1, 33.33)))
                self.assertEqual(self._collect(order, None, None, (1, 33)), SOLD % 'عرض رمضان')

    def test_extra_pieces(self):
        """كومبو بـ 100 ومعه سكر زيادة: لم يتفق أحد على سعره، فتكلفته 30 كأي سكر."""
        order = self._offer(100, confirm_as=self.salesman)
        self.assertFalse(self._collect(order, (1, 0), (1, 66.67), (2, 63.33)))
        self.assertEqual(self._collect(order, (1, 0), (1, 66.67), (2, 62.33)), SOLD % 'عرض رمضان')
        # الشاشة تفصل بعض الأصناف قطعة قطعة، فيصبح للسطر الواحد في الأمر سطران في الكاشير.
        combo_line, oil, sugar = order.order_line.ids
        cart = (combo_line, 1, 0), (oil, 1, 66.67), (sugar, 1, 33.33)
        self.assertFalse(self._below_cost(order, *cart, (sugar, 1, 30)))
        self.assertEqual(self._below_cost(order, *cart, (sugar, 1, 29)), SOLD % 'عرض رمضان')

    def test_order_in_dozens(self):
        """الزيت في الأمر بالدستة (850 وتكلفتها 840)، وفي الكاشير بالقطعة. ومعه سكر بـ 50: التكلفة 870."""
        order = self._offer(150)
        order.order_line[1].write({'product_uom_id': self.dozen.id, 'price_unit': 850})
        self.assertEqual(order.amount_untaxed, 900)
        self.assertFalse(self._collect(order, (1, 0), (12, 850), (1, 50)))
        self.assertFalse(self._collect(order, (1, 0), (12, 820), (1, 50)))
        self.assertEqual(self._collect(order, (1, 0), (12, 819), (1, 50)), SOLD % 'عرض رمضان')

    def test_discount_on_the_whole_order(self):
        """104 بعد خصم 3% = 100.88. والكاشير قد يغيّر سطر الخصم أو يحذفه."""
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(104)
                self._discount(order, 0.03)
                if confirm_as:
                    order.with_user(confirm_as).action_confirm()
                pieces = (1, 0), (1, 69.33), (1, 34.67)
                self.assertFalse(self._collect(order, *pieces, (1, -3.12)))
                self.assertEqual(self._collect(order, *pieces, (1, -5)), SOLD % 'عرض رمضان')
                self.assertFalse(self._collect(order, (1, 0), (1, 66), (1, 34)))
                self.assertEqual(self._collect(order, (1, 0), (1, 65), (1, 34)), SOLD % 'عرض رمضان')
                # حذف الكاشير الصنفين، وبقي السطر الرئيسي ومعه الخصم: المحل يدفع للعميل.
                name = order.order_line[-1].product_id.display_name
                self.assertEqual(self._collect(order, (1, 0), None, None, (1, -3.12)), DISCOUNT % name)

    def test_combo_taken_back(self):
        """كومبو راجع من العميل: أقصى سعر 150 (أسعار صنفيه)، أو ما وافق عليه مدير المبيعات."""
        for price, limit, confirm_as in ((120, 150, None), (120, 150, self.salesman), (160, 160, self.manager)):
            with self.subTest(price=price, confirm_as=confirm_as and confirm_as.login):
                order = self._offer(price, -1, confirm_as=confirm_as)
                oil, sugar = order.order_line[1:].mapped('price_unit')
                self.assertFalse(self._collect(order, (-1, 0), (-1, -oil), (-1, -sugar)))
                self.assertFalse(self._collect(order, (-1, 0), (-1, -limit + 20), (-1, -20)))
                self.assertEqual(
                    self._collect(order, (-1, 0), (-1, -limit + 20), (-1, -21)), RETURNED % 'عرض رمضان')
        # كومبو يُباع، وحوّله الكاشير إلى راجع: بسعر بيعه على الأكثر.
        order = self._offer(120, confirm_as=self.salesman)
        self.assertFalse(self._collect(order, (-1, 0), (-1, -80), (-1, -40)))
        self.assertEqual(self._collect(order, (-1, 0), (-1, -80), (-1, -41)), RETURNED % 'عرض رمضان')
        # وكومبو راجع حوّله إلى بيع: بتكلفته على الأقل.
        order = self._offer(120, -1, confirm_as=self.salesman)
        self.assertFalse(self._collect(order, (1, 0), (1, 60), (1, 40)))
        self.assertEqual(self._collect(order, (1, 0), (1, 59), (1, 40)), SOLD % 'عرض رمضان')

    def test_discounted_combo_turned_into_a_return(self):
        """كومبو بـ 120 وخصم 10% على الأمر. حوّله الكاشير إلى راجع بزر +/-: يأخذ العميل 108 على الأكثر."""
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(120)
                self._discount(order, 0.1)
                if confirm_as:
                    order.with_user(confirm_as).action_confirm()
                returned = RETURNED % 'عرض رمضان'
                refused = DISCOUNT % order.order_line[-1].product_id.display_name
                full_price, net_price = ((-1, 0), (-1, -80), (-1, -40)), ((-1, 0), (-1, -72), (-1, -36))
                # ترك سطر الخصم كما هو، ثم حذفه، ثم حوّله أيضًا.
                self.assertEqual(self._collect(order, *full_price, (1, -12)), '%s\n%s' % (returned, refused))
                self.assertEqual(self._collect(order, *net_price, (1, -12)), refused)
                self.assertEqual(self._collect(order, *full_price), returned)
                self.assertFalse(self._collect(order, *net_price))
                self.assertEqual(self._collect(order, (-1, 0), (-1, -72), (-1, -37)), returned)
                self.assertFalse(self._collect(order, *full_price, (-1, 12)))
                # رجع الزيت وحده.
                self.assertEqual(self._collect(order, None, (-1, -80), None), returned)
                self.assertFalse(self._collect(order, None, (-1, -72), None))

    def test_more_taken_back_than_the_order_says(self):
        """3 كومبو جديدة وواحد راجع، بـ 120 وعليها خصم 10%. رجع 2: للثاني أيضًا 108 على الأكثر."""
        order = self._offer(120, 3)
        self._add_combo(order, self.combo, -1)
        self._discount(order, 0.1)
        order.action_confirm()
        sold = (3, 0), (3, 240), (3, 120)
        self.assertFalse(self._collect(order, *sold, (-2, 0), (-2, -160), (-2, -80), (1, -24)))
        self.assertEqual(
            self._collect(order, *sold, (-2, 0), (-2, -160), (-2, -81), (1, -24)), RETURNED % 'عرض رمضان')

    def test_combo_sold_cheaper_at_the_checkout_than_in_the_order(self):
        """10 كومبو جديدة و9 راجعة، كلها بـ 120. نزّل الكاشير الجديدة إلى 100: يأخذ العميل واحدًا ومعه 80 جنيهًا."""
        returned = RETURNED % 'عرض رمضان'
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(120, 10)
                self._add_combo(order, self.combo, -9)
                if confirm_as:
                    order.with_user(confirm_as).action_confirm()
                full_price, cheaper = ((-9, 0), (-9, -720), (-9, -360)), ((-9, 0), (-9, -600), (-9, -300))
                self.assertFalse(self._collect(order, (10, 0), (10, 800), (10, 400), *full_price))
                sold = (10, 0), (10, 666.7), (10, 333.3)
                self.assertEqual(self._collect(order, *sold, *full_price), returned)
                self.assertFalse(self._collect(order, *sold, *cheaper))
        self.assertIn(returned, self._sell_offer(
            order, (10, 0), (10, 66.67), (10, 33.33), (-9, 0), (-9, 80), (-9, 40)))

    def test_piece_sold_cheaper_and_taken_back_in_a_combo(self):
        """زيت وحده بـ 100، وكومبو راجع بـ 140 (صنفاه وحدهما بـ 150). نزّل الكاشير الزيت إلى 90 ثم إلى 80."""
        order = self._offer(140, -1, lines=[{'product_id': self.product.id, 'product_uom_qty': 5}])
        order.action_confirm()
        combo = (-1, 0), (-1, -93.33), (-1, -46.67)
        self.assertFalse(self._collect(order, *combo, (5, 500)))
        self.assertFalse(self._collect(order, *combo, (5, 450)))
        self.assertEqual(self._collect(order, *combo, (5, 400)), RETURNED % 'عرض رمضان')
        self.assertFalse(self._collect(order, (-1, 0), (-1, -85), (-1, -45), (5, 400)))

    def test_combo_of_services_taken_back(self):
        """التوصيل لا يرجع للمحل، فردّ ثمنه خصم يحتاج موافقة المدير."""
        delivery = self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})
        order = self._combo_order(self._combo('توصيل فقط', 50, delivery), -1)
        self.assertEqual(self._collect(order, (-1, 0), (-1, -50)), DISCOUNT % 'توصيل فقط')

    def test_old_cost_of_the_combo_itself(self):
        """صنف عادي له تكلفة، ثم حوّله صاحبه إلى كومبو: تكلفته الآن تكلفة أصنافه فقط."""
        self.combo.standard_price = 500
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._offer(150, confirm_as=confirm_as)
                self.assertFalse(self._collect(order, (1, 0), (1, 100), (1, 50)))
                self.assertFalse(self._sell_offer(order, (1, 0), (1, 100), (1, 50)))

    def test_vat_included(self):
        """السعر 114 شامل 14% ضريبة = 100 قبلها. لكن كل صنف وحده 33.33، والمجموع 99.99."""
        self.product.taxes_id = self.sugar.taxes_id = self._tax('ق.م 14% شاملة', 14, included=True)
        rice = self._product('أرز 1 كيلو', list_price=50, standard_price=30, available_in_pos=True,
                             taxes_id=[Command.set(self.product.taxes_id.ids)])
        self.product.write({'list_price': 50, 'standard_price': 40})
        offer = self._combo('عرض شامل', 114, self.product, self.sugar, rice)
        for confirm_as in (None, self.salesman):
            with self.subTest(confirm_as=confirm_as and confirm_as.login):
                order = self._combo_order(offer)
                if confirm_as:
                    order.with_user(confirm_as).action_confirm()
                self.assertFalse(self._collect(order, (1, 0), *[(1, 33.33)] * 3))
                self.assertFalse(self._sell_offer(order, (1, 0), *[(1, 38)] * 3))
        # 37.90 للصنف = 33.25 قبل الضريبة: المجموع 99.75.
        order = self._combo_order(offer, 1)
        self.assertEqual(self._collect(order, (1, 0), *[(1, 33.25)] * 3), SOLD % 'عرض شامل')
        self.assertIn(SOLD % 'عرض شامل', self._sell_offer(order, (1, 0), *[(1, 37.9)] * 3))
