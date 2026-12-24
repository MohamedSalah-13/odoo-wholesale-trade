from odoo import fields
from odoo.fields import Command
from odoo.tests import TransactionCase, new_test_user

from ..report.customer_debt import AGES


class WholesaleCommon(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.company.account_use_credit_limit = True
        cls.salesman = new_test_user(cls.env, login='trade_salesman', groups='sales_team.group_sale_salesman')
        cls.manager = new_test_user(cls.env, login='trade_manager', groups='sales_team.group_sale_manager')
        # مستخدمو المحلات غالبًا بلا بريد إلكتروني، ولا يجب أن يوقف ذلك البيع.
        (cls.salesman | cls.manager).email = False
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.dozen = cls.env.ref('uom.product_uom_dozen')
        # التكلفة 70، القطاعي 100، نص الجملة 90، الجملة 80. بدون ضرائب لتسهيل الحساب.
        cls.product = cls._product('زيت 1 لتر')
        cls.retail, cls.half, cls.wholesale = cls.env['res.partner'].create([
            {'name': 'عميل قطاعي', 'price_tier': 'retail'},
            {'name': 'عميل نص جملة', 'price_tier': 'half_wholesale'},
            {'name': 'عميل جملة', 'price_tier': 'wholesale'},
        ])

    @classmethod
    def _product(cls, name, **vals):
        return cls.env['product.product'].create({
            'name': name, 'type': 'consu', 'is_storable': True,
            'list_price': 100, 'half_wholesale_price': 90, 'wholesale_price': 80, 'standard_price': 70,
            'taxes_id': [Command.clear()], 'supplier_taxes_id': [Command.clear()], **vals})

    @classmethod
    def _tax(cls, name, amount, kind='sale', included=False):
        """ضريبة نسبة مئوية لها حساب خاص، كضريبة القيمة المضافة.
        included: السعر المكتوب شامل الضريبة؟ None = حسب إعداد الشركة.
        """
        account = cls.env['account.account'].create({
            'name': name, 'code': 'T%05d' % cls.env['account.account'].search_count([]),
            'account_type': 'liability_current'})
        lines = [Command.create({'repartition_type': 'base'}),
                 Command.create({'repartition_type': 'tax', 'account_id': account.id})]
        return cls.env['account.tax'].create({
            'name': name, 'amount': amount, 'type_tax_use': kind,
            'price_include_override': included is not None and ('tax_included' if included else 'tax_excluded'),
            'invoice_repartition_line_ids': lines, 'refund_repartition_line_ids': lines})

    def _due(self, partner):
        """(فواتير لم تُدفع، بيع مؤكد لم يُفوتر) كما يحسبهما البرنامج لحد الائتمان.
        كل اختبار يسأل عن الدين يتأكد هنا أن شاشة ديون العملاء تعرض الرقم نفسه.
        """
        partner.invalidate_recordset()
        invoiced, uninvoiced = round(partner.credit, 2), round(partner.credit_to_invoice, 2)
        debt = self._debt(partner)
        if round(invoiced + uninvoiced, 2) > 0:
            self.assertEqual((debt.invoiced, debt.uninvoiced), (invoiced, uninvoiced))
            self.assertAlmostEqual(debt.total, invoiced + uninvoiced)
            self.assertAlmostEqual(sum(self._ages(debt).values()), invoiced, msg='أعمار الفواتير لا تساوي مجموعها')
        else:
            self.assertFalse(debt, 'عميل ليس عليه دين ظهر في شاشة الديون')
        return invoiced, uninvoiced

    def _debt(self, partner, user=None):
        """سطر العميل في شاشة ديون العملاء، محسوبًا من جديد."""
        self.env.invalidate_all()
        return self.env['wholesale.customer.debt'].with_user(user or self.manager).search(
            [('partner_id', '=', partner.id)])

    def _ages(self, debt):
        """{خانة العمر: المبلغ}"""
        return {age: debt[age] for age in AGES}

    def _order(self, partner, qty=1, user=None, **line_vals):
        return self.env['sale.order'].with_user(user or self.salesman).create({
            'partner_id': partner.id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_uom_qty': qty, **line_vals})],
        })

    def _buy(self, qty, price, uom=None, taxes=None, **line_vals):
        """أمر شراء مؤكد ومستلم في المخزن."""
        purchase = self.env['purchase.order'].create({
            'partner_id': self.env['res.partner'].create({'name': 'مورد'}).id,
            'order_line': [Command.create({
                'product_id': self.product.id, 'product_qty': qty, 'price_unit': price,
                'uom_id': (uom or self.unit).id, 'tax_ids': [Command.set(taxes.ids if taxes else [])],
                **line_vals})],
        })
        purchase.button_confirm()
        self._validate(purchase.picking_ids)
        return purchase

    def _supplier_bill(self, purchase, price=None):
        purchase.action_create_invoice()
        bill = purchase.invoice_ids
        bill.invoice_date = fields.Date.today()
        if price:
            bill.invoice_line_ids.price_unit = price
        bill.action_post()
        return bill

    def _validate(self, picking):
        for move in picking.move_ids:
            move.quantity = move.product_uom_qty
        picking.move_ids.picked = True
        picking.button_validate()
        self.assertEqual(picking.state, 'done')

    def _invoice(self, order):
        invoice = order.sudo()._create_invoices()
        invoice.action_post()
        return invoice

    def _refund(self, invoice, qty):
        refund = invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
        refund.invoice_line_ids.quantity = qty
        refund.action_post()

    def _deposit(self, order, percent):
        """فاتورة عربون بنسبة من الطلب، مرحّلة ولم تُدفع."""
        before = order.sudo().invoice_ids
        self.env['sale.advance.payment.inv'].with_context(
            active_model='sale.order', active_ids=order.ids).create({
                'advance_payment_method': 'percentage', 'amount': percent}).create_invoices()
        deposit = order.sudo().invoice_ids - before
        deposit.action_post()
        return deposit

    def _pay(self, invoice, amount=None):
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=invoice.ids).create({})
        if amount:
            wizard.amount = amount
        wizard.action_create_payments()
