from odoo.tests import tagged

from odoo.addons.wholesale_trade.tests.common import OrderStepsCommon

from .common import WholesalePosCommon


@tagged('post_install', '-at_install')
class TestPosReturnedGoods(OrderStepsCommon, WholesalePosCommon):
    """أمر بيع بعض خطواته من المكتب وبعضها من الكاشير. ما رجع يُباع في الكاشير قبل باقي الأمر."""

    TIMES = {**OrderStepsCommon.TIMES, 'pos_order': 'date_order'}

    def _step_sell(self, qty):
        """بيع نقدي من أمر البيع. ما توقعته الشاشة قبل الدفع هو الدين بعده."""
        before = sum(self._due(self.customer))
        cleared = self.order._get_debt_cleared_in_pos([(self.order.order_line.id, qty, qty * 80)])
        self.receipt = self._sell(self.customer, qty, self.cash, sale_order=self.order)
        self.assertAlmostEqual(sum(self._due(self.customer)), before - cleared)

    def _step_refund(self, qty):
        self._sell(self.customer, -qty, self.cash, refund_of=self.receipt)

    def test_goods_returned_to_the_office_then_sold(self):
        """الخمسة الباقية ما زالت عليه، مهما أخذ من الخمسة الراجعة."""
        for sold, due in ((5, 400), (7, 240), (10, 0)):
            with self.subTest(sold=sold):
                self._assert_debts(*self.HALF_CAME_BACK, 'sell %s' % sold, (0, due))

    def test_checkout_sells_a_part_and_the_office_delivers_the_rest(self):
        """بعد بيع قطعتين يعيد أودو حساب ما ينتظر التسليم: 8، منها 3 راجعة. خروجها دين جديد."""
        for policy in ('order', 'delivery'):
            with self.subTest(policy=policy):
                self.product.invoice_policy = policy
                self._assert_debts(
                    *self.HALF_CAME_BACK, 'sell 2', (0, 400), 'deliver 8', (0, 640), 'invoice 8', (640, 0))

    def test_credit_note_after_the_sale(self):
        """رجعت الخمسة وباعها الكاشير، ثم صدر إشعارها الدائن: المخزن يعرف أنها رجعت قبل البيع."""
        self._assert_debts(
            'deliver 5', 'invoice 5', 'take_back 5', (400, 400), 'sell 5', (400, 0), 'credit 5', (0, 400))

    def test_part_of_the_delivery_is_not_invoiced(self):
        """سُلّم 8 وفُوتر 5، ورجع 3 بإشعار دائن، ثم باع الكاشير 5: معه 10، ودفع أو فُوتر له 7."""
        for policy in ('order', 'delivery'):
            with self.subTest(policy=policy):
                self.product.invoice_policy = policy
                self._assert_debts(
                    'deliver 8', 'invoice 5', 'take_back 3', 'credit 3', (160, 400), 'sell 5', (160, 240))

    def test_deliveries_not_recorded_in_the_stock(self):
        """محل لا يسجّل التسليم: يُعرف من وقت الإشعار الدائن هل باع الكاشير ما رجع، أم رجع بعد البيع."""
        self._assert_debts('invoice 5', 'credit 5', 'sell 5', (0, 400), 'invoice 5', (400, 0))
        self._assert_debts('sell 5', 'invoice 5', (400, 0), 'credit 5', (0, 0))

    def test_goods_returned_to_the_checkout_then_invoiced(self):
        """باع الكاشير 5 ورجعت إليه. لو سجّل المخزن تسليم 5 فهي باقي الأمر، وإلا فالفاتورة تبيع الراجعة أولًا."""
        self._assert_debts('sell 5', 'refund 5', 'deliver 5', (0, 400), 'invoice 5', (400, 0))
        self._assert_debts(
            'sell 5', 'refund 5', (0, 400), 'invoice 5', (400, 400), 'invoice 5', (800, 0))

    def test_discount_is_not_a_return(self):
        """خصم 10 جنيه لكل قطعة من الخمسة، ثم دفع ثمن الخمسة الأخرى في الكاشير."""
        self._assert_debts('invoice 5', 'credit 5 10', 'sell 5', (350, 0))

    def test_credit_limit_when_returned_goods_are_sold(self):
        """عليه 400 لباقي الأمر. لو أخذ الخمسة الراجعة بالآجل يصبح عليه 800."""
        self._assert_debts(*self.HALF_CAME_BACK)
        self.customer.credit_limit = 799
        self.assertFalse(self._problem(0, self.order, 5, 400, self.customer))  # نقدًا
        self.assertIn('حد الائتمان', self._problem(400, self.order, 5, 400, self.customer))
        self.customer.credit_limit = 800
        self.assertFalse(self._problem(400, self.order, 5, 400, self.customer))
        self.assertFalse(self._notes(self._sell(self.customer, 5, self.on_account, sale_order=self.order)))
        self.assertEqual(self._due(self.customer), (0, 800))
