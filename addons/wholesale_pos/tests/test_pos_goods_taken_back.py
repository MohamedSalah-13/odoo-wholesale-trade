from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon

RETURNED = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'
DISCOUNT = 'خصم يحتاج موافقة المدير: %s'


@tagged('post_install', '-at_install')
class TestPosGoodsTakenBack(WholesalePosCommon):
    """سطر سالب في الكاشير: زر +/- يحوّل الكمية إلى راجع، بلا إيصال قديم. الأسعار: انظر test_goods_taken_back."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.delivery = cls.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})

    def _note(self, *lines, partner=None):
        """نص الملاحظة على بيعة نقدية، أو False. lines: (الصنف، الكمية، السعر)."""
        order = self._sell_lines(
            self.wholesale if partner is None else partner, self.cash, [(*line, False) for line in lines])
        return self._notes(order).body or False

    def _with_discount(self, qty=10):
        """عرض سعر بخصم 2% على الطلب كله، ويعيد (الطلب، سطر الزيت، سطر الخصم)."""
        order = self._order(self.wholesale, qty=qty)
        self.env['sale.order.discount'].create({
            'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': 0.02,
        }).action_apply_discount()
        return order, *order.order_line.sorted('price_unit', reverse=True)

    def _with_old_goods(self):
        """أمر مؤكد: 10 جديدة، و4 يأخذها المحل من العميل. يعيد (الطلب، سطر الجديدة، سطر القديمة)."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -4})]
        order.action_confirm()
        return order, *order.order_line

    def test_inflated_return_does_not_hide_a_loss(self):
        """10 قطع بـ 80 وقطعة راجعة بـ 200: الصافي 60 للقطعة، والتكلفة 70."""
        note = self._note((self.product, 10, 80), (self.product, -1, 200))
        self.assertIn(RETURNED % self.product.name, note)
        self.assertNotIn('أقل من التكلفة', note)
        self.assertFalse(self._note((self.product, 10, 80), (self.product, -1, 80)))

    def test_return_without_a_receipt(self):
        nobody = self.env['res.partner']
        for partner, price in ((self.retail, 100), (self.half, 90), (self.wholesale, 80), (nobody, 100)):
            with self.subTest(partner=partner.name):
                self.assertFalse(self._note((self.product, -2, price), partner=partner))
                self.assertIn('أصناف راجعة', self._note((self.product, -2, price + 1), partner=partner))

    def test_return_with_vat_included(self):
        self.product.taxes_id = self._tax('ق.م 14% شاملة', 14, included=True)
        self.assertFalse(self._note((self.product, -3, 80)))
        self.assertIn('أصناف راجعة', self._note((self.product, -3, 81)))

    def test_return_at_the_pricelist_price(self):
        """قائمة أسعار: 10 قطع أو أكثر بـ 85. الراجع يُقارن بسعر كميته."""
        self.config.pricelist_id = self.config.available_pricelist_ids = self.env['product.pricelist'].create({
            'name': 'أسعار الكمية', 'item_ids': [Command.create({
                'applied_on': '3_global', 'compute_price': 'fixed', 'fixed_price': 85, 'min_quantity': 10})]})
        for qty, price in ((-1, 100), (-10, 85)):
            with self.subTest(qty=qty):
                orders = [self._sell(self.retail, qty, self.cash, price=paid) for paid in (price, price + 1)]
                self.assertEqual([bool(self._notes(order)) for order in orders], [False, True])

    def test_sold_cheap_and_taken_back_at_the_full_price(self):
        """باع 100 قطعة بـ 70 وأخذ 90 بـ 80: العميل أخذ 10 قطع ومعها 200 جنيه."""
        self.assertIn('أصناف راجعة', self._note((self.product, 100, 70), (self.product, -90, 80)))
        self.assertFalse(self._note((self.product, 100, 70), (self.product, -90, 70)))

    def test_service_cannot_hide_a_discount(self):
        """التوصيل بلا تكلفة. بالسالب، في الكمية أو في السعر، معناه خصم من سعر الزيت."""
        self.assertIn(DISCOUNT % 'توصيل', self._note((self.product, 10, 80), (self.delivery, -1, 200)))
        self.assertIn('أقل من التكلفة: توصيل', self._note((self.product, 10, 80), (self.delivery, 1, -200)))
        self.assertFalse(self._note((self.product, 10, 80), (self.delivery, 1, 50)))

    def test_refund_of_an_old_sale(self):
        """مرتجع من إيصال قديم: بسعره يوم البيع، ولو نزل السعر بعدها."""
        sale = self._sell(self.wholesale, 10, self.cash)
        self.product.wholesale_price = 75
        self.assertFalse(self._notes(self._sell(self.wholesale, -2, self.cash, refund_of=sale)))

    def test_goods_to_take_back_in_a_confirmed_order(self):
        """الأمر المؤكد: 10 جديدة، وقطعتان راجعتان بـ 85 وافق عليهما مدير المبيعات."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({
            'product_id': self.product.id, 'product_uom_qty': -2, 'price_unit': 85})]
        self.assertEqual(self._below_cost(order), RETURNED % self.product.name)
        order.with_user(self.manager).action_confirm()
        sold, returned = order.order_line.ids
        self.assertFalse(self._below_cost(order, (sold, 10, 800), (returned, -2, -170)))
        self.assertIn('أصناف راجعة', self._below_cost(order, (sold, 10, 800), (returned, -2, -172)))    # 86
        self.assertIn('أصناف راجعة', self._below_cost(order, (sold, 10, 800), (returned, -3, -255)))    # الثالثة
        # سطر البيع نفسه، حوّله الكاشير إلى راجع.
        self.assertFalse(self._below_cost(order, (sold, -1, -80)))
        self.assertIn('أصناف راجعة', self._below_cost(order, (sold, -1, -200)))
        # والسطر الراجع حوّله إلى بيع: موافقة المدير كانت على الرجوع.
        self.assertIn('أقل من التكلفة', self._below_cost(order, (returned, 1, 69)))
        self.assertIn('أصناف راجعة', self._notes(self._sell_lines(self.wholesale, self.cash, [
            (self.product, 10, 80, order.order_line[0]), (self.product, -2, 200, order.order_line[1])], order)).body)

    def test_sold_cheaper_at_the_checkout_than_in_the_order(self):
        """100 زيت جديدة و90 راجعة، كلها بـ 80. نزّل الكاشير الجديدة إلى 70: يأخذ العميل 10 قطع ومعها 200 جنيه."""
        returned = RETURNED % self.product.name
        for state in ('draft', 'sale'):
            with self.subTest(state=state):
                order = self._order(self.wholesale, qty=100)
                order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -90})]
                if state == 'sale':
                    order.action_confirm()
                new, old = order.order_line.ids
                self.assertFalse(self._below_cost(order, (new, 100, 8000), (old, -90, -7200)))
                self.assertEqual(self._below_cost(order, (new, 100, 7000), (old, -90, -7200)), returned)
                self.assertFalse(self._below_cost(order, (new, 100, 7000), (old, -90, -6300)))
                self.assertEqual(self._below_cost(order, (new, 100, 7000), (old, -90, -6390)), returned)    # 71
                # قطعة واحدة بسعر أقل تكفي، ولو في سطر وحدها.
                self.assertEqual(self._below_cost(order, (new, 99, 7920), (new, 1, 75), (old, -90, -7200)), returned)
                # السعر الأعلى لا يغيّر شيئًا، ولا سعر صنف آخر.
                self.assertFalse(self._below_cost(order, (new, 100, 9000), (old, -90, -7200)))
        pos_order = self._sell_lines(self.wholesale, self.cash, [
            (self.product, 100, 70, order.order_line[0]), (self.product, -90, 80, order.order_line[1])], order)
        self.assertEqual(pos_order.amount_total, -200)
        self.assertIn(returned, self._notes(pos_order).body)

    def test_approved_return_price_with_a_cheaper_sale(self):
        """وافق مدير المبيعات على راجع بـ 85 مع بيع بـ 80. لو نزل البيع إلى 75 فلم يوافق أحد على الاثنين معًا."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({
            'product_id': self.product.id, 'product_uom_qty': -2, 'price_unit': 85})]
        order.with_user(self.manager).action_confirm()
        new, old = order.order_line.ids
        self.assertFalse(self._below_cost(order, (new, 10, 800), (old, -2, -170)))
        self.assertEqual(self._below_cost(order, (new, 10, 750), (old, -2, -170)), RETURNED % self.product.name)
        self.assertFalse(self._below_cost(order, (new, 10, 750), (old, -2, -150)))

    def test_cheaper_sale_with_an_order_discount(self):
        """خصم 10% على الأمر: 100 تصبح 90. زاد الكاشير الخصم فنزل السعران معًا، ثم نزّل سعر الجديدة وحده."""
        order = self._order(self.retail, qty=10)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -5})]
        self._discount(order, 0.1)
        order.action_confirm()
        new, old, discount = order.order_line.ids
        self.assertFalse(self._below_cost(order, (new, 10, 1000), (old, -5, -500), (discount, 1, -50)))
        self.assertFalse(self._below_cost(order, (new, 10, 1000), (old, -5, -500), (discount, 1, -75)))
        self.assertEqual(self._below_cost(order, (new, 10, 900), (old, -5, -500), (discount, 1, -50)),
                         RETURNED % self.product.name)
        self.assertFalse(self._below_cost(order, (new, 10, 900), (old, -5, -450), (discount, 1, -50)))
        # حذف سطر الخصم: كتبه في سعر الجديدة ونسي الراجعة.
        self.assertFalse(self._below_cost(order, (new, 10, 900), (old, -5, -450)))

    def test_cheaper_sale_in_dozens(self):
        """الجديدة بالدستة (1200) والراجعة بالقطعة. نزّل الكاشير القطعة من 100 إلى 90."""
        order = self._order(self.retail, product_uom_id=self.dozen.id)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -6})]
        order.action_confirm()
        new, old = order.order_line.ids
        self.assertFalse(self._below_cost(order, (new, 12, 1200), (old, -6, -600)))
        self.assertEqual(self._below_cost(order, (new, 12, 1080), (old, -6, -600)), RETURNED % self.product.name)
        self.assertFalse(self._below_cost(order, (new, 12, 1080), (old, -6, -540)))

    def test_goods_the_shop_takes_twice(self):
        """أخذ المحل 2 من الأربعة (فأصبح على العميل 640) وردّهما ثم أخذهما: لا دين جديد."""
        self.wholesale.credit_limit = 640
        order, new, old = self._with_old_goods()
        for qty in (-2, 2, -2):
            pos_order = self._sell_lines(self.wholesale, self.cash, [(self.product, qty, 80, old)], order)
            self.assertFalse(self._notes(pos_order))                   # ما توقعته الشاشة قبل الدفع
            self.assertEqual(self._total_due(), 640)

    def test_goods_the_shop_takes_after_the_order_is_paid(self):
        """أخذ العميل الجديدة ودفع ثمنها، ثم جاء بالأربعة القديمة وأخذ ثمنها: ليس عليه دين من هذا الأمر."""
        self.wholesale.credit_limit = 480
        order, new, old = self._with_old_goods()
        self._sell_lines(self.wholesale, self.cash, [(self.product, 10, 80, new)], order)
        self._sell(self.wholesale, 5, self.on_account)                 # بيعة أخرى بـ 400
        pos_order = self._sell_lines(self.wholesale, self.cash, [(self.product, -4, 80, old)], order)
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._total_due(), 400)

    def test_order_discount_raised_at_the_checkout(self):
        """الخصم 16، والكاشير كتب مكانه 300: الصافي 50 للقطعة."""
        for state in ('draft', 'sale'):
            with self.subTest(state=state):
                order, goods, discount = self._with_discount()
                if state == 'sale':
                    order.action_confirm()
                self.assertFalse(self._below_cost(order, (goods.id, 10, 800), (discount.id, 1, -16)))
                self.assertIn('أقل من التكلفة', self._below_cost(order, (goods.id, 10, 800), (discount.id, 1, -300)))

    def test_order_discount_without_its_goods(self):
        """حذف الكاشير الأصناف وترك الخصم وحده: المحل يدفع للعميل."""
        order, goods, discount = self._with_discount()
        order.action_confirm()
        self.assertEqual(self._below_cost(order, (discount.id, 1, -16)), DISCOUNT % discount.product_id.display_name)
        # أخذ العميل جزءًا من الأصناف ومعه الخصم كله، كما كان قبل ذلك.
        self.assertFalse(self._below_cost(order, (goods.id, 1, 80), (discount.id, 1, -16)))

    def test_order_discount_removed_at_the_checkout(self):
        """الأمر فيه راجع وخصم 2%، وحذف الكاشير الخصم: السعران 80 بلا خصم، ولم يخسر المحل شيئًا."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({'product_id': self.product.id, 'product_uom_qty': -2})]
        self.env['sale.order.discount'].create({
            'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': 0.02,
        }).action_apply_discount()
        order.action_confirm()
        sold, returned, discount = order.order_line.ids
        self.assertFalse(self._below_cost(order, (sold, 10, 800), (returned, -2, -160), (discount, 1, -12.8)))
        self.assertFalse(self._below_cost(order, (sold, 10, 800), (returned, -2, -160)))
        self.assertIn('أصناف راجعة', self._below_cost(order, (sold, 10, 800), (returned, -2, -164)))    # 82
        # حذف الجديدة وترك الخصم مع الراجع وحده: يأخذ العميل 172.8.
        self.assertIn('خصم يحتاج موافقة', self._below_cost(order, (returned, -2, -160), (discount, 1, -12.8)))
        self.assertFalse(self._below_cost(order, (returned, -2, -160)))

    def test_discounted_goods_turned_into_a_return(self):
        """10 زيت بـ 100 وخصم 20% على الأمر. حوّلها الكاشير إلى راجع بزر +/-: يأخذ العميل 800 على الأكثر."""
        for state in ('draft', 'sale'):
            with self.subTest(state=state):
                order = self._order(self.retail, qty=10)
                self._discount(order, 0.2)
                if state == 'sale':
                    order.action_confirm()
                goods, discount = order.order_line
                returned, refused = RETURNED % self.product.name, DISCOUNT % discount.product_id.display_name
                # ترك سطر الخصم كما هو، فيأخذ 1200. ثم صحّح السعر وحده، فيأخذ 1000.
                untouched = discount.id, 1, -200
                self.assertEqual(
                    self._below_cost(order, (goods.id, -10, -1000), untouched), '%s\n%s' % (returned, refused))
                self.assertEqual(self._below_cost(order, (goods.id, -10, -800), untouched), refused)
                # حذف سطر الخصم، فيأخذ 1000.
                self.assertEqual(self._below_cost(order, (goods.id, -10, -1000)), returned)
                self.assertEqual(self._below_cost(order, (goods.id, -10, -810)), returned)
                self.assertFalse(self._below_cost(order, (goods.id, -10, -800)))
                # حوّل سطر الخصم أيضًا، فيأخذ 800. ولو رجعت 20 قطعة فخصم 10 منها لا يكفي.
                turned = discount.id, -1, 200
                self.assertFalse(self._below_cost(order, (goods.id, -10, -1000), turned))
                self.assertEqual(self._below_cost(order, (goods.id, -20, -2000), turned), returned)
                # رجعت قطعة واحدة.
                self.assertEqual(
                    self._below_cost(order, (goods.id, -1, -100), untouched), '%s\n%s' % (returned, refused))
                self.assertEqual(self._below_cost(order, (goods.id, -1, -100)), returned)
                self.assertFalse(self._below_cost(order, (goods.id, -1, -80)))
                self.assertFalse(self._below_cost(order, (goods.id, -1, -100), (discount.id, -0.1, 20)))

    def test_note_on_discounted_goods_turned_into_a_return(self):
        """السيرفر يسجّل ما وافق عليه المدير، ولا يسجّل شيئًا لو حوّل الكاشير السطرين معًا."""
        order = self._order(self.retail, qty=10)
        self._discount(order, 0.2)
        order.action_confirm()
        goods, discount = order.order_line
        for qty, total in ((1, -1200), (-1, -800)):
            with self.subTest(total=total):
                pos_order = self._sell_lines(self.retail, self.cash, [
                    (self.product, -10, 100, goods), (discount.product_id, qty, -200, discount)], order)
                self.assertEqual(pos_order.amount_total, total)
                note = self._notes(pos_order).body or ''
                for problem in (RETURNED % self.product.name, DISCOUNT % discount.product_id.display_name):
                    self.assertEqual(problem in note, total == -1200)

    def test_some_of_the_discounted_goods_turned_into_a_return(self):
        """زيت بـ 1000 وسكر بـ 500، وخصم 20% على الأمر. أخذ العميل الزيت وأرجع السكر: ثمنه 400 على الأكثر."""
        sugar = self._product('سكر 1 كيلو', list_price=50, standard_price=30)
        order = self._order(self.retail, qty=10)
        order.order_line = [Command.create({'product_id': sugar.id, 'product_uom_qty': 10})]
        self._discount(order, 0.2)
        order.action_confirm()
        oil, sugar_line, discount = order.order_line.ids
        returned = RETURNED % sugar.name
        sold = oil, 10, 1000
        self.assertEqual(self._below_cost(order, sold, (sugar_line, -10, -500), (discount, 1, -300)), returned)
        self.assertEqual(self._below_cost(order, sold, (sugar_line, -10, -500), (discount, 1, -200)), returned)
        self.assertFalse(self._below_cost(order, sold, (sugar_line, -10, -400), (discount, 1, -200)))
        self.assertFalse(self._below_cost(order, (oil, 10, 800), (sugar_line, -10, -400)))
        # الخصم كله على الزيت وحده: 70 للقطعة، وهي تكلفته. ثم 69.
        self.assertFalse(self._below_cost(order, sold, (sugar_line, -10, -400), (discount, 1, -300)))
        self.assertEqual(self._below_cost(order, sold, (sugar_line, -10, -400), (discount, 1, -310)),
                         'أصناف سعرها أقل من التكلفة: %s' % self.product.name)
        # رجع السكر وحده، ومعه خصمه بالموجب.
        self.assertFalse(self._below_cost(order, (sugar_line, -10, -500), (discount, -1, 100)))
        self.assertEqual(self._below_cost(order, (sugar_line, -10, -500), (discount, -1, 90)), returned)

    def test_one_of_two_discount_lines_turned_into_a_return(self):
        """زيت بضريبة وسكر بدونها: أودو يكتب لكل منهما سطر خصم. أرجع العميل الزيت مع خصمه، وأخذ السكر."""
        sugar = self._product('سكر 1 كيلو', list_price=50, standard_price=30)
        for name, included in (('السعر قبل الضريبة', False), ('السعر شامل الضريبة', True)):
            with self.subTest(name):
                self.product.taxes_id = self._tax(name, 14, included=included)
                order = self._order(self.retail, qty=10)
                order.order_line = [Command.create({'product_id': sugar.id, 'product_uom_qty': 10})]
                self._discount(order, 0.2)
                order.action_confirm()
                oil, sugar_line = order._get_goods_lines()
                oil_discount = order._get_order_discount_lines().filtered('tax_ids')
                sugar_discount = order._get_order_discount_lines() - oil_discount

                def ask(oil_discount_sign):
                    return self._below_cost(order, *[
                        (line.id, sign * line.product_uom_qty, sign * line.price_subtotal) for line, sign in (
                            (oil, -1), (sugar_line, 1), (oil_discount, oil_discount_sign), (sugar_discount, 1))])

                self.assertFalse(ask(-1))
                # نسي خصم الزيت، فأصبح الخصمان على السكر وحده.
                self.assertEqual(ask(1), 'أصناف سعرها أقل من التكلفة: %s\n%s' % (
                    sugar.name, RETURNED % self.product.name))

    def test_dozen_turned_into_a_return(self):
        """الأمر بالدستة (1200 وعليها خصم 20%)، والكاشير بالقطعة: 80 للقطعة على الأكثر."""
        order = self._order(self.retail, product_uom_id=self.dozen.id)
        self._discount(order, 0.2)
        goods, discount = order.order_line.ids
        self.assertFalse(self._below_cost(order, (goods, -12, -1200), (discount, -1, 240)))
        self.assertFalse(self._below_cost(order, (goods, -6, -480)))
        self.assertIn('أصناف راجعة', self._below_cost(order, (goods, -6, -486)))
        self.assertIn('أصناف راجعة', self._below_cost(order, (goods, -12, -1200), (discount, 1, -240)))

    def test_compensation_in_a_return_order(self):
        """أمر كله راجع، ومعه 50 تعويضًا كتبها البائع بالسالب. وافق مدير المبيعات عليهما معًا."""
        order = self._order(self.wholesale, qty=-10)
        order.order_line = [Command.create({'name': 'تعويض', 'price_unit': -50})]
        order.with_user(self.manager).action_confirm()
        goods, compensation = order.order_line.ids
        self.assertFalse(self._below_cost(order, (goods, -10, -800), (compensation, 1, -50)))
        self.assertIn('أصناف راجعة', self._below_cost(order, (goods, -10, -800), (compensation, 1, -60)))
        self.assertEqual(self._below_cost(order, (compensation, 1, -50)), DISCOUNT % 'تعويض')

    def test_order_with_an_earlier_payment(self):
        """عربون دُفع من قبل يصل إلى الشاشة بالسالب، وبلا رقم سطر: ليس خصمًا."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        pos_order = self._sell_lines(self.wholesale, self.cash, [
            (self.product, 10, 80, order.order_line),
            (self.config.down_payment_product_id, -1, 100, False)], order)
        self.assertFalse(self._notes(pos_order))

    def test_deposit_refunded_on_an_unlocked_order(self):
        """فتح المدير قفل الأمر، ثم رُدّ العربون في الكاشير: بيعة تمت لا يرفضها فحص التعديل."""
        self.wholesale.credit_limit = 800
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        deposit = self._pos_deposit(order, 100)
        order.with_user(self.manager).action_unlock()
        self._sell(self.wholesale, 1, self.on_account)                 # على العميل الآن 780
        self._sell(self.wholesale, -1, self.cash, price=100,
                   product=self.config.down_payment_product_id, refund_of=deposit)
        self.assertEqual(self._total_due(), 880)
