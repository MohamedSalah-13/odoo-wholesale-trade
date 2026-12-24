from odoo import api, fields, models
from odoo.fields import Domain
from odoo.tools.misc import formatLang

PRICE_TIERS = [
    ('retail', 'قطاعي'),
    ('half_wholesale', 'نص جملة'),
    ('wholesale', 'جملة'),
]


class ResPartner(models.Model):
    _inherit = 'res.partner'

    price_tier = fields.Selection(PRICE_TIERS, 'نوع العميل', default='retail', required=True)

    @api.model
    def _commercial_fields(self):
        """الفروع وجهات الاتصال التابعة لشركة تأخذ نوع الشركة نفسها."""
        return super()._commercial_fields() + ['price_tier']

    def _compute_credit_to_invoice(self):
        """ما على العميل ولم يصل للحسابات بعد. أودو يحسبه خطأ لو رجعت بضاعة أو صدرت فاتورة عربون
        أو مر الطلب على الكاشير، فنستبدل ما حسبه بالدين الحقيقي لكل طلب.
        """
        super()._compute_credit_to_invoice()
        company = self.env.company
        partners = self.commercial_partner_id & self
        if not partners or not company.account_use_credit_limit:
            return
        partners.credit_to_invoice = 0
        # sudo: الدين واحد لكل من يقرؤه، حتى لو لا يرى كل أوامر البيع.
        for order in self.env['sale.order'].sudo().search(Domain.AND([
            [('company_id', '=', company.id), ('state', '=', 'sale'), ('invoicing_closed', '=', False),
             ('partner_invoice_id.commercial_partner_id', 'in', partners.ids)],
            self._get_open_orders_domain(),
        ])):
            customer = order.partner_invoice_id.commercial_partner_id.with_env(self.env)
            customer.credit_to_invoice += order.currency_id._convert(
                order._get_open_debt(), company.currency_id, company, fields.Date.context_today(self))

    @api.model
    def _get_open_orders_domain(self):
        """الأوامر التي قد يبقى منها دين. الباقي انتهى، فلا نقرأ تاريخ العميل كله في كل مرة."""
        return ['|', '|', ('invoice_status', '!=', 'invoiced'),
                # أودو يعتبر المسودة فاتورة، وهي لم تصل للحسابات.
                ('order_line.invoice_lines.parent_state', '=', 'draft'),
                ('order_line', 'any', ['|', ('untaxed_amount_to_invoice', '>', 0), ('invoice_status', '=', 'no')])]

    def _get_credit_limit_problem(self, company, amount, already_checked=0.0):
        """يعيد نص المشكلة لو بيع بقيمة amount سيتجاوز حد الائتمان، وإلا False.
        قاعدة واحدة تستخدمها المبيعات والكاشير.
        """
        self.ensure_one()
        # sudo: البائع لا يملك صلاحية قراءة حقول الحسابات، والنتيجة تظهر له كرسالة فقط.
        customer = self.commercial_partner_id.with_company(company).sudo()
        if not company.account_use_credit_limit or not customer.credit_limit:
            return False
        customer.invalidate_recordset(['credit', 'credit_to_invoice'])
        # credit: فواتير لم تُدفع. credit_to_invoice: بيع مؤكد لم تصدر فاتورته بعد.
        due = customer.credit + customer.credit_to_invoice + already_checked
        if company.currency_id.compare_amounts(due + amount, customer.credit_limit) <= 0:
            return False

        def money(value):
            return formatLang(self.env, value, currency_obj=company.currency_id)

        return 'العميل %s تجاوز حد الائتمان %s: عليه الآن %s، وقيمة هذا الطلب %s' % (
            customer.name, money(customer.credit_limit), money(due), money(amount))

    def action_open_customer_statement(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'كشف حساب عميل',
            'res_model': 'wholesale.customer.statement',
            'view_mode': 'form',
            'target': 'new',
            'context': {'default_partner_id': self.commercial_partner_id.id},
        }
