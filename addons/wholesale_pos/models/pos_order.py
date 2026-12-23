from collections import defaultdict

from markupsafe import Markup

from odoo import api, fields, models

from .sale_order import PAID_IN_POS


class PosOrder(models.Model):
    _inherit = 'pos.order'

    @api.model
    def sync_from_ui(self, orders):
        return super(PosOrder, self.with_context(wholesale_paid_in_pos=PAID_IN_POS)).sync_from_ui(orders)

    def action_pos_order_paid(self):
        return super(PosOrder, self.with_context(wholesale_paid_in_pos=PAID_IN_POS)).action_pos_order_paid()

    def _process_saved_order(self, draft):
        """المنع نفسه يحدث في شاشة الكاشير. هنا نسجل ما وافق عليه المدير، ليبقى له أثر.
        لا نرفض الطلب هنا: البضاعة خرجت والعميل دفع، ورفض الحفظ يضيّع البيع من الدفاتر.
        """
        problems = [] if draft else self._get_wholesale_problems()
        result = super()._process_saved_order(draft)
        if problems:
            self.message_post(body=Markup('<br/>').join(['تم البيع من الكاشير رغم التالي:', *problems]))
        return result

    def _get_wholesale_problems(self):
        self.ensure_one()
        company, today = self.company_id, fields.Date.context_today(self)

        def to_company_currency(amount):
            return self.currency_id._convert(amount, company.currency_id, company, today)

        problems = []
        below_cost = self.lines.filtered(
            lambda line: line.qty > 0
            and not line.combo_parent_id and not line.combo_line_ids
            and line.sale_order_origin_id.sudo().state != 'sale'  # سعره وافق عليه مدير المبيعات
            and company.currency_id.compare_amounts(
                to_company_currency(line.price_subtotal / line.qty),
                line.product_id.with_company(company).sudo().standard_price) < 0)
        if below_cost:
            problems.append('أصناف سعرها أقل من التكلفة: %s' % '، '.join(
                below_cost.product_id.mapped('display_name')))

        on_account = sum(self.payment_ids.filtered(
            lambda payment: payment.payment_method_id.type == 'pay_later').mapped('amount'))
        settled = defaultdict(float)
        for line in self.lines.filtered('sale_order_origin_id'):
            settled[line.sale_order_origin_id.id] += line.price_subtotal_incl
        if self.partner_id and (on_account > 0 or settled):
            credit_problem = self.partner_id.get_pos_credit_problem(
                on_account, self.config_id.id, settled.items(), self.uuid)
            if credit_problem:
                problems.append(credit_problem)
        return problems
