from contextlib import suppress
from unittest import SkipTest

from odoo.fields import Command
from odoo.tests import HttpCase, new_test_user, tagged

from .common import WholesalePosCommon


@tagged('post_install', '-at_install')
class TestCheckoutScreen(WholesalePosCommon, HttpCase):
    """شاشة الكاشير في متصفح حقيقي: هل ما زال أودو يستدعي كود static/src بعد آخر تحديث له؟
    الخطوات في static/tests/tours/checkout_tour.js. والحسابات نفسها تختبرها الملفات الأخرى.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.session = None                          # HttpCase يستخدم الاسم نفسه لجلسة المتصفح، لا لوردية الكاشير
        cls.pos_manager = new_test_user(
            cls.env, login='trade_pos_manager', groups='base.group_user,point_of_sale.group_pos_manager')
        cls.sugar = cls._product(
            'سكر 1 كيلو', list_price=50, half_wholesale_price=45, wholesale_price=40, standard_price=30,
            available_in_pos=True)

    def start_tour(self, *args, **kwargs):
        """أول فتح لـ Chrome قد يأخذ دقيقة على جهاز بطيء، وأودو ينتظره 10 ثوانٍ ثم يتخطى الاختبار دون أن يفشل."""
        for _attempt in range(6):
            with suppress(SkipTest):
                return super().start_tour(*args, **kwargs)
        self.fail('لم يفتح Chrome. شغّل الاختبارات بهذا الأمر: docker compose run --rm tests')

    def _run_tour(self, name, user=None):
        """يعيد الطلبات التي تم بيعها فعلًا."""
        self.start_tour('/pos/ui/%s' % self.config.id, name, login=(user or self.cashier).login, timeout=180)
        return self.config.current_session_id.order_ids.filtered(lambda order: order.state != 'draft')

    def _lines(self, order):
        return [(line.product_id, line.qty, line.price_unit) for line in order.lines]

    def test_customer_price(self):
        order = self._run_tour('wholesale_customer_price')
        self.assertEqual(self._lines(order), [(self.product, 1, 80), (self.sugar, 12, 40)])

    def test_customer_price_with_preset_pricelist(self):
        """نوع الطلب "توصيل" وله قائمة أسعار خاصة: أودو لا يعيد التسعير عند تغيير العميل."""
        pricelist = self.env['product.pricelist'].create({'name': 'أسعار التوصيل'})
        preset = self.env['pos.preset'].create({'name': 'توصيل', 'pricelist_id': pricelist.id})
        self.config.write({
            'use_presets': True, 'default_preset_id': preset.id, 'available_preset_ids': [Command.set(preset.ids)]})
        order = self._run_tour('wholesale_customer_price')
        self.assertEqual(self._lines(order), [(self.product, 1, 80), (self.sugar, 12, 40)])

    def test_typed_price(self):
        order = self._run_tour('wholesale_typed_price')
        self.assertEqual(self._lines(order), [(self.product, 1, 85), (self.sugar, 1, 45)])

    def test_cashier_below_cost(self):
        order = self._run_tour('wholesale_cashier_below_cost')
        self.assertEqual(self._lines(order), [(self.product, 1, 75)])
        self.assertFalse(self._notes(order))

    def test_manager_approval(self):
        self.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})
        order = self._run_tour('wholesale_manager_approval', self.pos_manager)
        self.assertEqual(order.amount_total, 15)                       # 2 × 60 - 55 - 50
        # ما رآه المدير في الشاشة هو ما سجّله السيرفر.
        for problem in ('أقل من التكلفة: زيت 1 لتر', 'سعر بيعها للعميل: سكر 1 كيلو', 'موافقة المدير: توصيل'):
            self.assertIn(problem, self._notes(order).body)

    def test_cashier_edit_payment(self):
        self.assertEqual(self._run_tour('wholesale_cashier_edit_payment').amount_total, 100)

    def test_cashier_credit_limit(self):
        """الحد 500. بيع آجل بـ 400 يتم، وبعده بـ 160 يُمنع."""
        self.wholesale.credit_limit = 500
        order = self._run_tour('wholesale_cashier_credit_limit')
        self.assertEqual(order.payment_ids.mapped(lambda payment: (payment.payment_method_id, payment.amount)),
                         [(self.on_account, 400)])
        self.assertEqual(self._total_due(), 400)

    def test_cashier_fast_payment(self):
        """الدفع بضغطة واحدة: الدفعة التي مُنعت لا تبقى على الطلب."""
        self.config.write({'use_fast_payment': True, 'fast_payment_method_ids': [Command.set(self.cash.ids)]})
        order = self._run_tour('wholesale_cashier_fast_payment')
        self.assertEqual(order.payment_ids.mapped('amount'), [75])

    def test_cashier_quotation_below_cost(self):
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self._order(self.wholesale, qty=10, price_unit=60)
        self.assertFalse(self._run_tour('wholesale_cashier_quotation_below_cost'))

    def test_cashier_deposit_over_limit(self):
        """عربون 10% على عرض سعر بـ 800: الباقي يصبح دينًا فوق الحد (500)."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.wholesale.credit_limit = 500
        self._order(self.wholesale, qty=10)
        self.assertFalse(self._run_tour('wholesale_cashier_deposit_over_limit'))
