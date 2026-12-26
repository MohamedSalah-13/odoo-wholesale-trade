from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon

RETURNED = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'
DISCOUNT = 'خصم يحتاج موافقة المدير: %s'


@tagged('post_install', '-at_install')
class TestPosSalesBesideOrders(WholesalePosCommon):
    """حصّل الكاشير أمر بيع فيه بضاعة راجعة، وباع بجانبه الصنف نفسه بيده. لو باعه بأقل من سعره، فالراجع بالسعر الأقل.
    الحالة العكسية في test_pos_returns_beside_orders. هنا زيت (التكلفة 70، القطاعي 100، الجملة 80) وسكر (30، 50، 40).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sugar = cls._product(
            'سكر 1 كيلو', list_price=50, wholesale_price=40, standard_price=30, available_in_pos=True)
        cls.returned = RETURNED % cls.product.name
        # أودو نفسه يشترط صلاحية المبيعات على الكاشير الذي يحصّل عرض سعر.
        cls.cashier.group_ids += cls.env.ref('sales_team.group_sale_salesman_all_leads')

    def _return_order(self, qty=-90, partner=None, confirm_as=None, lines=(), **line_vals):
        """أمر بيع فيه زيت راجع. lines: سطور أخرى في الأمر. confirm_as=False: عرض سعر لم يتأكد."""
        order = self._order(partner or self.wholesale, qty=qty, **line_vals)
        order.order_line = [Command.create(line) for line in lines]
        if confirm_as is not False:
            order.with_user(confirm_as or self.salesman).action_confirm()
        return order

    def _sell_beside(self, order, *added, cart=None, combos=None):
        """يحصّل الأمر ومعه ما باعه الكاشير بيده، ويعيد (طلب الكاشير، المشكلة أو False).
        ويتأكد أن ما تسأله الشاشة قبل الدفع هو ما يسجّله السيرفر بعده.
        added: (الصنف، الكمية، السعر). cart: (الكمية، السعر) لكل سطر في الأمر، لو غيّرها الكاشير.
        combos: مثل _sell_lines، والترتيب داخل added.
        """
        lines = order.order_line
        cart = cart or [(line.product_uom_qty, line.price_unit) for line in lines]
        pos_order = self._sell_lines(
            order.partner_id, self.cash,
            [(line.product_id or self.config.default_product_id, *values, line)
             for line, values in zip(lines, cart, strict=True)]
            + [(*line, None) for line in added], order,
            combos={len(lines) + piece: len(lines) + combo for piece, combo in (combos or {}).items()})
        note = self._notes(pos_order).body or ''
        in_order = pos_order.lines.filtered('sale_order_line_id')
        problem = self._below_cost(
            order, *[(line.sale_order_line_id.id, line.qty, line._get_signed_amount('price_subtotal'))
                     for line in in_order],
            by_hand=[(line.product_id, line.qty, line._get_signed_amount('price_subtotal'))
                     for line in pos_order.lines - in_order], pos_order=pos_order)
        self.assertIn(problem or '', note)
        self.assertEqual(bool(problem), 'أصناف راجعة' in note)
        return pos_order, problem

    def _assert_lowest_price(self, price, sell, problem=None):
        """البيع بهذا السعر بلا سؤال، وبأقل منه بجنيه يحتاج موافقة المدير. sell(السعر): انظر _sell_beside."""
        self.assertFalse(sell(price)[1])
        self.assertEqual(sell(price - 1)[1], problem or self.returned)

    def test_customer_takes_more_than_was_paid(self):
        """90 زيت راجعة بـ 80، وباع الكاشير 100 بـ 70: خرج العميل بـ 10 قطع ومعها 200 جنيه."""
        for confirm_as in (None, False):
            with self.subTest(confirm_as=confirm_as):
                for price, total, problem in (
                        (70, -200, self.returned), (75, 300, self.returned), (80, 800, False), (90, 1800, False)):
                    pos_order, found = self._sell_beside(
                        self._return_order(confirm_as=confirm_as), (self.product, 100, price))
                    self.assertEqual((pos_order.amount_total, found), (total, problem))

    def test_returned_at_the_lowered_price(self):
        """باع 100 بـ 70، وأخذ الراجع بـ 70 أيضًا."""
        for price, problem in ((70, False), (71, self.returned)):
            with self.subTest(price=price):
                self.assertEqual(self._sell_beside(
                    self._return_order(), (self.product, 100, 70), cart=[(-90, price)])[1], problem)

    def test_other_goods_sold_cheaper(self):
        """سكر بـ 30 لا يغيّر سعر الزيت الراجع."""
        self.assertFalse(self._sell_beside(
            self._return_order(), (self.sugar, 100, 30), (self.product, 100, 80))[1])

    def test_one_piece_sold_cheaper(self):
        """قطعة واحدة بسعر أقل تكفي، ولو في سطر وحدها."""
        self._assert_lowest_price(80, lambda price: self._sell_beside(
            self._return_order(), (self.product, 99, 80), (self.product, 1, price)))

    def test_approved_return_price(self):
        """وافق مدير المبيعات على راجع بـ 85. البيع بالسعر العادي (80) لا يلغي موافقته، وبأقل منه يلغيها."""
        def get_order():
            return self._return_order(-2, confirm_as=self.manager, price_unit=85)

        self._assert_lowest_price(80, lambda price: self._sell_beside(get_order(), (self.product, 10, price)))
        self.assertFalse(self._sell_beside(get_order(), (self.product, 10, 75), cart=[(-2, 75)])[1])

    def test_return_agreed_at_a_low_price(self):
        """راجع بـ 72 في الأمر: البيع بـ 75 أعلى منه، فلا خسارة."""
        self._assert_lowest_price(72, lambda price: self._sell_beside(
            self._return_order(price_unit=72), (self.product, 100, price)))

    def test_order_with_new_goods(self):
        """في الأمر 10 جديدة بـ 75 وراجعة بـ 75. الكاشير يبيع بيده بـ 75 أيضًا، لا بأقل."""
        self._assert_lowest_price(75, lambda price: self._sell_beside(self._return_order(
            -2, price_unit=75, lines=[{
                'product_id': self.product.id, 'product_uom_qty': 10, 'price_unit': 75}]), (self.product, 5, price)))

    def test_goods_of_the_order_turned_into_a_return(self):
        """الأمر كله بيع بـ 80، وحوّله الكاشير إلى راجع، وباع الصنف نفسه بيده."""
        self._assert_lowest_price(80, lambda price: self._sell_beside(
            self._return_order(10), (self.product, 20, price), cart=[(-10, 80)]))

    def test_order_discount(self):
        """100 جديدة بـ 100 و50 راجعة، وخصم 20% على الأمر: الراجعة بـ 80. وما باعه بيده لا خصم عليه."""
        def sell(price):
            order = self._return_order(-50, partner=self.retail, confirm_as=False, lines=[{
                'product_id': self.product.id, 'product_uom_qty': 100}])
            self._discount(order, 0.2)
            return self._sell_beside(order, (self.product, 60, price))

        self._assert_lowest_price(80, sell)
        self.assertFalse(sell(100)[1])

    def test_compensation_in_a_return_order(self):
        """زيت راجع بـ 80 ومعه 50 تعويضًا وافق عليها مدير المبيعات: يبقى مقبولًا مع البيع بالسعر العادي."""
        self._assert_lowest_price(80, lambda price: self._sell_beside(
            self._return_order(-10, confirm_as=self.manager, lines=[{'name': 'تعويض', 'price_unit': -50}]),
            (self.product, 20, price)))

    def test_order_in_dozens(self):
        """الأمر بالدستة (1200)، والكاشير بالقطعة."""
        self._assert_lowest_price(100, lambda price: self._sell_beside(
            self._return_order(-1, partner=self.retail, product_uom_id=self.dozen.id),
            (self.product, 24, price), cart=[(-12, 100)]))

    def test_vat(self):
        """السعر قبل الضريبة يُقرَّب في كل سطر وحده (70.18 للقطعة، و7017.54 للمئة): هذا القرش ليس تخفيضًا."""
        for name, included in (('السعر قبل الضريبة', False), ('السعر شامل الضريبة', True)):
            self.product.taxes_id = self._tax(name, 14, included=included)
            for price, qty in ((80, 1), (80, 3), (80, 100), (81.37, 7)):
                with self.subTest(name, price=price, qty=qty):
                    self.product.wholesale_price = price
                    self._assert_lowest_price(price, lambda price, qty=qty: self._sell_beside(
                        self._return_order(), (self.product, qty, price)))
                    # وراجع وافق مدير المبيعات على سعره.
                    self._assert_lowest_price(price, lambda price, qty=qty: self._sell_beside(
                        self._return_order(-2, confirm_as=self.manager, price_unit=90), (self.product, qty, price)))

    def test_light_goods(self):
        """جبنة بـ 33.33 للكيلو، وباع 0.07 كيلو بـ 2.33: أي 33.29 للكيلو بسبب التقريب وحده."""
        cheese = self._product(
            'جبنة', wholesale_price=33.33, standard_price=20, available_in_pos=True,
            uom_id=self.env.ref('uom.product_uom_kgm').id)
        self._assert_lowest_price(33.33, lambda price: self._sell_beside(
            self._return_order(-10, product_id=cheese.id, product_uom_id=cheese.uom_id.id), (cheese, 0.07, price)),
            RETURNED % cheese.name)

    def test_combo(self):
        """كومبو بـ 120: زيت 80 وسكر 40. وثمن صنفيه وحدهما للقطاعي 150: زيت 100 وسكر 50."""
        combo = self._combo('عرض رمضان', 120, self.product, self.sugar)

        def sell_combo(order, price, **options):
            oil = round(price * 2 / 3, 2)
            return self._sell_beside(
                order, (combo, 10, 0), (self.product, 10, oil), (self.sugar, 10, round(price - oil, 2)),
                combos={1: 0, 2: 0}, **options)

        def returned_combo(price):
            combo.list_price = price
            order = self._combo_order(combo, -9)
            order.action_confirm()
            return order

        # كومبو راجع في الأمر، وباع بيده الكومبو نفسه.
        self._assert_lowest_price(120, lambda price: sell_combo(returned_combo(120), price), RETURNED % combo.name)
        self.assertFalse(sell_combo(returned_combo(120), 105, cart=[(-9, 0), (-9, 70), (-9, 35)])[1])
        # كومبو راجع بـ 140، وباع بيده الزيت وحده: بـ 90 ومعه السكر الراجع بـ 50 على الأكثر.
        self._assert_lowest_price(90, lambda price: self._sell_beside(
            returned_combo(140), (self.product, 10, price)), RETURNED % combo.name)
        # زيت وحده راجع في الأمر، وباع بيده كومبو فيه زيت بـ 80.
        for price, problem in ((80, False), (100, self.returned)):
            self.assertEqual(sell_combo(
                self._return_order(-9, partner=self.retail), 120, cart=[(-9, price)])[1], problem)

    def test_discount_the_cashier_made_with_a_service(self):
        """باع الزيت بـ 80 وخصم 1000 بسطر توصيل. الخصم نفسه يحتاج موافقة المدير."""
        delivery = self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})
        pos_order, problem = self._sell_beside(
            self._return_order(), (self.product, 100, 80), (delivery, -1, 1000))
        self.assertFalse(problem)
        self.assertIn(DISCOUNT % 'توصيل', self._notes(pos_order).body)

    def test_screen_opened_before_the_update(self):
        """شاشة مفتوحة من قبل التحديث لا ترسل ما باعه الكاشير بيده: تُفحص سطور الأمر كما كانت."""
        order = self._return_order()
        self.assertFalse(self._below_cost(order, (order.order_line.id, -90, -7200)))
        self.assertEqual(self._below_cost(order, (order.order_line.id, -90, -7290)), self.returned)
