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
            # _message_log وليس message_post: الثانية ترفض المستخدم الذي ليس له بريد، فيضيع البيع.
            self._message_log(body=Markup('<br/>').join(['تم البيع من الكاشير رغم التالي:', *problems]))
        return result

    def _get_wholesale_problems(self):
        self.ensure_one()
        company, today = self.company_id, fields.Date.context_today(self)

        def to_company_currency(amount):
            return self.currency_id._convert(amount, company.currency_id, company, today)

        problems = []

        def is_combo(line):
            return line.combo_parent_id or line.combo_line_ids

        def is_below_cost(line):
            cost = line.product_id.with_company(company).sudo().standard_price
            return (
                line.qty > 0 and cost and not is_combo(line) and not line.sale_order_line_id
                and company.currency_id.compare_amounts(
                    to_company_currency(line.price_subtotal / line.qty), cost) < 0)

        below_cost = self.lines.filtered(is_below_cost)
        if below_cost:
            problems.append('أصناف سعرها أقل من التكلفة: %s' % '، '.join(
                below_cost.product_id.mapped('display_name')))
        sale_orders_problem = self.lines.sale_order_origin_id._get_pos_below_cost_problem([
            (line.sale_order_line_id.id, line.qty, line.price_subtotal)
            for line in self.lines if line.sale_order_line_id and not is_combo(line)])
        if sale_orders_problem:
            problems.append(sale_orders_problem)

        on_account = sum(self.payment_ids.filtered(
            lambda payment: payment.payment_method_id.type == 'pay_later').mapped('amount'))
        # بضاعة رجعت ليست دينًا جديدًا. أما العربون الذي رُدّ فيعود على العميل.
        settled = [
            (line.sale_order_origin_id.id, line.sale_order_line_id.id, line.qty, line.price_subtotal_incl)
            for line in self.lines if line.sale_order_origin_id
            and (not line.refunded_orderline_id or line.refunded_orderline_id.sudo().sale_order_line_id.is_downpayment)]
        if on_account > 0 or settled:
            credit_problem = self.partner_id._get_pos_credit_problem(on_account, self.config_id.id, settled)
            if credit_problem:
                problems.append(credit_problem)
        return problems
