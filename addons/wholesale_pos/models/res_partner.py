from collections import defaultdict

from odoo import api, fields, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    @api.model
    def _load_pos_data_fields(self, config_id):
        return super()._load_pos_data_fields(config_id) + ['price_tier']

    def _compute_credit_to_invoice(self):
        """البيع الآجل من الكاشير لا يصل للحسابات إلا عند إغلاق الوردية.
        نضيفه هنا فورًا، حتى لا يشتري العميل بالآجل طوال اليوم دون أن يظهر عليه شيء.
        """
        super()._compute_credit_to_invoice()
        company = self.env.company
        customers = self.commercial_partner_id & self
        if not customers or not company.account_use_credit_limit:
            return
        # sudo: بائع المبيعات والمحاسب قد لا يملكان صلاحية قراءة طلبات الكاشير.
        payments = self.env['pos.payment'].sudo().search([
            ('payment_method_id.journal_id', '=', False),  # طريقة الدفع "حساب العميل"
            ('pos_order_id.company_id', '=', company.id),
            ('pos_order_id.partner_id.commercial_partner_id', 'in', customers.ids),
            ('pos_order_id.state', '=', 'paid'),           # تصبح done عند إغلاق الوردية
            ('pos_order_id.account_move', '=', False),     # ما صدرت له فاتورة محسوب بالفعل
        ])
        on_account = defaultdict(float)
        for payment in payments:
            customer = payment.pos_order_id.partner_id.commercial_partner_id
            on_account[customer.id] += payment.currency_id._convert(
                payment.amount, company.currency_id, company, fields.Date.context_today(self))
        for customer in customers:
            customer.credit_to_invoice += on_account[customer.id]

    def get_pos_credit_problem(self, on_account, config_id, settled=(), order_uuid=False):
        """تستدعيها شاشة الكاشير قبل الدفع. تعيد نص المشكلة أو False.

        on_account: المدفوع على حساب العميل.
        settled: أزواج (رقم أمر البيع، قيمة سطوره في طلب الكاشير) لو الكاشير يحصّل أوامر بيع.
        """
        self.ensure_one()
        self.check_access('read')
        config = self.env['pos.config'].browse(config_id)
        company, today = config.company_id, fields.Date.context_today(self)

        def to_company_currency(amount):
            return config.currency_id._convert(amount, company.currency_id, company, today)

        settled = dict(settled)
        # sudo: الكاشير لا يرى أوامر بيع زملائه، والنتيجة رسالة فقط.
        sale_orders = self.env['sale.order'].sudo().browse(settled).exists().filtered(
            lambda order: order.company_id == company
            and order.partner_invoice_id.commercial_partner_id == self.commercial_partner_id)
        new_debt = to_company_currency(on_account)
        for order in sale_orders:
            paid_now = to_company_currency(settled[order.id])
            if order.state == 'sale':
                # قيمته محسوبة على العميل بالفعل، فلا نحسبها مرتين. وما حُفظ من سطور الطلب
                # الحالي خصمه أودو من قبل.
                saved = order.pos_order_line_ids.filtered(lambda line: line.order_id.uuid == order_uuid)
                new_debt -= paid_now - to_company_currency(sum(saved.mapped('price_subtotal_incl')))
            elif order.state in ('draft', 'sent'):
                # سيتأكد عند الدفع، والباقي منه يصبح دينًا.
                new_debt += max(order._get_total_in_company_currency() - paid_now, 0)
        if company.currency_id.compare_amounts(new_debt, 0) <= 0:
            return False
        return self._get_credit_limit_problem(company, new_debt)
