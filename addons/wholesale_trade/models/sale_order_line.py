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
            uom=self.product_uom,
            currency=self.currency_id,
            company=self.company_id,
            date=self._get_order_date(),
        )[self.product_id.id]

    def _get_returned_amount_to_invoice(self):
        """الجزء من "المتبقي للفوترة" الذي سببه مرتجع، وليس بضاعة ستُفوتر لاحقًا."""
        self.ensure_one()
        if not self.product_uom_qty:
            return 0.0
        refund_lines = self.invoice_lines.filtered(
            lambda line: line.move_type == 'out_refund' and line.parent_state == 'posted')
        returned_qty = sum(
            line.product_uom_id._compute_quantity(line.quantity, self.product_uom) for line in refund_lines)
        remaining_qty = max(self.product_uom_qty - self.qty_invoiced_posted, 0.0)
        return min(returned_qty, remaining_qty) * self.price_total / self.product_uom_qty

    def _is_below_cost(self):
        """يقارن السعر بعد الخصم وقبل الضريبة بتكلفة الصنف، بنفس الوحدة والعملة."""
        self.ensure_one()
        if self.display_type or self.is_downpayment or not self.product_id or self.product_uom_qty <= 0:
            return False
        order = self.order_id
        cost = self.product_id._price_compute(
            'standard_price',
            uom=self.product_uom,
            currency=order.currency_id,
            company=order.company_id,
            date=self._get_order_date(),
        )[self.product_id.id]
        return order.currency_id.compare_amounts(self.price_reduce_taxexcl, cost) < 0
