from collections import defaultdict

from odoo import api, models
from odoo.exceptions import AccessError

# علامة لا يمكن إرسالها عبر الـ API (كائن Python وليس نصًا أو رقمًا)،
# فلا يستطيع البائع استخدامها ليتخطى القواعد.
PAID_IN_POS = object()


class IgnoredPosOrder(int):
    """رقم طلب الكاشير الذي نفحصه الآن. أودو يحفظه "مدفوعًا" قبل الفحص، فلولا استبعاده لحسبناه مرتين.
    نوع خاص للسبب السابق نفسه: لا يمكن إرساله عبر الـ API.
    """

    @classmethod
    def ids_from_context(cls, env):
        value = env.context.get('wholesale_ignored_pos_order')
        return [value] if isinstance(value, cls) else []


# حالات طلب الكاشير الذي تم فعلًا. الباقي: محفوظ لم يُدفع (draft) أو ملغي (cancel).
SOLD_STATES = ('paid', 'done')


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def _check_wholesale_rules(self):
        """عرض السعر المدفوع من الكاشير يؤكده أودو بعد الدفع. القواعد طُبقت في شاشة الكاشير
        قبل الدفع، ورفض التأكيد الآن يعني فلوسًا في الدرج بلا طلب محفوظ.
        """
        if self.env.context.get('wholesale_paid_in_pos') is PAID_IN_POS:
            return
        super()._check_wholesale_rules()

    @api.depends('order_line.pos_order_line_ids.order_id.state')
    def _compute_amount_unpaid(self):
        """أودو يحسب طلب الكاشير الذي حُذف كأنه دُفع، فيختفي أمر البيع من قائمة التحصيل."""
        super()._compute_amount_unpaid()
        for order in self:
            if 'cancel' in order.sudo().pos_order_line_ids.order_id.mapped('state'):
                order.amount_unpaid = order._get_open_debt()

    def get_pos_below_cost_problem(self, pos_lines, order_uuid=False):
        """تستدعيها شاشة الكاشير قبل الدفع لأوامر البيع وعروض الأسعار التي يحصّلها. تعيد نص المشكلة أو False.
        pos_lines: (رقم سطر أمر البيع، الكمية، القيمة قبل الضريبة).
        order_uuid: طلب الكاشير نفسه، فقد يكون محفوظًا ويعدّل الكاشير طريقة دفعه.
        """
        # عميل البوابة يقرأ أوامره، ولو جرّب أسعارًا هنا لعرف التكلفة.
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError('هذه الخاصية للكاشير فقط.')
        self.check_access('read')
        return self.with_context(
            **self.env['pos.order']._get_ignore_context(order_uuid))._get_pos_below_cost_problem(pos_lines)

    def _get_pos_below_cost_problem(self, pos_lines):
        # sudo: الكاشير لا يرى أوامر بيع زملائه، والنتيجة رسالة فقط.
        orders = self.sudo()
        # عرض السعر يتأكد كله بعد الدفع، حتى لو دُفع عربون فقط ولم تظهر أصنافه في الشاشة.
        below_cost = self.env['sale.order.line'].sudo().union(*(
            order._get_below_cost_lines() for order in orders if order.state in ('draft', 'sent')))
        sold = defaultdict(list)
        for line_id, *values in pos_lines:
            sold[line_id].append(values)
        settled = orders.order_line.filtered(lambda line: line.id in sold)
        for line in settled & orders._get_goods_lines():
            has_discount = any(other._is_order_discount() for other in settled & line.order_id.order_line)
            if line._is_pos_sale_below_cost(sold[line.id], has_discount):
                below_cost |= line
        return bool(below_cost) and 'أصناف سعرها أقل من التكلفة: %s' % '، '.join(
            below_cost.product_id.mapped('display_name'))

    def _get_debt_cleared_in_pos(self, pos_lines):
        """كم ينقص دين هذا الطلب لو بيعت سطور الكاشير هذه. الزيادة على المطلوب لا تنقص شيئًا.
        pos_lines: (رقم سطر أمر البيع أو False للعربون، الكمية، القيمة بالضريبة).
        """
        self.ensure_one()
        cleared, qty_by_line = 0.0, defaultdict(float)
        for line_id, qty, amount in pos_lines:
            line = self.order_line.filtered(lambda line: line.id == line_id and not line.is_downpayment)
            if line:
                qty_by_line[line] += line._convert_qty(line, qty, 'p2s')
            else:
                cleared += amount
        for line, qty in qty_by_line.items():
            if line._is_only_delivered_owed():
                # أودو يُخرج من المخزن ما لم يُسلَّم أولًا. هذه بضاعة جديدة، وليست سدادًا لما استلمه.
                qty -= max(min(qty, line.product_uom_qty - line.qty_delivered), 0)
            if line._is_same_direction(qty):
                cleared += min(qty, line._get_open_qty(), key=abs) * line.price_total / line.product_uom_qty
        return min(cleared, self._get_open_debt())


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _is_pos_sale_below_cost(self, pos_lines, has_discount):
        """pos_lines: (الكمية، القيمة قبل الضريبة) لسطور الكاشير التي تبيع هذا السطر.
        has_discount: خصم الطلب كله معهم في الكاشير، فنطرح نصيب القطعة منه.
        """
        self.ensure_one()
        if not self.product_id:
            return False                                      # مثل "مصاريف نقل": ليس له تكلفة
        limit = self._get_unit_cost(self.product_id.uom_id)
        pieces = self._convert_qty(self, self.product_uom_qty, 's2p')
        if not limit or pieces <= 0:
            return False
        price = self.price_subtotal / pieces
        net_price = price * self.order_id._get_discount_share()
        sold_qty = self._convert_qty(self, sum(qty for qty, amount in pos_lines), 'p2s')
        if self.state == 'sale' and self.product_uom_id.compare(sold_qty, self._get_open_qty()) <= 0:
            # مدير المبيعات وافق على هذا السعر لهذه الكمية ولو كان خسارة. قرش لفرق التقريب.
            limit = min(limit, net_price - self.currency_id.rounding)
        discount = price - net_price if has_discount else 0
        return any(
            qty > 0 and self.currency_id.compare_amounts(amount / qty - discount, limit) < 0
            for qty, amount in pos_lines)

    def _get_lines_sold_in_pos(self):
        """سطور الكاشير التي تم بيعها فعلًا. أودو يحسب معها المحفوظ والملغي، فيختفي دين حقيقي."""
        # sudo: بائع المبيعات لا يملك صلاحية قراءة طلبات الكاشير.
        pos_lines = self.sudo().pos_order_line_ids
        if self.is_downpayment:
            pos_lines |= pos_lines.refund_orderline_ids      # عربون رُدّ للعميل
        ignored_ids = IgnoredPosOrder.ids_from_context(self.env)
        return pos_lines.filtered(
            lambda pos_line: pos_line.order_id.state in SOLD_STATES and pos_line.order_id.id not in ignored_ids)

    def _get_done_qty(self):
        # بالكمية وليس بالقيمة: الخصم في الكاشير لا يترك دينًا لا يمكن سداده.
        sold = (self._convert_qty(self, pos_line.qty, 'p2s') for pos_line in self._get_lines_sold_in_pos())
        return super()._get_done_qty() + sum(qty for qty in sold if self._is_same_direction(qty))

    def _get_returned_qty(self):
        refunds = self._get_lines_sold_in_pos().refund_orderline_ids.filtered(
            lambda pos_line: pos_line.order_id.state in SOLD_STATES)
        return super()._get_returned_qty() - sum(self._convert_qty(self, line.qty, 'p2s') for line in refunds)

    def _get_open_amount(self):
        amount = super()._get_open_amount()
        if self.is_downpayment:
            amount -= sum(line._get_signed_amount() for line in self._get_lines_sold_in_pos())
        return amount

    def _get_protected_fields(self):
        """رد عربون في الكاشير: أودو يعدّل سعر سطر العربون، وأمر البيع عندنا مقفول بعد التأكيد فيرفض."""
        protected = super()._get_protected_fields()
        if self.env.context.get('wholesale_paid_in_pos') is PAID_IN_POS and all(self.mapped('is_downpayment')):
            return [name for name in protected if name != 'price_unit']
        return protected
