from odoo.tests import tagged

from .common import OrderStepsCommon


@tagged('post_install', '-at_install')
class TestReturnedGoods(OrderStepsCommon):
    """ما رجع من أمر البيع ليس دينًا، حتى يخرج للعميل من جديد."""

    def test_returned_goods_delivered_again(self):
        """خرجت الخمسة الراجعة من جديد، فعليه العشرة كلها. ثم فُوترت، ثم خرج باقي الأمر وفُوتر."""
        for policy in ('order', 'delivery'):
            with self.subTest(policy=policy):
                self.product.invoice_policy = policy
                self._assert_debts(
                    *self.HALF_CAME_BACK, 'deliver_again 5', (0, 800), 'invoice 5', (400, 400),
                    'deliver 5', (400, 400), 'invoice 5', (800, 0))

    def test_only_the_rest_of_the_order_delivered(self):
        """خرج باقي الأمر، والخمسة الراجعة ما زالت في المحل."""
        self._assert_debts(*self.HALF_CAME_BACK, 'deliver 5', (0, 400), 'invoice 5', (400, 0))

    def test_exchange_is_not_new_debt(self):
        """قطعتان تالفتان خرج بدلهما بلا إشعار دائن: الفاتورة كما هي. ولا يغيّر ذلك خصم بعدها أو مرتجع قبلها."""
        for policy in ('order', 'delivery'):
            with self.subTest(policy=policy):
                self.product.invoice_policy = policy
                self._assert_debts(
                    'deliver 10', 'invoice 10', 'take_back 2', 'exchange 2', (800, 0), 'credit 10 5', (750, 0))
                self._assert_debts(
                    'deliver 10', 'invoice 10', 'take_back 2', 'credit 2', 'take_back 2', 'exchange 2', (640, 0))

    def test_exchange_after_a_credit_note(self):
        """رُدّ ثمن القطعتين، ثم خرج بدلهما: ثمن البدل دين جديد. ولو أخذهما المحل بـ 70 بدل 80 فالحكم واحد."""
        self._assert_debts(
            'deliver 10', 'invoice 10', 'take_back 2', 'credit 2', (640, 0), 'exchange 2', (640, 160),
            'invoice 2', (800, 0))
        self._assert_debts(
            'deliver 10', 'invoice 10', 'take_back 2', 'credit 2 70', (660, 0), 'exchange 2', (660, 160))

    def test_deliveries_not_recorded_in_the_stock(self):
        """محل يصدر الفواتير ولا يسجّل التسليم: الإشعار الدائن معناه أن البضاعة رجعت، والفاتورة بعده تبيعها."""
        self._assert_debts(
            'invoice 5', 'credit 5', (0, 400), 'invoice 5', (400, 400), 'invoice 5', (800, 0))

    def test_deliveries_recorded_after_the_invoices(self):
        """أمين المخزن سجّل التسليم والمرتجع بعد صدور أوراقهما: لا يتغير الدين، ولا يُحسب المرتجع مرتين."""
        self._assert_debts(
            'invoice 6', 'credit 1', (400, 320), 'deliver 6', (400, 320), 'take_back 1', (400, 320),
            'deliver_again 1', (400, 400))

    def test_discount_is_not_a_return(self):
        """إشعار دائن بـ 10 جنيه لكل قطعة من الخمسة: خصم، والبضاعة مع العميل. لا يبقى إلا الخمسة الأخرى."""
        self._assert_debts('invoice 5', 'credit 5 10', (350, 400), 'invoice 5', (750, 0))
        self._assert_debts(
            'deliver 5', 'invoice 5', 'credit 5 10', (350, 400), 'deliver 5', 'invoice 5', (750, 0))

    def test_price_given_back_without_the_goods(self):
        """رُدّ ثمن قطعة تالفة كاملًا وبقيت مع العميل: المخزن لم يسجّل رجوعها، فلن تُفوتر من جديد."""
        self._assert_debts(
            'deliver 5', 'invoice 5', 'credit 1', (320, 400), 'deliver 5', 'invoice 5', (720, 0))

    def test_corrected_invoice_after_a_return(self):
        """الفاتورة البديلة عن فاتورة فيها غلطة لا تُخرج بضاعة من جديد."""
        self._assert_debts(
            'invoice 5', 'credit 2', (240, 400), 'correct', 'post_the_draft', (240, 400))
        self._assert_debts(
            'invoice 5', 'credit 5', 'invoice 5', (400, 400), 'correct', (0, 800), 'post_the_draft', (400, 400))
