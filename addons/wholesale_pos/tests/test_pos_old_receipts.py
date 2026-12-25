from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon

REFUNDED = 'أصناف راجعة بأكثر مما دفعه العميل بعد خصم الإيصال: %s'


@tagged('post_install', '-at_install')
class TestPosOldReceipts(WholesalePosCommon):
    """مرتجع من إيصال عليه خصم. شاشة المرتجع تُرجع السطور التي اختارها الكاشير فقط، وسطر الخصم واحد منها."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sugar = cls._product('سكر 1 كيلو', list_price=50, standard_price=30, available_in_pos=True)

    def _collect_order(self, order, *extra_lines):
        """يؤكد أمر البيع ويحصّله الكاشير كله. extra_lines: ما أضافه الكاشير بنفسه (الصنف، الكمية، السعر)."""
        order.action_confirm()
        return self._sell_lines(order.partner_id, self.cash, [
            (line.product_id, line.product_uom_qty, line.price_unit, line) for line in order.order_line
        ] + [(*line, None) for line in extra_lines], order)

    def _receipt(self):
        """10 زيت بـ 100 وخصم 20% على الأمر، دفع العميل 800. يعيد (الإيصال، سطر الزيت، سطر الخصم)."""
        order = self._order(self.retail, qty=10)
        self._discount(order, 0.2)
        receipt = self._collect_order(order)
        self.assertEqual(receipt.amount_total, 800)
        return receipt, *receipt.lines

    def _note(self, receipt, *lines):
        """نص الملاحظة على المرتجع، أو False. lines: (سطر الإيصال، الكمية الراجعة)."""
        return self._notes(self._refund_receipt(receipt, *lines)).body or False

    def _assert_refused(self, note, *names):
        self.assertIn(REFUNDED % '، '.join(names), note or '')

    def test_goods_without_the_discount(self):
        """رجع الزيت وحده فأخذ العميل 1000. ولو رجع معه سطر الخصم يأخذ 800 كما دفع."""
        receipt, oil, discount = self._receipt()
        refund = self._refund_receipt(receipt, (oil, 10))
        self.assertEqual(refund.amount_total, -1000)
        self._assert_refused(self._notes(refund).body, self.product.name)
        receipt, oil, discount = self._receipt()
        refund = self._refund_receipt(receipt, (oil, 10), (discount, 1))
        self.assertEqual(refund.amount_total, -800)
        self.assertFalse(self._notes(refund))

    def test_some_of_the_goods(self):
        """رجعت 3 قطع من 10، ومعها 0.3 من سطر الخصم."""
        for discount_qty, is_refused in ((0, True), (0.29, True), (0.3, False), (1, False)):
            with self.subTest(discount_qty=discount_qty):
                receipt, oil, discount = self._receipt()
                note = self._note(receipt, (oil, 3), *([(discount, discount_qty)] if discount_qty else []))
                self.assertEqual(bool(note), is_refused)
        receipt, oil, discount = self._receipt()
        self.assertFalse(self._note(receipt, (discount, 1)))                    # العميل هو من يدفع

    def test_goods_returned_in_two_visits(self):
        """5 ثم 5. الخصم الذي رجع في المرة الأولى يُحسب في الثانية، والخسارة التي وافق عليها المدير لا تتكرر."""
        for first, second, notes in (
                (0.5, 0.5, (False, False)), (1, 0, (False, False)), (0, 0.5, (True, False)),
                (0, 0, (True, True)), (0.8, 0.2, (False, False)), (0.8, 0.1, (False, True))):
            with self.subTest(first=first, second=second):
                receipt, oil, discount = self._receipt()
                self.assertEqual(notes, tuple(
                    bool(self._note(receipt, (oil, 5), *([(discount, qty)] if qty else [])))
                    for qty in (first, second)))

    def test_refund_that_was_not_completed(self):
        """مرتجع لسطر الخصم محفوظ ولم يُدفع: لم يدفع العميل شيئًا، فلا يُحسب له."""
        receipt, oil, discount = self._receipt()
        self._sell_lines(self.retail, None, [(discount.product_id, -1, -200, False)], refund_of=receipt)
        self._assert_refused(self._note(receipt, (oil, 10)), self.product.name)

    def test_receipt_without_a_discount(self):
        """بسعره يوم البيع ولو نزل السعر بعدها، وليس بأعلى منه. شاشة الكاشير نفسها لا تسمح بتغييره."""
        receipt = self._sell(self.retail, 10, self.cash, price=100)
        self.product.list_price = 75
        self.assertFalse(self._note(receipt, (receipt.lines, 4)))
        self.assertFalse(self._note(receipt, (receipt.lines, 3)))
        refund = self._sell(self.retail, -3, self.cash, price=101, refund_of=receipt)
        self._assert_refused(self._notes(refund).body, self.product.name)

    def test_a_discount_line_for_every_tax(self):
        """زيت بضريبة وسكر بدونها: لكل منهما سطر خصم. يرجع كل صنف مع خصمه."""
        for name, included in (('السعر قبل الضريبة', False), ('السعر شامل الضريبة', True)):
            with self.subTest(name):
                self.product.taxes_id = self._tax(name, 14, included=included)
                receipts = []
                for _receipt in range(4):
                    order = self._order(self.retail, qty=10)
                    order.order_line = [Command.create({'product_id': self.sugar.id, 'product_uom_qty': 10})]
                    self._discount(order, 0.2)
                    receipt = self._collect_order(order)
                    oil, sugar = (receipt.lines.filtered(
                        lambda line: line.product_id == product) for product in (self.product, self.sugar))
                    discounts = receipt.lines - oil - sugar
                    self.assertEqual(len(discounts), 2)
                    receipts.append((receipt, oil, sugar, discounts.filtered('tax_ids'),
                                     discounts.filtered(lambda line: not line.tax_ids)))
                receipt, oil, sugar, oil_discount, sugar_discount = receipts[0]
                self.assertFalse(self._note(receipt, (oil, 3), (oil_discount, 0.3)))
                self.assertFalse(self._note(receipt, (sugar, 10), (sugar_discount, 1)))
                self.assertFalse(self._note(receipt, (oil, 7), (oil_discount, 0.7)))
                receipt, oil, sugar, oil_discount, sugar_discount = receipts[1]
                self._assert_refused(self._note(receipt, (oil, 10)), self.product.name)
                self._assert_refused(self._note(receipt, (sugar, 10)), self.sugar.name)
                # خصم السكر (100) أقل من خصم الزيت.
                receipt, oil, sugar, oil_discount, sugar_discount = receipts[2]
                self._assert_refused(self._note(receipt, (oil, 10), (sugar_discount, 1)), self.product.name)
                receipt, oil, sugar, oil_discount, sugar_discount = receipts[3]
                self._assert_refused(
                    self._note(receipt, (oil, 10), (sugar, 10)), self.product.name, self.sugar.name)

    def test_goods_the_cashier_added_to_a_discounted_order(self):
        """الخصم على أصناف الأمر وحدها. سكر أضافه الكاشير بسعره الكامل يرجع بسعره الكامل."""
        order = self._order(self.retail, qty=10)
        self._discount(order, 0.2)
        receipt = self._collect_order(order, (self.sugar, 10, 50))
        oil, discount, sugar = receipt.lines
        self.assertEqual(sugar.product_id, self.sugar)
        self.assertFalse(self._note(receipt, (sugar, 10)))
        self._assert_refused(self._note(receipt, (oil, 10)), self.product.name)

    def test_deposit_is_not_a_discount(self):
        """دفع العميل عربونًا 100 ثم 700: ترجع البضاعة بـ 800."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        deposit = self._pos_deposit(order, 100)
        receipt = self._sell_lines(self.wholesale, self.cash, [
            (self.product, 10, 80, order.order_line.filtered(lambda line: line.product_id == self.product)),
            (self.config.down_payment_product_id, -1, 100, False)], order)
        self.assertEqual(receipt.amount_total, 700)
        self.assertFalse(self._note(receipt, (receipt.lines[0], 10)))
        self.assertFalse(self._note(deposit, (deposit.lines, 1)))

    def test_discount_the_cashier_made_with_a_service(self):
        """توصيل × -1 خصم وافق عليه المدير: دفع العميل 950. وأودو لا يسمح بإرجاع سطر كميته بالسالب."""
        delivery = self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})
        receipt = self._sell_lines(self.retail, self.cash, [
            (self.product, 10, 100, False), (delivery, -1, 50, False)])
        self._assert_refused(self._note(receipt, (receipt.lines[0], 10)), self.product.name)

    def test_goods_exchanged_in_the_receipt(self):
        """10 زيت بـ 100، وأخذ المحل سكرًا قديمًا بـ 50. السكر بضاعة وليس خصمًا."""
        receipt = self._sell_lines(self.retail, self.cash, [
            (self.product, 10, 100, False), (self.sugar, -1, 50, False)])
        self.assertFalse(self._note(receipt, (receipt.lines[0], 10)))

    def test_combo_of_a_discounted_order(self):
        """كومبو بـ 120 وخصم 10% على الأمر: دفع العميل 108. الشاشة تحمّل أصنافه في سطور منفصلة."""
        combo = self._combo('عرض رمضان', 120, self.product, self.sugar)

        def sell():
            order = self._combo_order(combo)
            self._discount(order, 0.1)
            receipt = self._collect_order(order)
            self.assertEqual(receipt.amount_total, 108)
            return receipt, *receipt.lines

        receipt, main, oil, sugar, discount = sell()
        self._assert_refused(
            self._note(receipt, (main, 1), (oil, 1), (sugar, 1)), self.product.name, self.sugar.name)
        receipt, main, oil, sugar, discount = sell()
        self.assertFalse(self._note(receipt, (main, 1), (oil, 1), (sugar, 1), (discount, 1)))
        # الزيت وحده بـ 80، ونصيبه ثلثا الخصم.
        receipt, main, oil, sugar, discount = sell()
        self._assert_refused(self._note(receipt, (oil, 1), (discount, 0.6)), self.product.name)
        self.assertFalse(self._note(receipt, (sugar, 1), (discount, 0.4)))

    def test_combo_the_cashier_sold(self):
        """كومبو أضافه الكاشير بـ 120، وخصم 12 بسطر توصيل: يُذكر باسمه، وليس بأسماء أصنافه."""
        combo = self._combo('عرض رمضان', 120, self.product, self.sugar)
        delivery = self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'available_in_pos': True, 'taxes_id': [Command.clear()]})

        def sell(*discounts):
            return self._sell_lines(self.retail, self.cash, [
                (combo, 2, 0, False), (self.product, 2, 80, False), (self.sugar, 2, 40, False),
                *[(delivery, 1, price, False) for price in discounts]], combos={1: 0, 2: 0})

        receipt = sell()
        self.assertFalse(self._note(receipt, *[(line, 1) for line in receipt.lines]))
        receipt = sell(-24)
        *pieces, discount = receipt.lines
        note = self._note(receipt, *[(line, 1) for line in pieces])
        self._assert_refused(note, 'عرض رمضان')
        self.assertNotIn(self.product.name, note)
        self.assertFalse(self._note(receipt, *[(line, 1) for line in pieces], (discount, 0.5)))
