from collections import defaultdict

from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from .res_partner import PRICE_TIERS


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # نحفظ النوع على الطلب نفسه: لو تغيّر نوع العميل لاحقًا لا تتغير أسعار الطلبات القديمة.
    price_tier = fields.Selection(
        PRICE_TIERS, 'نوع السعر',
        compute='_compute_price_tier', store=True, readonly=False, precompute=True,
    )

    @api.depends('partner_id')
    def _compute_price_tier(self):
        for order in self:
            order.price_tier = order.partner_id.commercial_partner_id.price_tier or 'retail'

    def action_confirm(self):
        self._check_wholesale_rules()
        return super().action_confirm()

    def _check_wholesale_rules(self):
        """يمنع البائع، ويسمح للمدير مع تسجيل ملاحظة في سجل الطلب."""
        is_manager = self.env.user.has_group('sales_team.group_sale_manager')
        # عند تأكيد عدة طلبات معًا لنفس العميل نجمعها، حتى لا يمر كل طلب وحده تحت الحد.
        already_checked = defaultdict(float)
        for order in self:
            customer = order.partner_invoice_id.commercial_partner_id
            problems = [
                problem for problem in (
                    order._get_below_cost_problem(),
                    order._get_credit_limit_problem(already_checked[customer]),
                ) if problem
            ]
            already_checked[customer] += order._get_total_in_company_currency()
            if not problems:
                continue
            if is_manager:
                order.message_post(
                    body=Markup('<br/>').join(['تم التأكيد بصلاحية المدير رغم التالي:', *problems]))
            elif self.env.user._is_internal():
                raise UserError('\n'.join([
                    'لا يمكن تأكيد الطلب %s:' % order.name, *problems, 'اطلب من مدير المبيعات تأكيده.']))
            else:
                # العميل نفسه يؤكد من البوابة: لا نكشف له التكلفة أو تفاصيل الائتمان.
                raise UserError('لا يمكن تأكيد الطلب الآن. برجاء التواصل مع مندوب المبيعات.')

    def _get_below_cost_problem(self):
        lines = self.order_line.filtered(lambda line: line._is_below_cost())
        return lines and 'أصناف سعرها أقل من التكلفة: %s' % '، '.join(lines.product_id.mapped('display_name'))

    def _get_credit_limit_problem(self, already_checked=0.0):
        self.ensure_one()
        return self.partner_invoice_id._get_credit_limit_problem(
            self.company_id, self._get_total_in_company_currency(), already_checked)

    def _get_total_in_company_currency(self):
        self.ensure_one()
        return self.currency_id._convert(
            self.amount_total, self.company_id.currency_id, self.company_id,
            self.date_order or fields.Date.context_today(self))
