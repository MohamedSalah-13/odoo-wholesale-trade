from odoo import api, models

# نوع العميل ← الحقل الذي نقرأ منه السعر. القطاعي غير مذكور لأنه سعر أودو العادي.
TIER_PRICE_FIELD = {
    'half_wholesale': 'half_wholesale_price',
    'wholesale': 'wholesale_price',
}


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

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
        # زر "إرجاع" يحفظ مسودة فورًا ولو لم يكمل أحد الإرجاع. هي لا تعني أن التسليم لم ينتهِ.
        moves = self.move_ids.filtered(lambda move: move.state != 'cancel' and not move.origin_returned_move_id)
        return self.product_id.invoice_policy == 'delivery' and moves and all(move.state == 'done' for move in moves)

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

    def _is_below_cost(self, share=1.0):
        """يقارن السعر بعد الخصم وقبل الضريبة بتكلفة الصنف. share: انظر _get_discount_share."""
        self.ensure_one()
        if not self.product_id or self.product_uom_qty <= 0:
            return False
        return self.currency_id.compare_amounts(
            self.price_reduce_taxexcl * share, self._get_unit_cost(self.product_uom_id)) < 0

    def _get_unit_cost(self, uom):
        """تكلفة وحدة من الصنف (قطعة أو كرتونة) بعملة الطلب."""
        return self.product_id._price_compute(
            'standard_price', uom=uom, currency=self.currency_id, company=self.company_id,
            date=self._get_order_date())[self.product_id.id]
