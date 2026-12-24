from collections import defaultdict

from odoo import api, models
from odoo.fields import Command

# نوع العميل ← الحقل الذي نقرأ منه السعر. القطاعي غير مذكور لأنه سعر أودو العادي.
TIER_PRICE_FIELD = {
    'half_wholesale': 'half_wholesale_price',
    'wholesale': 'wholesale_price',
}

# نوع الخسارة ← نص المشكلة كما يراه البائع والمدير.
LOSS_PROBLEMS = {
    'sold': 'أصناف سعرها أقل من التكلفة: %s',
    'returned': 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s',
    'discount': 'خصم يحتاج موافقة المدير: %s',
}


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        order_ids = {vals.get('order_id') or self.env.context.get('default_order_id') for vals in vals_list}
        with self.env['sale.order'].browse(filter(None, order_ids))._check_changes() as context:
            lines = super(SaleOrderLine, self.with_context(**context)).create(vals_list)
        return lines.with_env(self.env)

    def write(self, vals):
        # الحقول التي يقفلها أودو بعد التأكيد هي نفسها التي تغيّر السعر أو الدين.
        if not set(self._get_protected_fields()) & set(vals):
            return super().write(vals)
        orders = self.order_id | self.env['sale.order'].browse(vals.get('order_id'))
        with orders._check_changes() as context:
            return super(SaleOrderLine, self.with_context(**context)).write(vals)

    # نضيف سببًا جديدًا لإعادة حساب السعر. الأسباب الأصلية (الصنف والكمية والوحدة) تبقى كما هي،
    # والسعر الذي كتبه البائع بيده لا يتغير.
    @api.depends('order_id.price_tier')
    def _compute_price_unit(self):
        return super()._compute_price_unit()

    def _get_display_price_ignore_combo(self):
        """نقطة التعديل الوحيدة على التسعير: لو للصنف سعر جملة نستخدمه، وإلا نترك أودو يكمل."""
        price_field = TIER_PRICE_FIELD.get(self.order_id.price_tier)
        if not price_field or not self.product_id[price_field]:
            return super()._get_display_price_ignore_combo()
        # _price_compute تحوّل السعر لوحدة السطر (كرتونة مثلًا) ولعملة الطلب.
        return self.product_id._price_compute(
            price_field,
            uom=self.product_uom_id,
            currency=self.currency_id,
            company=self.company_id,
            date=self._get_order_date(),
        )[self.product_id.id]

    def _get_open_amount(self):
        """قيمة ما لم يُفوتر من السطر بالضريبة. العربون بالسالب، لأنه يُخصم من باقي الطلب.
        amount_invoiced لسطر العربون = فواتيره ناقص مرتجعاته وما خُصم منه في الفواتير التالية.
        """
        self.ensure_one()
        if self.is_downpayment:
            return -self.amount_invoiced
        if not self.product_uom_qty:
            return 0.0
        return self._get_open_qty() * self.price_total / self.product_uom_qty

    def _get_open_qty(self):
        """الكمية التي ستُفوتر لاحقًا. سالبة لو السطر نفسه بالسالب، أي بضاعة يأخذها منه المحل بدلًا."""
        self.ensure_one()
        expected = self.product_uom_qty
        if self._is_only_delivered_owed():
            # qty_delivered مطروح منها المرتجع، و_get_done_qty لا.
            expected = self.qty_delivered + self._get_returned_qty()
        remaining = expected - self._get_done_qty()
        return remaining if self._is_same_direction(remaining) else 0.0

    def _is_only_delivered_owed(self):
        """صنف يُفوتر حسب المسلَّم وانتهى تسليمه: على العميل ما استلمه فقط، ولو طلب أكثر."""
        if self.product_id.invoice_policy != 'delivery':
            return False
        # زر "إرجاع" يحفظ مسودة فورًا ولو لم يكمل أحد الإرجاع. هي لا تعني أن التسليم لم ينتهِ.
        moves = self.move_ids.filtered(lambda move: move.state != 'cancel' and not move.origin_returned_move_id)
        return moves and all(move.state == 'done' for move in moves)

    def _get_done_qty(self):
        """الكمية التي فُوترت فعلًا. المرتجع لا ينقصها، لأن ما رجع لن يُفوتر مرة أخرى،
        مع أن أودو يعيده إلى "المتبقي للفوترة". أما تصحيح الفاتورة فينقصها، لأن بديلها سيصدر.
        """
        return sum(
            qty for qty, is_correction in self._get_posted_quantities()
            if is_correction or self._is_same_direction(qty))

    def _get_returned_qty(self):
        """ما رجع إلى المخزن وصدر به إشعار دائن أيضًا."""
        credited = -sum(
            qty for qty, is_correction in self._get_posted_quantities()
            if not is_correction and not self._is_same_direction(qty))
        came_back = sum(
            move.uom_id._compute_quantity(move.quantity, self.product_uom_id)
            for move in self._get_outgoing_incoming_moves()[1] if move.state == 'done')
        return min(credited, came_back)

    def _get_posted_quantities(self):
        """(الكمية، هل السطر تصحيح لفاتورة) لكل سطر في فاتورة مرحّلة.
        الإشارة من نوع المستند: أودو يحوّل الفاتورة السالبة إلى إشعار دائن ويعكس الكمية.
        """
        return [
            (-line.move_id.direction_sign * line.product_uom_id._compute_quantity(line.quantity, self.product_uom_id),
             line.move_id.is_correction)
            for line in self.invoice_lines if line.parent_state == 'posted']

    def _is_same_direction(self, qty):
        return qty * self.product_uom_qty > 0

    def _is_order_discount(self):
        """خصم على الطلب كله: زر الخصم في أودو، أو سطر كتبه البائع بيده بدون صنف وبسعر سالب."""
        self.ensure_one()
        return self._is_discount_line() or (
            not self.product_id and not self.display_type and not self.is_downpayment and self.price_subtotal < 0)

    def _get_loss(self, share=1.0):
        """كم يخسر المحل في السطر بعملة الطلب، أو 0. share: انظر _get_discount_share.
        سطر البيع يخسر ما نقص عن التكلفة. والسطر الراجع (كمية سالبة) يخسر ما زاد عن سعر بيعه للعميل.
        """
        self.ensure_one()
        qty = self.product_uom_qty
        if not qty:
            return 0.0
        price = self.price_reduce_taxexcl * share              # بعد الخصم وقبل الضريبة
        limit = self._get_unit_cost(self.product_uom_id) if qty > 0 else self._get_return_price(share)
        if self.currency_id.compare_amounts(price, limit) * qty >= 0:
            return 0.0
        return (limit - price) * qty

    def _get_loss_label(self, qty=None):
        """(نوع الخسارة، اسم الصنف) لرسالة المنع. الخدمة لا ترجع للمحل، فالكمية السالبة منها خصم."""
        self.ensure_one()
        qty = self.product_uom_qty if qty is None else qty
        if self._is_order_discount() or (qty < 0 and self.product_id.type != 'consu'):
            kind = 'discount'
        else:
            kind = 'sold' if qty > 0 else 'returned'
        return kind, self.product_id.display_name or self.name

    @api.model
    def _describe_losses(self, labels):
        """نص لكل نوع خسارة، وفيه أسماء أصنافها. labels: انظر _get_loss_label."""
        names = defaultdict(dict)                              # dict: بلا تكرار، وبنفس الترتيب
        for kind, name in labels:
            names[kind][name] = True
        return [text % '، '.join(names[kind]) for kind, text in LOSS_PROBLEMS.items() if kind in names]

    def _get_unit_cost(self, uom):
        """تكلفة وحدة من الصنف (قطعة أو كرتونة) بعملة الطلب. سطر بلا صنف مثل "مصاريف نقل" تكلفته صفر."""
        return self.product_id and self.product_id._price_compute(
            'standard_price', uom=uom, currency=self.currency_id, company=self.company_id,
            date=self._get_order_date())[self.product_id.id] or 0.0

    def _get_return_price(self, share=1.0):
        """أعلى سعر نقبل به وحدة راجعة: سعر العميل من البرنامج، أو أقل سعر بيع به الصنف في الطلب نفسه.
        لولا الثاني لباع البائع 100 قطعة بالتكلفة وأخذ 90 منها بسعر الجملة.
        """
        self.ensure_one()
        if self.product_id.type != 'consu':
            return 0.0
        # سطر في الذاكرة لا يُحفظ: البرنامج يسعّره كأن العميل يشتري الكمية نفسها.
        customer_price = self.new({
            'order_id': self.order_id.id, 'product_id': self.product_id.id,
            'product_uom_id': self.product_uom_id.id, 'product_uom_qty': abs(self.product_uom_qty),
            'product_no_variant_attribute_value_ids': [
                Command.set(self.product_no_variant_attribute_value_ids.ids)],
        }).price_reduce_taxexcl
        sold = self.order_id._get_goods_lines().filtered(
            lambda line: line.product_id == self.product_id and line.product_uom_qty > 0)
        # قرش لكل قطعة: السعر قبل الضريبة = قيمة السطر المقرّبة ÷ الكمية، فيختلف كسره من كمية لأخرى.
        piaster = self.currency_id.rounding
        return min([customer_price] + [
            line.product_uom_id._compute_price(line.price_reduce_taxexcl * share, self.product_uom_id)
            for line in sold]) + max(piaster, self.product_id.uom_id._compute_price(piaster, self.product_uom_id))
