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
                # _message_log: ملاحظة داخلية فقط، بلا رسائل للمتابعين.
                order._message_log(
                    body=Markup('<br/>').join(['تم التأكيد بصلاحية المدير رغم التالي:', *problems]))
            elif self.env.user._is_internal():
                raise UserError('\n'.join([
                    'لا يمكن تأكيد الطلب %s:' % order.name, *problems, 'اطلب من مدير المبيعات تأكيده.']))
            else:
                # العميل نفسه يؤكد من البوابة: لا نكشف له التكلفة أو تفاصيل الائتمان.
                raise UserError('لا يمكن تأكيد الطلب الآن. برجاء التواصل مع مندوب المبيعات.')

    def action_close_invoicing(self):
        """زر جديد في أودو 20 يُسقط ما لم يُفوتر من دين العميل، فنجعله للمدير فقط مثل زر إلغائه."""
        if not self.env.user.has_group('sales_team.group_sale_manager'):
            raise UserError('إغلاق الفواتير يُسقط باقي الطلب من دين العميل، فهو لمدير المبيعات فقط.')
        return super().action_close_invoicing()

    def _get_below_cost_problem(self):
        lines = self._get_below_cost_lines()
        return lines and 'أصناف سعرها أقل من التكلفة: %s' % '، '.join(lines.product_id.mapped('display_name'))

    def _get_below_cost_lines(self):
        self.ensure_one()
        share = self._get_discount_share()
        return self._get_goods_lines().filtered(lambda line: line._is_below_cost(share))

    def _get_goods_lines(self):
        return self.order_line.filtered(
            lambda line: not line.display_type and not line.is_downpayment and not line._is_order_discount())

    def _get_discount_share(self):
        """ما يبقى من السعر بعد الخصم على الطلب كله. مثال: خصم 2% = 0.98.
        أودو يكتب هذا الخصم في سطر مستقل بالسالب، فنوزعه على الأصناف قبل المقارنة بالتكلفة.
        """
        discounts = self.order_line.filtered(lambda line: line._is_order_discount())
        goods_total = sum(self._get_goods_lines().mapped('price_subtotal'))
        return 1 + sum(discounts.mapped('price_subtotal')) / goods_total if goods_total else 1

    def _get_credit_limit_problem(self, already_checked=0.0):
        self.ensure_one()
        return self.partner_invoice_id._get_credit_limit_problem(
            self.company_id, self._get_total_in_company_currency(), already_checked)

    def _get_open_debt(self):
        """ما على العميل من هذا الطلب ولم يصل للحسابات بعد."""
        self.ensure_one()
        return max(sum(line._get_open_amount() for line in self.order_line), 0.0)

    def _get_total_in_company_currency(self):
        self.ensure_one()
        return self.currency_id._convert(
            self.amount_total, self.company_id.currency_id, self.company_id,
            self.date_order or fields.Date.context_today(self))
