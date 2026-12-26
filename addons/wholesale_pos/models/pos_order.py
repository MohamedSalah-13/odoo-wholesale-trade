from markupsafe import Markup

from odoo import api, models

from .sale_order import PAID_IN_POS, SOLD_STATES, IgnoredPosOrder

# مثل LOSS_PROBLEMS، لمرتجع من إيصال قديم. النص نفسه في payment_rules.js.
REFUND_PROBLEM = 'أصناف راجعة بأكثر مما دفعه العميل بعد خصم الإيصال: %s'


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
        self._log_wholesale_problems(problems)
        return result

    def process_saved_payments(self, order, existing_order):
        """الكاشير عدّل طريقة الدفع بعد التصديق، مثلًا من نقدي إلى حساب العميل."""
        return super().process_saved_payments(
            order, existing_order.with_context(wholesale_payments_edited=True))

    def _generate_order_invoice(self):
        # أول لحظة بعد حفظ المدفوعات المعدّلة، وقبل أن تدخل الفاتورة في رصيد العميل.
        if self.env.context.get('wholesale_payments_edited'):
            self._log_wholesale_problems(self._get_wholesale_problems())
        return super()._generate_order_invoice()

    def _log_wholesale_problems(self, problems):
        if problems:
            # _message_log: ملاحظة داخلية فقط، بلا رسائل للمتابعين.
            self._message_log(body=Markup('<br/>').join(['تم البيع من الكاشير رغم التالي:', *problems]))

    @api.model
    def _get_ignore_context(self, order_uuid):
        # sudo: الرقم فقط، ليُستبعد الطلب من الحساب.
        order = order_uuid and self.sudo().search([('uuid', '=', order_uuid)], limit=1)
        return order and {
            'wholesale_ignored_pos_order': IgnoredPosOrder(order.id),
            'wholesale_payments_edited': order.state in SOLD_STATES,
        } or {}

    def _get_wholesale_problems(self):
        self.ensure_one()
        self = self.with_context(wholesale_ignored_pos_order=IgnoredPosOrder(self.id))
        problems = self.env['sale.order.line']._describe_losses(
            filter(None, (line._get_loss_label() for line in self.lines)))
        problems += self.lines.sale_order_origin_id._get_pos_loss_problems([
            (line.sale_order_line_id.id, line.qty, line._get_signed_amount('price_subtotal'))
            for line in self.lines
            if line.sale_order_line_id and not line.refunded_orderline_id
        ], [
            (line.product_id.id, line.qty, line._get_signed_amount('price_subtotal'))
            for line in self.lines if line.qty > 0 and not line.sale_order_origin_id])
        refunded = self._get_lines_refunded_too_high()
        if refunded:
            names = dict.fromkeys((line.combo_parent_id or line).product_id.display_name for line in refunded)
            problems.append(REFUND_PROBLEM % '، '.join(names))

        on_account = sum(self.payment_ids.filtered(
            lambda payment: payment.payment_method_id.type == 'pay_later').mapped('amount'))
        # بضاعة رجعت ليست دينًا جديدًا. أما العربون الذي رُدّ فيعود على العميل.
        settled = [
            (line.sale_order_origin_id.id, line.sale_order_line_id.id, line.qty, line._get_signed_amount())
            for line in self.lines if line.sale_order_origin_id
            and (not line.refunded_orderline_id or line.refunded_orderline_id.sudo().sale_order_line_id.is_downpayment)]
        if on_account > 0 or settled:
            credit_problem = self.partner_id._get_pos_credit_problem(on_account, self.config_id.id, settled)
            if credit_problem:
                problems.append(credit_problem)
        return problems

    def _get_lines_refunded_too_high(self):
        """السطور التي يأخذ العميل فيها أكثر مما دفعه في إيصاله القديم، بعد خصم الإيصال.
        شاشة المرتجع تُرجع ما اختاره الكاشير فقط، فقد يُرجع الصنف وينسى سطر الخصم.
        القاعدة نفسها في شاشة الكاشير، انظر _getLinesRefundedTooHigh في payment_rules.js.
        """
        self.ensure_one()
        too_high = self.env['pos.order.line']
        # sudo: الإيصال قد يكون من أمر بيع لا يراه الكاشير، والنتيجة رسالة فقط.
        refund_lines = self.sudo().lines.filtered('refunded_orderline_id')
        for receipt, lines in refund_lines.grouped(lambda line: line.refunded_orderline_id.order_id).items():
            shares = receipt._get_paid_shares()
            earlier = receipt.lines.refund_orderline_ids.filtered(
                lambda line: line.order_id != self and line.order_id.state in SOLD_STATES)
            extras = {line: line._get_refund_extra(shares) for line in lines}
            # خصم رجع من قبل بلا أصنافه يُحسب للعميل. أما خسارة قديمة فوافق عليها المدير ولا تتكرر.
            total = sum(extras.values()) + min(sum(line._get_refund_extra(shares) for line in earlier), 0.0)
            # قيمة كل سطر مقرَّبة وحدها، فنسمح بقرش لكل سطر.
            if receipt.currency_id.compare_amounts(total, receipt.currency_id.rounding * len(lines | earlier)) > 0:
                too_high += lines.filtered(lambda line: extras[line] > 0)
        return too_high

    def _get_paid_shares(self):
        """{سطر الإيصال: ما دفعه العميل من سعره بعد الخصم}. مثال: خصم 20% = 0.8. وما ليس فيه لا خصم عليه."""
        self.ensure_one()
        sold = self.lines.filtered(lambda line: not line._is_deposit() and line._get_signed_amount() > 0)
        shares = dict.fromkeys(sold, 1.0)
        for discount in self.lines.filtered(lambda line: line._is_receipt_discount()):
            # خصم أمر البيع لأصناف الأمر وحدها، وليس لما أضافه الكاشير معها.
            order = discount.sale_order_origin_id
            goods = order and sold.filtered(lambda line: line.sale_order_origin_id == order) or sold
            total = sum(line._get_signed_amount() for line in goods)
            for line in goods:
                shares[line] += discount._get_signed_amount() / total
        return {line: max(share, 0.0) for line, share in shares.items()}
