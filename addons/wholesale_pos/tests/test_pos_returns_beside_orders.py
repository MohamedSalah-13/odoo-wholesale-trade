from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon

RETURNED = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'
DISCOUNT = 'خصم يحتاج موافقة المدير: %s'


@tagged('post_install', '-at_install')
class TestPosReturnsBesideOrders(WholesalePosCommon):
    """حصّل الكاشير أمر بيع، وأضاف بجانبه بضاعة راجعة بيده. لو على الأمر خصم، فالسعر الذي دفعه العميل هو ما بعد الخصم.
    هنا زيت (القطاعي 100) وسكر (القطاعي 50).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sugar = cls._product('سكر 1 كيلو', list_price=50, standard_price=30, available_in_pos=True)
        cls.delivery = cls.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})

    def _discounted_order(self, *extra_lines, qty=10, percent=0.2):
        """زيت بـ 100 وخصم 20% على الأمر. extra_lines: (الصنف، الكمية) في الأمر نفسه."""
        order = self._order(self.retail, qty=qty)
        order.order_line = [
            Command.create({'product_id': product.id, 'product_uom_qty': qty}) for product, qty in extra_lines]
        self._discount(order, percent)
        return order

    def _note(self, order, *added, **options):
        """نص الملاحظة على بيعة فيها الأمر كله وما أضافه الكاشير، أو False. added: (الصنف، الكمية، السعر)."""
        return self._notes(self._collect_order(order, *added, **options)).body or False

    def _cart_note(self, order, cart, *added):
        """مثل _note، لكن الكاشير غيّر سطور الأمر. cart: (الكمية، السعر) لكل سطر في الأمر بترتيبه."""
        order.action_confirm()
        return self._notes(self._sell_lines(order.partner_id, self.cash, [
            (line.product_id, *values, line) for line, values in zip(order.order_line, cart, strict=True)
        ] + [(*line, None) for line in added], order)).body or False

    def _assert_highest_price(self, price, get_note, name=None):
        """القطعة ترجع بهذا السعر بلا سؤال، وبجنيه زيادة تحتاج موافقة المدير. get_note(السعر): نص الملاحظة."""
        self.assertFalse(get_note(price))
        self.assertIn(RETURNED % (name or self.product.name), get_note(price + 1) or '')

    def test_customer_takes_more_than_was_paid(self):
        """10 زيت بـ 800، وأرجع 9 بـ 100 للقطعة: خرج العميل بقطعة ومعها 100 جنيه."""
        pos_order = self._collect_order(self._discounted_order(), (self.product, -9, 100))
        self.assertEqual(pos_order.amount_total, -100)
        self.assertIn(RETURNED % self.product.name, self._notes(pos_order).body or '')
        pos_order = self._collect_order(self._discounted_order(), (self.product, -9, 80))
        self.assertEqual(pos_order.amount_total, 80)
        self.assertFalse(self._notes(pos_order))
        self._assert_highest_price(80, lambda price: self._note(self._discounted_order(), (self.product, -1, price)))

    def test_order_without_a_discount(self):
        self._assert_highest_price(
            100, lambda price: self._note(self._order(self.retail, qty=10), (self.product, -9, price)))
        self._assert_highest_price(
            80, lambda price: self._note(self._order(self.wholesale, qty=10), (self.product, -9, price)))

    def test_goods_that_are_not_in_the_order(self):
        """الخصم على زيت الأمر، فلا ينقص ثمن السكر الراجع. ولا ثمن سكر باعه الكاشير بنفسه."""
        self._assert_highest_price(
            50, lambda price: self._note(self._discounted_order(), (self.sugar, -5, price)), self.sugar.name)
        self._assert_highest_price(
            50, lambda price: self._note(self._discounted_order(), (self.sugar, 10, 50), (self.sugar, -5, price)),
            self.sugar.name)

    def test_customer_price_is_below_the_discounted_price(self):
        """نزل سعر الصنف إلى 75 بعد الأمر: الراجع بسعر اليوم، لا بـ 80."""
        def get_note(price):
            self.product.list_price = 100
            order = self._discounted_order()
            self.product.list_price = 75
            return self._note(order, (self.product, -1, price))

        self._assert_highest_price(75, get_note)

    def test_order_with_new_and_returned_goods(self):
        """100 زيت جديدة و50 راجعة في الأمر، وخصم 20% على الفرق (1000): كل قطعة منها بـ 80."""
        def get_note(price):
            return self._note(self._discounted_order((self.product, -50), qty=100), (self.product, -40, price))

        self._assert_highest_price(80, get_note)

    def test_goods_of_the_order_turned_into_a_return(self):
        """زيت وسكر وخصم 20% على الأمر. حوّل الكاشير السكر إلى راجع بسعره بعد الخصم، وترك خصم الزيت: الزيت بـ 80."""
        self._assert_highest_price(80, lambda price: self._cart_note(
            self._discounted_order((self.sugar, 10)), [(10, 100), (-10, 40), (1, -200)], (self.product, -5, price)))

    def test_a_discount_line_for_every_tax(self):
        """زيت بضريبة وسكر بدونها: لكل منهما سطر خصم، والخصم 20% على الاثنين."""
        for name, included in (('السعر قبل الضريبة', False), ('السعر شامل الضريبة', True)):
            with self.subTest(name):
                self.product.taxes_id = self._tax(name, 14, included=included)
                self.assertEqual(len(self._discounted_order((self.sugar, 10))._get_order_discount_lines()), 2)
                for product, price in ((self.product, 80), (self.sugar, 40)):
                    self._assert_highest_price(price, lambda price, product=product: self._note(
                        self._discounted_order((self.sugar, 10)), (product, -5, price)), product.name)

    def test_order_in_dozens(self):
        """الأمر بالدستة (1200 وعليها خصم 20%)، والكاشير بالقطعة."""
        def get_note(price):
            order = self._order(self.retail, product_uom_id=self.dozen.id)
            self._discount(order, 0.2)
            return self._cart_note(order, [(12, 100), (1, -240)], (self.product, -6, price))

        self._assert_highest_price(80, get_note)

    def test_discount_raised_at_the_checkout(self):
        """خصم الأمر 100، وكتب الكاشير مكانه 300: الزيت بـ 70."""
        self._assert_highest_price(70, lambda price: self._cart_note(
            self._discounted_order(percent=0.1), [(10, 100), (1, -300)], (self.product, -5, price)))

    def test_discount_larger_than_the_goods(self):
        """أخذ العميل قطعة واحدة من 10 ومعها خصم الأمر كله (200): لم يدفع في الزيت شيئًا، فلا يأخذ فيه شيئًا."""
        self._assert_highest_price(0, lambda price: self._cart_note(
            self._discounted_order(), [(1, 100), (1, -200)], (self.product, -1, price)))

    def test_deposit_is_not_a_discount(self):
        """دفع العميل عربونًا 100 من قبل، فهو الآن سطر بالسالب."""
        def get_note(price):
            order = self._order(self.retail, qty=10)
            order.action_confirm()
            return self._notes(self._sell_lines(self.retail, self.cash, [
                (self.product, 10, 100, order.order_line), (self.config.down_payment_product_id, -1, 100, False),
                (self.product, -5, price, None)], order)).body or False

        self._assert_highest_price(100, get_note)

    def test_new_deposit_beside_a_discounted_order(self):
        """حصّل الأمر (1000 وخصم 200)، وأخذ معه عربونًا 500. الخصم على البضاعة وحدها، فالزيت بـ 80."""
        def get_note(price):
            order = self._discounted_order()
            order.action_confirm()
            goods, discount = order.order_line
            return self._notes(self._sell_lines(self.retail, self.cash, [
                (self.product, 10, 100, goods), (discount.product_id, 1, -200, discount),
                (self.config.down_payment_product_id, 1, 500, False), (self.product, -5, price, None)],
                order)).body or False

        self._assert_highest_price(80, get_note)

    def test_order_of_another_salesman(self):
        """كاشير له في المبيعات "مستنداته فقط"، والأمر لزميله وفيه جديد وراجع: البيع يُحفظ ومعه الملاحظة."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman')
        order = self._discounted_order((self.product, -50), qty=100)
        order.action_confirm()
        cart = [(line.product_id, line.product_uom_qty, line.price_unit, line) for line in order.order_line]
        self.env.invalidate_all()
        pos_order = self._sell_lines(self.retail, self.cash, [*cart, (self.product, -5, 100, None)], order)
        self.assertIn(RETURNED % self.product.name, self._notes(pos_order).body or '')

    def test_compensation_in_a_return_order(self):
        """أمر كله سكر راجع ومعه 50 تعويضًا وافق عليها مدير المبيعات. واشترى العميل زيتًا وأرجع منه: لا خصم على الزيت."""
        def get_note(price, oil_in_order=0):
            order = self._order(self.retail, qty=-10, product_id=self.sugar.id)
            order.order_line = [Command.create({'name': 'تعويض', 'price_unit': -50})] + [Command.create({
                'product_id': self.product.id, 'product_uom_qty': oil_in_order})] * bool(oil_in_order)
            order.with_user(self.manager).action_confirm()
            goods, compensation, *oil = order.order_line
            self.assertFalse(compensation.product_id)
            return self._notes(self._sell_lines(self.retail, self.cash, [
                (self.sugar, -10, 50, goods), (self.delivery, 1, -50, compensation),
                *[(self.product, line.product_uom_qty, 100, line) for line in oil],
                (self.product, 5, 100, None), (self.product, -5, price, None)], order)).body or False

        self._assert_highest_price(100, get_note)
        # في الأمر 5 زيت بـ 500 أيضًا، والسكر الراجع بـ 500: لا فرق يُحسب عليه الخصم، فالمدير يُسأل عنه وحده.
        note = get_note(100, 5)
        self.assertIn(DISCOUNT % 'تعويض', note)
        self.assertNotIn('أصناف راجعة', note)

    def test_discount_the_cashier_made_with_a_service(self):
        """باع الكاشير 10 زيت بـ 100 وخصم 200 بسطر توصيل، وأخذ 9 راجعة: يرى المدير الاثنين."""
        for price, is_refused in ((100, True), (80, False)):
            with self.subTest(price=price):
                note = self._notes(self._sell_lines(self.retail, self.cash, [
                    (self.product, 10, 100, False), (self.delivery, -1, 200, False),
                    (self.product, -9, price, False)])).body
                self.assertIn(DISCOUNT % 'توصيل', note)
                self.assertEqual(RETURNED % self.product.name in note, is_refused)

    def test_combo(self):
        """كومبو في الأمر بـ 120 (زيت 80 وسكر 40) وخصم 10%: 108. وترك الكاشير بجانبه كومبو راجعًا، أو صنفًا منه."""
        combo = self._combo('عرض رمضان', 120, self.product, self.sugar)

        def get_order(percent):
            order = self._combo_order(combo, 10)
            if percent:
                self._discount(order, percent)
            return order

        for percent, combo_price, oil_price in ((0.1, 108, 72), (0, 120, 80)):
            with self.subTest(percent=percent):
                self._assert_highest_price(combo_price, lambda price, percent=percent: self._note(
                    get_order(percent), (combo, -9, 0), (self.product, -9, price - 40), (self.sugar, -9, 40),
                    combos={1: 0, 2: 0}), combo.name)
                self._assert_highest_price(oil_price, lambda price, percent=percent: self._note(
                    get_order(percent), (self.product, -9, price)))

    def test_combo_beside_a_discounted_order_of_its_pieces(self):
        """زيت الأمر بعد خصمه بـ 80. وكومبو راجع: زيته بـ 80 وسكره بـ 50 على الأكثر، أي 130."""
        combo = self._combo('عرض رمضان', 150, self.product, self.sugar)
        self._assert_highest_price(130, lambda price: self._note(
            self._discounted_order(), (combo, -1, 0), (self.product, -1, price - 50), (self.sugar, -1, 50),
            combos={1: 0, 2: 0}), combo.name)
