from odoo import models

from odoo.addons.wholesale_trade.models.sale_order_line import TIER_PRICE_FIELD


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    def _get_signed_amount(self, field='price_subtotal_incl'):
        """قيمة السطر بإشارته: المرتجع وخصم العربون بالسالب. أودو يحفظ قيم طلب المرتجع موجبة."""
        self.ensure_one()
        return abs(self[field]) * (-1 if self.qty * self.price_unit < 0 else 1)

    def _get_loss_label(self):
        """(نوع الخسارة، اسم الصنف) لسطر أضافه الكاشير بنفسه، أو False.
        القاعدة نفسها في شاشة الكاشير، انظر _getLossKind في payment_rules.js.
        الكومبو (عدة أصناف بسعر واحد): أودو يوزّع سعره على أصنافه دون النظر إلى تكلفة كل منها،
        فنقارن المجموع مرة واحدة مع سطره الرئيسي.
        """
        self.ensure_one()
        currency, name = self.currency_id, self.product_id.display_name
        # أزرار الخصم الجاهزة: انظر الحدود في README. وأمر البيع يُفحص بسعره هو.
        if not self.qty or self.combo_parent_id or self._is_program_discount() or self.sale_order_origin_id:
            return False
        pieces = self | self.combo_line_ids

        def total(get_amount):
            """المجموع لوحدة واحدة من السطر."""
            return sum(get_amount(piece) * (piece.qty / self.qty) for piece in pieces)

        if self.qty > 0:
            price = sum(piece._get_signed_amount('price_subtotal') for piece in pieces) / self.qty
            # أصناف الكومبو كل سعر منها مقرَّب وحده: نسمح بقرش لكل قطعة.
            price += total(lambda piece: currency.rounding if piece.combo_parent_id else 0.0)
            cost = total(lambda piece: piece._get_unit_cost())
            return currency.compare_amounts(price, cost) < 0 and ('sold', name)
        if self.refunded_orderline_id:
            return False                                      # مرتجع من إيصال قديم: بسعره يوم البيع
        goods = pieces.filtered(lambda piece: piece.product_id.type == 'consu')
        limit = total(lambda piece: piece._get_return_price() if piece in goods else 0.0)
        price = total(lambda piece: piece._get_net_price())
        return currency.compare_amounts(price, limit) > 0 and ('returned' if goods else 'discount', name)

    def _get_unit_cost(self):
        product = self.product_id
        if product.type == 'combo':
            return 0.0                                        # تكلفته هي تكلفة أصنافه، ولكل صنف سطر
        return product._price_compute(
            'standard_price', currency=self.currency_id, company=self.company_id,
            date=self.order_id.date_order)[product.id]

    def _get_return_price(self):
        """أعلى سعر نقبل به قطعة راجعة، كما يُكتب في الشاشة: سعر العميل، أو أقل سعر بيعت به في الطلب نفسه."""
        order, product = self.order_id, self.product_id
        field = TIER_PRICE_FIELD.get(order.partner_id.price_tier)
        if field and product[field]:
            price = product._price_compute(
                field, currency=self.currency_id, company=self.company_id, date=order.date_order)[product.id]
        else:
            price = order.pricelist_id._get_product_price(
                product.with_context(**product._get_product_price_context(self.attribute_value_ids)),
                abs(self.qty), currency=self.currency_id, date=order.date_order)
        sold = order.lines.filtered(lambda line: line.product_id == product and line.qty > 0)
        return min([price, *(line._get_net_price() for line in sold)]) + self.currency_id.rounding    # قرش للتقريب

    def _get_net_price(self):
        return self.price_unit * (1 - self.discount / 100)

    def _is_program_discount(self):
        """خصم أضافه أودو بنفسه من pos_discount أو pos_loyalty، لو رُكّب أحدهما."""
        config = self.order_id.config_id
        return ('discount_product_id' in config and self.product_id == config.discount_product_id) or (
            'is_reward_line' in self and self.is_reward_line)
