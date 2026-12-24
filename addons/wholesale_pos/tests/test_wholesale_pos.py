from odoo.exceptions import AccessError, UserError
from odoo.fields import Command
from odoo.tests import new_test_user, tagged

from .common import WholesalePosCommon


@tagged('post_install', '-at_install')
class TestWholesalePos(WholesalePosCommon):

    def test_prices_are_sent_to_the_screen(self):
        product = self._screen_data(self.product.product_tmpl_id)
        self.assertEqual((product['half_wholesale_price'], product['wholesale_price']), (90, 80))
        self.assertEqual(self._screen_data(self.wholesale)['price_tier'], 'wholesale')

    def test_on_account_counts_before_and_after_closing(self):
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account)       # 800 آجل
        self._sell(self.wholesale, 5, self.cash)              # نقدي، لا يُحسب على العميل
        self.assertEqual(self._total_due(), 800)
        self.assertFalse(self._problem(200))
        self.assertIn('حد الائتمان', self._problem(201))
        self._close_session()
        self.assertEqual(self._total_due(), 800, 'إغلاق الوردية لا يجب أن يضاعف الدين أو يخفيه')

    def test_invoiced_on_account_is_counted_once(self):
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account, invoice=True)
        self.assertEqual(self._total_due(), 800)
        self._close_session()
        self.assertEqual(self._total_due(), 800)

    def test_employee_of_a_company_buys_on_account(self):
        """موظف الشركة يشتري على حسابها: الدين على الشركة، قبل إغلاق الوردية وبعدها."""
        employee = self.env['res.partner'].create({'name': 'موظف', 'parent_id': self.wholesale.id})
        self._sell(employee, 10, self.on_account)
        self.assertEqual(self._total_due(), 800)
        self._close_session()
        self.assertEqual(self._total_due(), 800)

    def test_cashier_without_email_sells_on_account(self):
        """أودو 20 يختار "فاتورة" وحده مع "حساب العميل"."""
        self.cashier.email = False
        pos_order = self._sell(self.wholesale, 10, self.on_account, invoice=True)
        self.assertEqual(pos_order.account_move.amount_residual, 800)
        self.assertEqual(self._total_due(), 800)

    def test_payment_changed_after_the_sale(self):
        """دفع 800 نقدًا، ثم غيّرها الكاشير إلى "حساب العميل". الحد 1000، والطلب لا يُحسب مع نفسه."""
        self.wholesale.credit_limit = 1000
        pos_order = self._sell(self.wholesale, 10, self.cash)
        self.assertFalse(self._problem(800, pos_order=pos_order))
        self._change_payment(pos_order, (self.on_account, 800))
        self.assertEqual(self._total_due(), 800)
        self.assertFalse(self._notes(pos_order))
        self.assertFalse(self._problem(800, pos_order=pos_order))
        self.wholesale.credit_limit = 500
        self.assertFalse(self._problem(400, pos_order=pos_order))
        self.assertIn('800', self._problem(800, pos_order=pos_order))
        self._change_payment(pos_order, (self.cash, 200), (self.on_account, 600))
        self.assertIn('حد الائتمان', self._notes(pos_order).body)
        self.assertEqual(self._total_due(), 600)

    def test_payment_changed_for_an_approved_loss(self):
        """أمر بيع وافق المدير على خسارته، ثم غيّر الكاشير طريقة دفعه: الموافقة ما زالت قائمة."""
        order = self._order(self.wholesale, qty=10, price_unit=60)
        order.with_user(self.manager).action_confirm()
        pos_order = self._sell(self.wholesale, 10, self.cash, price=60, sale_order=order)
        self._change_payment(pos_order, (self.on_account, 600))
        self.assertFalse(self._notes(pos_order))
        self.assertFalse(self._below_cost(order, (order.order_line.id, 10, 600), pos_order=pos_order))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (order.order_line.id, 10, 600)))

    def test_payment_changed_for_a_collected_order(self):
        """أمر بيع حُصّل نقدًا، ثم غيّرها الكاشير إلى "حساب العميل": الدين رجع، والحد 500 يُفحص من جديد."""
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        pos_order = self._sell(self.wholesale, 10, self.cash, sale_order=order)
        self.assertEqual((order.state, self._total_due()), ('sale', 0))
        self.assertFalse(self._notes(pos_order))
        self.assertFalse(self._problem(0, order, qty=10, paid=800, pos_order=pos_order))
        self.assertFalse(self._problem(500, order, qty=10, paid=800, pos_order=pos_order))
        self.assertIn('800', self._problem(800, order, qty=10, paid=800, pos_order=pos_order))
        self._change_payment(pos_order, (self.on_account, 800))
        self.assertEqual(self._total_due(), 800)
        self.assertIn('حد الائتمان', self._notes(pos_order).body)

    def test_payment_changed_after_a_return(self):
        """باع 5 من 10 ورجعت، ثم باعها مرة أخرى، وكله نقدًا. في كل خطوة عليه الباقي فقط (400).
        لو تغيّر دفع بيعة منهما إلى "حساب العميل" يصبح عليه 800.
        """
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        first = self._sell(self.wholesale, 5, self.cash, sale_order=order)
        self._sell(self.wholesale, -5, self.cash, refund_of=first)

        def check(sale):
            self.assertEqual(self._total_due(), 400)
            self.wholesale.credit_limit = 799
            self.assertIn('حد الائتمان', self._problem(400, order, qty=5, paid=400, pos_order=sale))
            self.wholesale.credit_limit = 800
            self.assertFalse(self._problem(400, order, qty=5, paid=400, pos_order=sale))

        check(first)
        again = self._sell(self.wholesale, 5, self.cash, sale_order=order)
        check(first)
        check(again)
        self._change_payment(again, (self.on_account, 400))
        self.assertFalse(self._notes(again))
        self.assertEqual(self._total_due(), 800)

    def test_order_line_without_a_product(self):
        """أودو 20 يسمح بسطر بلا صنف مثل "مصاريف نقل": ليس له تكلفة، ويُحصَّل مع الطلب."""
        order = self._order(self.wholesale, qty=10)
        order.order_line = [Command.create({
            'name': 'مصاريف نقل', 'product_uom_qty': 1, 'price_unit': 50, 'tax_ids': False})]
        order.action_confirm()
        oil, transport = order.order_line
        self.assertFalse(transport.product_id)
        self.assertEqual(self._total_due(), 850)
        self.assertFalse(self._below_cost(order, (oil.id, 10, 800), (transport.id, 1, 50)))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (oil.id, 10, 500), (transport.id, 1, 50)))
        pos_order = self._sell_lines(self.wholesale, self.cash, [
            (self.product, 10, 80, oil), (self.config.default_product_id, 1, 50, transport)], order)
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._total_due(), 0)

    def test_caller_cannot_hide_a_debt(self):
        """استبعاد طلب من الدين للكود الداخلي فقط، ولا يعمل لو أرسله البائع عبر الـ API."""
        self.wholesale.credit_limit = 1000
        pos_order = self._sell(self.wholesale, 10, self.on_account)
        order = self._order(self.wholesale, qty=3)
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            order.with_context(wholesale_ignored_pos_order=pos_order.id).action_confirm()

    def test_checkout_needs_its_own_account(self):
        """لو حساب الكاشير هو حساب العملاء نفسه، لا ينقل أودو البيع الآجل إلى العميل."""
        self._close_session()
        self.config.default_partner_id.property_account_receivable_id = self.env.company.receivable_account_id
        with self.assertRaisesRegex(UserError, 'حساب مستقل'):
            self.config.open_ui()

    def test_pos_debt_blocks_sales_order(self):
        """العميل نفسه يشتري من الكاشير ومن المندوب: الحد واحد."""
        self.wholesale.credit_limit = 1000
        self._sell(self.wholesale, 10, self.on_account)
        with self.assertRaisesRegex(UserError, 'حد الائتمان'):
            self._order(self.wholesale, qty=3).action_confirm()

    def test_confirmed_sale_order_is_not_counted_twice(self):
        """أمر بيع مؤكد حصّله الكاشير بالآجل: الدين نفسه، لم يزد."""
        self.wholesale.credit_limit = 1000
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self.assertEqual(self._total_due(), 800)
        self.assertFalse(self._problem(800, order, 10, 800))
        self.assertIn('حد الائتمان', self._problem(1010, order, 10, 800))
        pos_order = self._sell(self.wholesale, 10, self.on_account, sale_order=order)
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._total_due(), 800)

    def test_quotation_paid_in_cash_is_never_refused(self):
        # أودو نفسه يشترط صلاحية المبيعات على الكاشير الذي يحصّل عروض الأسعار.
        self.cashier.group_ids += self.env.ref('sales_team.group_sale_salesman_all_leads')
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        pos_order = self._sell(self.wholesale, 10, self.cash, sale_order=order)
        self.assertEqual(order.state, 'sale')
        self.assertFalse(self._notes(pos_order))
        self.assertEqual(self._total_due(), 0)

    def test_deposit_leaves_the_rest_as_debt(self):
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        self.assertIn('700', self._problem(0, order, paid=100))
        self.assertFalse(self._problem(0, order, paid=300))

    def test_salesman_cannot_fake_the_paid_mark(self):
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10).with_user(self.salesman)
        for fake in (True, 1, 'PAID_IN_POS'):
            with self.assertRaisesRegex(UserError, 'حد الائتمان'):
                order.with_context(wholesale_paid_in_pos=fake).action_confirm()

    def test_approved_exceptions_are_logged(self):
        self.cashier.email = False                            # كاشير بلا بريد: البيع لا يتوقف
        self.wholesale.credit_limit = 1000
        self.assertFalse(self._notes(self._sell(self.wholesale, 10, self.on_account)))
        over_limit = self._notes(self._sell(self.wholesale, 10, self.on_account))
        self.assertIn('حد الائتمان', over_limit.body)
        below_cost = self._notes(self._sell(self.wholesale, 1, self.cash, price=60))
        self.assertIn('أقل من التكلفة', below_cost.body)

    def test_quotation_below_cost_is_not_confirmed_by_a_deposit(self):
        """عرض سعر بـ 60 (التكلفة 70)، والكاشير أخذ عليه عربونًا: العرض كله يتأكد بعد الدفع."""
        order = self._order(self.wholesale, qty=10, price_unit=60)
        self.assertEqual('أصناف سعرها أقل من التكلفة: زيت 1 لتر', self._below_cost(order))
        self.assertIn('أقل من التكلفة', self._notes(self._pos_deposit(order, 100)).body)
        self.assertEqual(order.state, 'sale')
        fine = self._order(self.wholesale, qty=10)
        self.assertFalse(self._below_cost(fine))
        self.assertFalse(self._notes(self._pos_deposit(fine, 100)))

    def test_quotation_with_a_discount_on_the_whole_order(self):
        """خصم الطلب سطر مستقل: 15% = 68 للقطعة، أقل من التكلفة. و2% = 78.40."""
        for percent, is_loss in ((0.15, True), (0.02, False)):
            with self.subTest(percent=percent):
                order = self._order(self.wholesale, qty=10)
                self.env['sale.order.discount'].create({
                    'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': percent,
                }).action_apply_discount()
                goods, discount = order.order_line.sorted('price_unit', reverse=True)
                problem = self._below_cost(order, (goods.id, 10, 800), (discount.id, 1, discount.price_subtotal))
                self.assertEqual(bool(problem), is_loss)
                pos_order = self._sell_lines(self.wholesale, self.cash, [
                    (goods.product_id, 10, 80, goods),
                    (discount.product_id, 1, discount.price_unit, discount)], order)
                self.assertEqual(bool(self._notes(pos_order)), is_loss)
                self.assertEqual(order.state, 'sale')
                self.assertEqual(self._total_due(), 0)

    def test_cashier_cannot_go_below_the_approved_price(self):
        """مدير المبيعات وافق على 60 (التكلفة 70). الكاشير يبيع بـ 60، ولا ينزل عنها."""
        for uom, qty, order_price in ((self.unit, 12, 60), (self.dozen, 1, 720)):
            with self.subTest(uom=uom.name):
                order = self._order(self.wholesale, qty=qty, product_uom_id=uom.id, price_unit=order_price)
                order.with_user(self.manager).action_confirm()
                line = order.order_line
                self.assertFalse(self._below_cost(order, (line.id, 12, 720)))
                self.assertIn('أقل من التكلفة', self._below_cost(order, (line.id, 12, 708)))      # 59
        self.assertFalse(self._notes(self._sell(self.wholesale, 6, self.cash, price=60, sale_order=order)))
        self.assertIn('أقل من التكلفة', self._notes(
            self._sell(self.wholesale, 6, self.cash, price=59, sale_order=order)).body)

    def test_approved_loss_is_for_the_approved_quantity(self):
        """المدير وافق على بيع 10 قطع بخسارة. القطعة رقم 11 لم يوافق عليها أحد."""
        order = self._order(self.wholesale, qty=10, price_unit=60)
        order.with_user(self.manager).action_confirm()
        line = order.order_line.id
        self.assertFalse(self._below_cost(order, (line, 10, 600)))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (line, 11, 660)))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (line, 10, 600), (line, 1, 60)))
        sale = self._sell(self.wholesale, 4, self.cash, price=60, sale_order=order)
        self.assertFalse(self._below_cost(order, (line, 6, 360)))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (line, 7, 420)))
        # الأربعة رجعت وبيعت من جديد: لا تأخذ من الستة الباقية.
        self._sell(self.wholesale, -4, self.cash, price=60, refund_of=sale)
        self._sell(self.wholesale, 4, self.cash, price=60, sale_order=order)
        self.assertFalse(self._below_cost(order, (line, 6, 360)))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (line, 7, 420)))

    def test_lower_price_on_top_of_the_order_discount(self):
        """10 قطع بـ 100 وخصم 200 على الطلب كله = 80 للقطعة. نزّل الكاشير السعر إلى 85: الصافي 65."""
        order = self._order(self.wholesale, qty=10, price_unit=100)
        self.env['sale.order.discount'].create({
            'sale_order_id': order.id, 'discount_type': 'so_discount', 'discount_percentage': 0.2,
        }).action_apply_discount()
        goods, discount = order.order_line.sorted('price_unit', reverse=True)
        for state in ('draft', 'sale'):
            with self.subTest(state=state):
                if state == 'sale':
                    order.action_confirm()
                self.assertFalse(self._below_cost(order, (goods.id, 10, 900), (discount.id, 1, -200)))       # 70
                self.assertFalse(self._below_cost(order, (goods.id, 10, 850)))              # بدون سطر الخصم: 85
                self.assertIn('أقل من التكلفة', self._below_cost(order, (goods.id, 10, 850), (discount.id, 1, -200)))

    def test_every_loss_is_shown(self):
        """الزيت خاسر في عرض السعر، والسكر نزّله الكاشير: المدير يجب أن يرى الاثنين."""
        sugar = self._product('سكر')
        order = self._order(self.wholesale, qty=10, price_unit=60)
        order.order_line = [Command.create({'product_id': sugar.id, 'product_uom_qty': 10})]
        oil_line, sugar_line = order.order_line
        problem = self._below_cost(order, (oil_line.id, 10, 600), (sugar_line.id, 10, 500))
        self.assertEqual(problem, 'أصناف سعرها أقل من التكلفة: زيت 1 لتر، سكر')

    def test_portal_customer_cannot_discover_the_cost(self):
        order = self._order(self.wholesale, qty=10)
        customer = new_test_user(self.env, login='trade_portal', groups='base.group_portal')
        customer.partner_id.parent_id = self.wholesale
        order.message_subscribe(customer.partner_id.ids)
        order.action_confirm()
        self.assertTrue(order.with_user(customer).name)
        with self.assertRaises(AccessError):
            order.with_user(customer).get_pos_below_cost_problem([(order.order_line.id, 1, 75)])
        with self.assertRaises(AccessError):
            self.wholesale.with_user(customer).get_pos_credit_problem(1, self.config.id)

    def test_quotation_is_checked_on_its_own_customer(self):
        """عرض سعر 800 لعميل حده 500. الكاشير أخذ عربونًا ثم حذف العميل أو اختار غيره: الدين على صاحب العرض."""
        self.wholesale.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        for partner in (self.retail, self.env['res.partner']):
            self.assertIn('عميل جملة', self._problem(0, order, paid=100, partner=partner))
            self.assertFalse(self._problem(0, order, paid=300, partner=partner))
        self.assertIn('عميل جملة', self._notes(self._pos_deposit(order, 100, partner=self.retail)).body)
        self.assertEqual(self._total_due(), 700)

    def test_order_of_another_customer_on_account(self):
        """أمر بيع لعميل الجملة، وأخذه عميل آخر على حسابه: دين جديد كامل على من أخذه."""
        self.retail.credit_limit = 500
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self.assertIn('عميل قطاعي', self._problem(800, order, 10, 800, partner=self.retail))
        self.assertFalse(self._problem(800, order, 10, 800))

    def test_confirmed_order_sold_below_cost(self):
        """الأمر مؤكد بـ 80، والكاشير نزّل السعر إلى 65: لم يوافق أحد على ذلك."""
        order = self._order(self.wholesale, qty=10)
        order.action_confirm()
        self.assertFalse(self._below_cost(order, (order.order_line.id, 10, 700)))
        self.assertIn('أقل من التكلفة', self._below_cost(order, (order.order_line.id, 10, 650)))

    def test_cost_after_a_purchase_reaches_the_checkout(self):
        self._buy(10, 90)
        self.assertEqual(self._screen_data(self.product)['standard_price'], 90)
        self.assertIn('أقل من التكلفة', self._notes(self._sell(self.wholesale, 1, self.cash)).body)

    def test_statement_shows_pos_sales(self):
        self._sell(self.wholesale, 10, self.on_account)
        self._close_session()
        statement = self.env['wholesale.customer.statement'].with_user(self.manager).create(
            {'partner_id': self.wholesale.id})._get_statement()
        self.assertEqual([row['label'] for row in statement['rows']], ['بيع آجل من الكاشير'])
        self.assertEqual(statement['closing'], 800)

    def test_statement_shows_returns_and_payments(self):
        """مرتجع على الحساب، وفاتورة من الكاشير دُفعت نقدًا."""
        pos_order = self._sell(self.wholesale, 10, self.on_account)
        self._sell(self.wholesale, -2, self.on_account, refund_of=pos_order)
        self._sell(self.wholesale, 1, self.cash, invoice=True)
        self._close_session()
        statement = self.env['wholesale.customer.statement'].with_user(self.manager).create(
            {'partner_id': self.wholesale.id})._get_statement()
        self.assertEqual({row['label'] for row in statement['rows']},
                         {'بيع آجل من الكاشير', 'مرتجع من الكاشير', 'فاتورة مبيعات', 'سداد من الكاشير'})
        self.assertEqual(statement['closing'], 640)

    def test_statement_follows_the_order_of_the_day(self):
        """مرتجع في نفس يوم الفاتورة يظهر بعدها، ولا يبدأ الكشف برصيد سالب."""
        pos_order = self._sell(self.wholesale, 10, self.on_account, invoice=True)
        self._sell(self.wholesale, -2, self.on_account, refund_of=pos_order, invoice=True)
        statement = self.env['wholesale.customer.statement'].with_user(self.manager).create(
            {'partner_id': self.wholesale.id})._get_statement()
        self.assertEqual([row['balance'] for row in statement['rows']], [800, 640])
