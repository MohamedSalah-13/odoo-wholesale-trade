from datetime import timedelta

from freezegun import freeze_time

from odoo import fields
from odoo.tests import tagged

from .common import WholesalePosCommon


@tagged('post_install', '-at_install')
class TestPosDebts(WholesalePosCommon):
    """آجل الكاشير في شاشة ديون العملاء. و_due تقارن الشاشة بحد الائتمان في كل اختبارات الكاشير الأخرى."""

    def _assert_debt(self, invoiced, uninvoiced, ages):
        self.assertEqual(self._due(self.wholesale), (invoiced, uninvoiced))
        debt = self._debt(self.wholesale)
        self.assertEqual(debt.total, invoiced + uninvoiced)
        self.assertEqual({age: amount for age, amount in self._ages(debt).items() if amount}, ages)
        # حد يساوي الإجمالي لا يمنع البيع الآجل، وأقل منه بقرش يمنع: الرقمان واحد.
        self.wholesale.credit_limit = debt.total + 80
        self.assertFalse(self._problem(80))
        self.wholesale.credit_limit = debt.total + 79.99
        self.assertIn('حد الائتمان', self._problem(80))

    def test_on_account_before_and_after_closing(self):
        """قبل إغلاق الوردية: بيع لم يُفوتر. وبعده: رصيد في الحسابات، وعمره من يوم الإغلاق. والإجمالي لا يتغير."""
        self._sell(self.wholesale, 10, self.on_account)
        self._assert_debt(0, 800, {})
        self._close_session()
        self._assert_debt(800, 0, {'not_due': 800})
        with freeze_time(fields.Date.today() + timedelta(days=45)):
            self._assert_debt(800, 0, {'late_60': 800})

    def test_on_account_with_invoice_and_refund(self):
        sale = self._sell(self.wholesale, 10, self.on_account, invoice=True)
        self._assert_debt(800, 0, {'not_due': 800})
        self._sell(self.wholesale, 5, self.on_account)
        self._assert_debt(800, 400, {'not_due': 800})
        self._sell(self.wholesale, -2, self.on_account, invoice=True, refund_of=sale)
        self._assert_debt(640, 400, {'not_due': 640})

    def test_deposit_paid_at_the_checkout(self):
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self._pos_deposit(order, 200)
        self._assert_debt(0, 600, {})

    def test_manager_without_checkout_rights(self):
        """مدير المبيعات ليس له صلاحية في الكاشير، ويرى آجل الكاشير ضمن الدين."""
        self.assertFalse(self.manager.has_group('point_of_sale.group_pos_user'))
        self._sell(self.wholesale, 10, self.on_account)
        self.assertEqual(self._debt(self.wholesale, self.manager).uninvoiced, 800)
