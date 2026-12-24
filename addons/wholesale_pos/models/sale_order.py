import math
from collections import defaultdict
from itertools import accumulate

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

    def _skip_wholesale_rules(self):
        """بيعة الكاشير تؤكد عرض السعر أو تعدّل أمر البيع بعد الدفع. القواعد طُبقت في شاشة الكاشير
        قبل الدفع، والرفض الآن يعني فلوسًا في الدرج بلا طلب محفوظ.
        """
        return self.env.context.get('wholesale_paid_in_pos') is PAID_IN_POS or super()._skip_wholesale_rules()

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
        problems = self.with_context(
            **self.env['pos.order']._get_ignore_context(order_uuid))._get_pos_loss_problems(pos_lines)
        return '\n'.join(problems) or False

    def _get_pos_loss_problems(self, pos_lines):
        sold = defaultdict(list)
        for line_id, *values in pos_lines:
            sold[line_id].append(values)
        labels = []
        # sudo: الكاشير لا يرى أوامر بيع زملائه، والنتيجة رسالة فقط.
        for order in self.sudo():
            if order.state in ('draft', 'sent'):
                # عرض السعر يتأكد كله بعد الدفع، حتى لو دُفع عربون فقط ولم تظهر أصنافه في الشاشة.
                labels += [line._get_loss_label() for line, loss in order._get_losses().items() if loss > 0]
            in_pos = order.order_line.filtered(lambda line: line.id in sold)
            goods, discounts = in_pos & order._get_goods_lines(), in_pos & order._get_order_discount_lines()
            discount = sum(amount for line in discounts for qty, amount in sold[line.id])
            goods_total = goods and order._get_goods_total()
            if discount < 0 and not goods_total:
                # خصم بلا أصناف يُخصم منها: المحل يدفع للعميل.
                labels += [line._get_loss_label() for line in discounts]
            for line in goods:
                labels += line._get_pos_losses(sold[line.id], discount / goods_total if goods_total else 0)
        return self.env['sale.order.line']._describe_losses(labels)

    def _get_debt_cleared_in_pos(self, pos_lines):
        """كم ينقص دين هذا الطلب لو بيعت سطور الكاشير هذه. الزيادة على المطلوب لا تنقص شيئًا.
        pos_lines: (رقم سطر أمر البيع أو False للعربون، الكمية، القيمة بالضريبة).
        """
        self.ensure_one()
        if self.env.context.get('wholesale_payments_edited'):
            # بيعة محفوظة يتغير دفعها فقط، وقد يكون بعدها مرتجع منها: نحسب الدين بدونها ثم معها.
            return self._get_open_debt() - self.with_context(wholesale_ignored_pos_order=None)._get_open_debt()
        cleared, qty_by_line = 0.0, defaultdict(float)
        for line_id, qty, amount in pos_lines:
            line = self.order_line.filtered(lambda line: line.id == line_id and not line.is_downpayment)
            if line:
                qty_by_line[line] += line._convert_qty(line, qty, 'p2s')
            else:
                cleared += amount
        for line, qty in qty_by_line.items():
            # ما رجع في الكاشير يُباع قبل باقي الأمر. هذه بضاعة جديدة، وليست سدادًا لما عليه.
            sold, new_goods = line._get_pos_quantities()
            if line._is_only_delivered_owed():
                # وهنا أودو يُخرج من المخزن ما لم يُسلَّم أولًا، ومنه ما رجع.
                new_goods = line.product_uom_qty - line.qty_delivered
            if line._is_same_direction(qty) and line._is_same_direction(new_goods):
                qty -= min(qty, new_goods, key=abs)
            if line._is_same_direction(qty):
                cleared += min(qty, line._get_open_qty(), key=abs) * line.price_total / line.product_uom_qty
        # المجموع قد يكون بالسالب: سدد العميل ما عليه، وبقيت بضاعة سيأخذها منه المحل. أخذها لا يصنع دينًا.
        open_amount = sum(line._get_open_amount() for line in self.order_line)
        return self._get_open_debt() - max(open_amount - cleared, 0.0)


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _get_pos_losses(self, pos_lines, discount_rate):
        """خسائر بيع هذا السطر في الكاشير، انظر _get_loss_label. pos_lines: (الكمية، القيمة قبل الضريبة).
        discount_rate: خصم الطلب الذي معهم في الكاشير ÷ قيمة أصناف الطلب، بالسالب. مثال: -0.02.
        """
        self.ensure_one()
        share, piece = self.order_id._get_discount_share(), self.product_id.uom_id
        pieces = self._convert_qty(self, self.product_uom_qty, 's2p')
        price = self.price_subtotal / pieces if pieces else 0.0
        sold_qty = self._convert_qty(self, sum(qty for qty, amount in pos_lines), 'p2s')
        is_approved = self.state == 'sale' and self.product_uom_id.compare(
            abs(sold_qty), abs(self._get_open_qty())) <= 0
        labels = []
        for qty, amount in pos_lines:
            if not qty:
                continue
            limits = [self._get_unit_cost(piece) if qty > 0
                      else self.product_uom_id._compute_price(self._get_return_price(1 + discount_rate), piece)]
            if is_approved and self._is_same_direction(qty):
                # مدير المبيعات وافق على هذا السعر لهذه الكمية ولو كان خسارة. قرش لفرق التقريب.
                limits.append(price * share - math.copysign(self.currency_id.rounding, qty))
            net_price = amount / qty + price * discount_rate
            # خسارة لو تجاوز كل الحدود: بيع بأقل منها، أو راجع بأعلى منها.
            if all(self.currency_id.compare_amounts(net_price, limit) * qty < 0 for limit in limits):
                labels.append(self._get_loss_label(qty))
        return labels

    def _get_lines_sold_in_pos(self):
        """سطور الكاشير التي تمت فعلًا، بيعًا ومرتجعًا. أودو يحسب معها المحفوظ والملغي، فيختفي دين حقيقي."""
        # sudo: بائع المبيعات لا يملك صلاحية قراءة طلبات الكاشير.
        pos_lines = self.sudo().pos_order_line_ids
        # المرتجع مربوط بسطر الكاشير الذي رجع، وليس بسطر أمر البيع.
        pos_lines |= pos_lines.refund_orderline_ids
        ignored_ids = IgnoredPosOrder.ids_from_context(self.env)
        return pos_lines.filtered(
            lambda pos_line: pos_line.order_id.state in SOLD_STATES and pos_line.order_id.id not in ignored_ids)

    def _get_pos_quantities(self):
        """(أقصى كمية من السطر أخذها العميل من الكاشير في وقت واحد، ما رجع منها ولم يُبع من جديد).
        مثال: باع 5 ورجعت ثم باعها = (5، 0) وليس 10، لأنها البضاعة نفسها وباقي الأمر لم يخرج.
        """
        pos_lines = self._get_lines_sold_in_pos().sorted(lambda line: (line.order_id.date_order, line.id))
        # ما مع العميل بعد كل بيعة أو مرتجع، ويبدأ من صفر.
        held = list(accumulate((self._convert_qty(self, line.qty, 'p2s') for line in pos_lines), initial=0.0))
        most = max(held, key=lambda qty: qty * self.product_uom_qty)      # الضرب: سطر الأمر نفسه قد يكون بالسالب
        return most, most - held[-1]

    def _get_done_qty(self):
        # بالكمية وليس بالقيمة: الخصم في الكاشير لا يترك دينًا لا يمكن سداده.
        sold, returned = self._get_pos_quantities()
        return super()._get_done_qty() + sold

    def _get_returned_qty(self):
        sold, returned = self._get_pos_quantities()
        return super()._get_returned_qty() + returned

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
