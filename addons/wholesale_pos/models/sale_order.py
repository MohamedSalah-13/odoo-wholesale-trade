import math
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

    def get_pos_below_cost_problem(self, pos_lines, order_uuid=False, sold_by_hand=()):
        """تستدعيها شاشة الكاشير قبل الدفع لأوامر البيع وعروض الأسعار التي يحصّلها. تعيد نص المشكلة أو False.
        pos_lines: (رقم سطر أمر البيع، الكمية، القيمة قبل الضريبة).
        order_uuid: طلب الكاشير نفسه، فقد يكون محفوظًا ويعدّل الكاشير طريقة دفعه.
        sold_by_hand: انظر _get_pos_lowered_limits. لا ترسله شاشة مفتوحة من قبل تحديث 1.4.4.
        """
        # عميل البوابة يقرأ أوامره، ولو جرّب أسعارًا هنا لعرف التكلفة.
        if not self.env.user.has_group('point_of_sale.group_pos_user'):
            raise AccessError('هذه الخاصية للكاشير فقط.')
        self.check_access('read')
        problems = self.with_context(
            **self.env['pos.order']._get_ignore_context(order_uuid))._get_pos_loss_problems(pos_lines, sold_by_hand)
        return '\n'.join(problems) or False

    def _get_pos_loss_problems(self, pos_lines, sold_by_hand):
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
            discount_rates = defaultdict(float)
            for line in discounts:
                # كل سطر وحده: أودو يكتب سطر خصم لكل ضريبة، وقد يحوّل الكاشير واحدًا منها فقط إلى راجع.
                discount = sum(amount for qty, amount in sold[line.id])
                rates = order._get_pos_discount_rates(discount, goods, sold)
                if discount < 0 and not rates:
                    # خصم بلا أصناف يُخصم منها: المحل يدفع للعميل.
                    labels.append(line._get_loss_label())
                for goods_line, rate in rates.items():
                    discount_rates[goods_line] += rate
            lowered_limits = order._get_pos_lowered_limits(goods, sold, discount_rates, sold_by_hand)
            for line, lines in order._get_goods_lines()._group_by_combo().items():
                if not lines & goods:
                    continue
                if len(lines) == 1:
                    labels += lines._get_pos_losses(
                        sold[lines.id], discount_rates[lines], lowered_limits.get(lines))
                else:
                    labels += line._get_pos_combo_losses(lines, sold, discount_rates, lowered_limits)
        return self.env['sale.order.line']._describe_losses(labels)

    def _get_pos_discount_rates(self, discount, goods, sold):
        """{السطر: نصيبه من سطر خصم في الكاشير ÷ سعره}، مثال: -0.02. فارغ = لا أصناف يُخصم منها.
        goods: أصناف الطلب التي في الكاشير. sold: {رقم السطر: سطوره في الكاشير}.
        """
        self.ensure_one()
        quantities = {line: line._get_pos_qty(sold[line.id]) for line in goods}
        # قيمتها بسعر الطلب قبل خصمه. وما يأخذ العميل ثمنه بالسالب.
        amounts = {
            line: line.price_subtotal * qty / (line.product_uom_qty or 1) for line, qty in quantities.items()}
        total = self._get_goods_total()
        returned = goods.filtered(lambda line: line._is_turned_into_return(quantities[line]))
        if returned:
            # الخصم ينقص ما يدفعه العميل، فهو للمبيع وحده وليس لما حوّله الكاشير إلى راجع.
            # ولو حوّل سطر الخصم أيضًا أصبح بالموجب: ينقص ما يأخذه العميل، فهو للراجع وحده.
            goods = returned if discount > 0 else goods - returned
            total = self.currency_id.round(sum(amounts[line] for line in goods))
        # السطر الرئيسي للكومبو سعره صفر، فوجوده وحده لا يعني أن معه أصنافًا.
        if not any(amounts[line] * total > 0 for line in goods):
            return {}
        return dict.fromkeys(goods, discount / total)

    def _get_pos_lowered_limits(self, goods, sold, discount_rates, sold_by_hand):
        """{السطر الراجع: أعلى سعر ترجع به القطعة}، لو باع الكاشير الصنف نفسه بسعر مخفَّض: سعر بيعها، وقرش للتقريب.
        الموافقة على سعر الراجع كانت مع سعر البيع في الأمر، فلولا هذا لباع 100 قطعة بالتكلفة وأخذ 90 بسعر الأمر.
        sold_by_hand: ما باعه الكاشير بيده بجانب الأمر (رقم الصنف، الكمية، القيمة قبل الضريبة). ليس له سعر في الأمر،
        فهو مخفَّض لو أقل من أعلى سعر يرجع به السطر بلا موافقة. أما خصم كتبه بيده فيُسأل عنه المدير وحده.
        """
        self.ensure_one()
        share, rounding = self._get_discount_share(), self.currency_id.rounding
        in_order, by_hand, lowered_limits = defaultdict(list), defaultdict(list), {}
        for line in goods:
            price = line._get_price_per_piece()
            for qty, amount in sold[line.id]:
                if qty <= 0:
                    continue
                net_price = amount / qty + price * discount_rates[line]
                # قرش لفرق التقريب.
                if self.currency_id.compare_amounts(net_price, price * share - rounding) < 0:
                    in_order[line.product_id.id].append(net_price + rounding)
        for product_id, qty, amount in sold_by_hand:
            if qty > 0:
                # القيمة مقرَّبة، فيكبر فرق القرش لو باع أقل من وحدة: 0.07 كيلو بـ 2.33 قد يكون سعره 33.33.
                by_hand[product_id].append((amount + rounding * max(qty, 1)) / qty)
        for line in goods:
            if all(qty >= 0 for qty, amount in sold[line.id]):
                continue
            limits = in_order[line.product_id.id]
            if by_hand[line.product_id.id]:
                limit = min(by_hand[line.product_id.id])
                return_price = line._get_pos_return_price(sold[line.id], discount_rates[line])
                # في كل من السعرين قرش للتقريب. ونسمح بقرش آخر، لأن كلًا منهما مقرَّب وحده.
                if self.currency_id.compare_amounts(limit, return_price - rounding) < 0:
                    limits = [*limits, limit]
            if limits:
                lowered_limits[line] = min(limits)
        return lowered_limits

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
            # ما رجع يُباع قبل باقي الأمر. هذه بضاعة جديدة، وليست سدادًا لما عليه.
            returned, new_goods = line._get_returned_quantities()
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

    def _get_pos_qty(self, pos_lines):
        """كمية السطر في الكاشير، بوحدته في الأمر. pos_lines: (الكمية، القيمة قبل الضريبة)."""
        return self._convert_qty(self, sum(qty for qty, amount in pos_lines), 'p2s')

    def _is_turned_into_return(self, qty):
        """سطر بيع في الأمر، وحوّله الكاشير إلى راجع بزر +/-."""
        return qty < 0 < self.product_uom_qty

    def _get_pos_share(self, qty, discount_rate):
        """ما يبقى من سعر الأمر بعد الخصم، لحساب أعلى سعر يرجع به السطر في الكاشير."""
        if self._is_turned_into_return(qty):
            # العميل أخذه بسعره بعد خصم الأمر، ولو حذف الكاشير سطر الخصم.
            return self.order_id._get_discount_share()
        return 1 + discount_rate

    def _get_pos_return_price(self, pos_lines, discount_rate):
        """أعلى سعر ترجع به قطعة من السطر في الكاشير بلا موافقة. المعاملات: انظر _get_pos_losses."""
        share = self._get_pos_share(self._get_pos_qty(pos_lines), discount_rate)
        return self.product_uom_id._compute_price(self._get_return_price(share), self.product_id.uom_id)

    def _get_price_per_piece(self):
        """سعر القطعة في الأمر قبل خصم الأمر. الكاشير يبيع بالقطعة، والأمر قد يكون بالكرتونة."""
        pieces = self._convert_qty(self, self.product_uom_qty, 's2p')
        return self.price_subtotal / pieces if pieces else 0.0

    def _get_pos_losses(self, pos_lines, discount_rate, lowered_limit=None):
        """خسائر بيع هذا السطر في الكاشير، انظر _get_loss_label. pos_lines: انظر _get_pos_qty.
        discount_rate: مجموع نصيب السطر من سطور الخصم، انظر _get_pos_discount_rates.
        lowered_limit: لو باع الكاشير الصنف نفسه بسعر مخفَّض، انظر _get_pos_lowered_limits.
        """
        self.ensure_one()
        share, piece = self.order_id._get_discount_share(), self.product_id.uom_id
        price = self._get_price_per_piece()
        is_approved = self.state == 'sale' and self.product_uom_id.compare(
            abs(self._get_pos_qty(pos_lines)), abs(self._get_open_qty())) <= 0
        labels = []
        for qty, amount in pos_lines:
            if not qty:
                continue
            limits = [
                self._get_unit_cost(piece) if qty > 0 else self._get_pos_return_price(pos_lines, discount_rate)]
            if qty < 0 and lowered_limit is not None:
                limits = [min(*limits, lowered_limit)]
            elif is_approved and self._is_same_direction(qty):
                # مدير المبيعات وافق على هذا السعر لهذه الكمية ولو كان خسارة. قرش لفرق التقريب.
                limits.append(price * share - math.copysign(self.currency_id.rounding, qty))
            net_price = amount / qty + price * discount_rate
            # خسارة لو تجاوز كل الحدود: بيع بأقل منها، أو راجع بأعلى منها.
            if all(self.currency_id.compare_amounts(net_price, limit) * qty < 0 for limit in limits):
                labels.append(self._get_loss_label(qty))
        return labels

    def _get_pos_combo_losses(self, lines, sold, discount_rates, lowered_limits):
        """مثل _get_pos_losses، لكن مقارنة واحدة لكومبو كامل. self: سطره الرئيسي، وlines: هو وأصنافه.
        sold: {رقم السطر: سطوره في الكاشير}. الشاشة تحمّل كل صنف في سطر مستقل، فقد يأخذ العميل بعضها الآن وباقيها
        في بيعة أخرى. لذلك نوزّع تكلفة الكومبو على أصنافه بنسبة أسعارها في الأمر، فلا يتغير نصيب الصنف بما بيع معه.
        """
        self.ensure_one()
        share = self.order_id._get_discount_share()
        order_price, order_limit = lines._get_combo_amounts(share)
        # سعر الأمر نفسه مقبول ولو كان خسارة: المؤكد وافق عليه المدير، وعرض السعر فُحص كله قبل سطوره.
        limit_rate = order_limit / order_price if order_price and order_limit < order_price else 1
        price = limit = pieces = 0.0
        for line in lines:
            pos_qty = sum(qty for qty, amount in sold[line.id])
            qty = self._convert_qty(line, pos_qty, 'p2s')
            line_price = line.price_subtotal / line.product_uom_qty if line.product_uom_qty else 0.0
            discount_rate = discount_rates[line]
            price += sum(amount for qty, amount in sold[line.id]) + qty * line_price * discount_rate
            # ما زاد على باقي الأمر، أو أمر أُلغي وهو مفتوح في الكاشير: لا اتفاق على سعره، فحدّه هو حد الصنف وحده.
            is_agreed = self.state != 'cancel' and line._is_same_direction(qty)
            agreed_qty = min(qty, line._get_open_qty(), key=abs) if is_agreed else 0.0
            extra_qty = qty - agreed_qty
            agreed_limit = line_price * share * limit_rate
            extra_limit = line._get_price_limit(extra_qty, line._get_pos_share(qty, discount_rate))
            if qty < 0 and line in lowered_limits:
                lowered_limit = line.product_id.uom_id._compute_price(lowered_limits[line], line.product_uom_id)
                agreed_limit, extra_limit = min(agreed_limit, lowered_limit), min(extra_limit, lowered_limit)
            limit += agreed_qty * agreed_limit + extra_qty * extra_limit
            pieces += pos_qty if line.combo_item_id else 0.0
        # سعر كل صنف مقرَّب وحده، فنسمح بقرش لكل قطعة.
        if self.currency_id.compare_amounts(limit - price, abs(pieces) * self.currency_id.rounding) <= 0:
            return []
        return [self._get_loss_label(pieces)]

    def _get_lines_sold_in_pos(self):
        """سطور الكاشير التي تمت فعلًا، بيعًا ومرتجعًا. أودو يحسب معها المحفوظ والملغي، فيختفي دين حقيقي."""
        # sudo: بائع المبيعات لا يملك صلاحية قراءة طلبات الكاشير.
        pos_lines = self.sudo().pos_order_line_ids
        # المرتجع مربوط بسطر الكاشير الذي رجع، وليس بسطر أمر البيع.
        pos_lines |= pos_lines.refund_orderline_ids
        ignored_ids = IgnoredPosOrder.ids_from_context(self.env)
        return pos_lines.filtered(
            lambda pos_line: pos_line.order_id.state in SOLD_STATES and pos_line.order_id.id not in ignored_ids)

    def _get_billed_quantities(self):
        """ومعها ما باعه الكاشير وما رجع إليه. بالكمية وليس بالقيمة: الخصم لا يترك دينًا لا يمكن سداده."""
        quantities = super()._get_billed_quantities()
        for pos_line in self._get_lines_sold_in_pos().sorted('id'):
            qty = self._convert_qty(self, pos_line.qty, 'p2s')
            kind = 'sold' if self._is_same_direction(qty) else 'refunded'
            quantities.append((pos_line.order_id.date_order, qty, kind))
        return quantities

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
