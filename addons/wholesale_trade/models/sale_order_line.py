from collections import defaultdict
from operator import itemgetter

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

# أين بضاعة السطر؟ rest: باقي الأمر، shop: رجعت إلى المحل، corrected: تنتظر بديل فاتورتها.
# ما يخرج للعميل يؤخذ من هذه الأماكن بالترتيب، وما يرجع منه يدخل المكان الأول.
GOODS_PLACES = {
    # الكاشير: ما رجع يُباع قبل باقي الأمر.
    'sold': ('shop', 'rest'),
    'refunded': ('shop',),
    # فواتير المكتب، لو لم يسجّل المخزن أي تسليم: ما رجع يُباع أولًا أيضًا.
    'invoiced': ('corrected', 'shop'),
    'corrected': ('corrected',),
    'credited': ('shop',),
    # المخزن: باقي الأمر يخرج أولًا، إلا لو أعدنا تسليم ما رجع نفسه.
    'delivered': ('rest', 'shop'),
    'delivered_again': ('shop', 'rest'),
    'came_back': ('shop',),
    'came_back_unpaid': ('rest',),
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
        returned, in_shop = self._get_returned_quantities()
        # ما سيبقى مع العميل: الأمر كله، ما عدا ما رجع وما زال في المحل. وqty_delivered مطروح منها ما رجع.
        kept = self.qty_delivered if self._is_only_delivered_owed() else self.product_uom_qty - in_shop
        remaining = kept - (self._get_done_qty() - returned)
        return remaining if self._is_same_direction(remaining) else 0.0

    def _is_only_delivered_owed(self):
        """صنف يُفوتر حسب المسلَّم وانتهى تسليمه: على العميل ما استلمه فقط، ولو طلب أكثر."""
        if self.product_id.invoice_policy != 'delivery':
            return False
        # زر "إرجاع" يحفظ مسودة فورًا ولو لم يكمل أحد الإرجاع. هي لا تعني أن التسليم لم ينتهِ.
        moves = self.move_ids.filtered(lambda move: move.state != 'cancel' and not move.origin_returned_move_id)
        return moves and all(move.state == 'done' for move in moves)

    def _get_done_qty(self):
        """الكمية التي فُوترت أو بيعت في الكاشير، ومعها ما رجع منها. تصحيح الفاتورة ينقصها، لأن بديلها سيصدر."""
        return sum(
            qty for time, qty, kind in self._get_billed_quantities() if kind in ('invoiced', 'corrected', 'sold'))

    def _get_returned_quantities(self):
        """(كل ما رجع من السطر وخُصم من حساب العميل، ما بقي منه في المحل).
        ما رجع ليس دينًا، حتى يخرج للعميل من جديد. مثال: رجع 5 ثم أخذ منها 2 = (5، 3).
        """
        history = self._get_billed_quantities()
        if not {'credited', 'refunded'} & {kind for time, qty, kind in history}:
            return 0.0, 0.0                                    # أغلب الأوامر لم يرجع منها شيء، فلا نقرأ المخزن
        # المخزن أدق من الفواتير: يقول ما خرج وما رجع فعلًا.
        moved = self._get_moved_quantities(sum(qty for time, qty, kind in history if kind == 'credited'))
        if moved:
            history = moved + [step for step in history if step[2] in ('sold', 'refunded')]
        returned, places = 0.0, defaultdict(float, rest=self.product_uom_qty)
        for time, qty, kind in sorted(history, key=itemgetter(0)):
            names = GOODS_PLACES[kind]
            if self._is_same_direction(qty):
                for name in names:
                    taken = min(qty, places[name], key=abs)
                    places[name] -= taken
                    qty -= taken
            else:
                places[names[0]] -= qty
                returned -= qty if names[0] == 'shop' else 0.0
        return returned, places['shop']

    def _get_billed_quantities(self):
        """(الوقت، الكمية، النوع) لكل سطر في فاتورة مرحّلة، ما عدا إشعار الخصم. النوع من GOODS_PLACES.
        الإشارة من نوع المستند: أودو يحوّل الفاتورة السالبة إلى إشعار دائن ويعكس الكمية.
        """
        quantities = []
        # الترتيب بالرقم: تصحيح الفاتورة وبديلها يُنشآن في اللحظة نفسها.
        for line in self.invoice_lines.filtered(lambda line: line.parent_state == 'posted').sorted('id'):
            invoice = line.move_id
            qty = -invoice.direction_sign * line.product_uom_id._compute_quantity(line.quantity, self.product_uom_id)
            if invoice.is_correction:
                kind = 'corrected'
            elif self._is_same_direction(qty):
                kind = 'invoiced'
            elif abs(line.price_subtotal * self.product_uom_qty) * 2 >= abs(self.price_subtotal * qty):
                kind = 'credited'
            else:
                # أقل من نصف سعر البيع = خصم، والبضاعة بقيت مع العميل. النصف: قد يأخذها المحل بسعر أقل قليلًا.
                continue
            quantities.append((invoice.create_date, qty, kind))
        return quantities

    def _get_moved_quantities(self, credited):
        """(الوقت، الكمية، النوع) لكل حركة تمت في المخزن. credited: كمية الإشعارات الدائنة لبضاعة رجعت.
        ما رجع زيادة عليها باقٍ على حساب العميل. لو خرج له بدلًا منه، كاستبدال قطعة، فليس دينًا جديدًا.
        """
        quantities = []
        for sign, moves in zip((1, -1), self._get_outgoing_incoming_moves()):
            for move in moves.filtered(lambda move: move.state == 'done').sorted('date'):
                qty = sign * move.uom_id._compute_quantity(move.quantity, self.product_uom_id)
                if self._is_same_direction(qty):
                    kind = 'delivered_again' if move.origin_returned_move_id else 'delivered'
                    quantities.append((move.date, qty, kind))
                else:
                    paid_back = min(qty, credited, key=abs)
                    credited -= paid_back
                    quantities += [
                        (move.date, paid_back, 'came_back'), (move.date, qty - paid_back, 'came_back_unpaid')]
        return quantities

    def _is_same_direction(self, qty):
        return qty * self.product_uom_qty > 0

    def _is_order_discount(self):
        """خصم على الطلب كله: زر الخصم في أودو، أو سطر كتبه البائع بيده بدون صنف وبسعر سالب."""
        self.ensure_one()
        return self._is_discount_line() or (
            not self.product_id and not self.display_type and not self.is_downpayment and self.price_subtotal < 0)

    def _group_by_combo(self):
        """{السطر الرئيسي للكومبو: هو وأصنافه}، وأي سطر آخر وحده {السطر: نفسه}.
        الصنف الاختياري مربوط بسطر آخر أيضًا، لكن سعره له وحده، وcombo_item_id فيه فارغ.
        """
        groups = defaultdict(self.browse)
        for line in self:
            combo_line = line.linked_line_id & self if line.combo_item_id else self.browse()
            # صنف راجع في كومبو يُباع (من الـ API فقط): وحده، حتى لا يخفي أحدهما خسارة الآخر.
            is_combo_item = combo_line and line._is_same_direction(combo_line.product_uom_qty)
            groups[combo_line if is_combo_item else line] |= line
        return groups

    def _get_loss(self, share=1.0):
        """كم يخسر المحل في السطر بعملة الطلب، أو 0. share: انظر _get_discount_share.
        سطر البيع يخسر ما نقص عن التكلفة. والسطر الراجع (كمية سالبة) يخسر ما زاد عن سعر بيعه للعميل.
        """
        self.ensure_one()
        qty = self.product_uom_qty
        if not qty:
            return 0.0
        price = self.price_reduce_taxexcl * share              # بعد الخصم وقبل الضريبة
        limit = self._get_price_limit(qty, share)
        if self.currency_id.compare_amounts(price, limit) * qty >= 0:
            return 0.0
        return (limit - price) * qty

    def _get_combo_loss(self, share):
        """مثل _get_loss، لكومبو كامل (عدة أصناف بسعر واحد). self: سطره الرئيسي وأصنافه معًا.
        أودو يوزّع سعره على أصنافه دون النظر إلى تكلفة كل منها، فنقارن المجموع مرة واحدة.
        """
        price, limit = self._get_combo_amounts(share)
        # سعر كل صنف مقرَّب وحده، فنسمح بقرش لكل قطعة.
        pieces = sum(abs(line.product_uom_qty) for line in self if line.combo_item_id)
        if self.currency_id.compare_amounts(limit - price, pieces * self.currency_id.rounding) <= 0:
            return 0.0
        return limit - price

    def _get_combo_amounts(self, share):
        """(سعر الكومبو في الطلب، أقل سعر له بلا خسارة). self: سطره الرئيسي وأصنافه معًا."""
        price = sum(self.mapped('price_subtotal')) * share
        return price, sum(line.product_uom_qty * line._get_price_limit(line.product_uom_qty, share) for line in self)

    def _get_price_limit(self, qty, share=1.0):
        """أقل سعر لوحدة تُباع بلا خسارة، أو أعلى سعر لوحدة راجعة (كمية سالبة)."""
        if qty > 0:
            return self._get_unit_cost(self.product_uom_id)
        return self._get_return_price(share) if qty else 0.0

    def _get_loss_label(self, qty=None):
        """(نوع الخسارة، اسم الصنف) لرسالة المنع. الخدمة لا ترجع للمحل، فالكمية السالبة منها خصم."""
        self.ensure_one()
        qty = self.product_uom_qty if qty is None else qty
        products = (self | self.linked_line_ids.filtered('combo_item_id')).product_id
        if self._is_order_discount() or (qty < 0 and 'consu' not in products.mapped('type')):
            kind = 'discount'
        else:
            kind = 'returned' if qty < 0 else 'sold'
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
        if not self.product_id or self.product_id.type == 'combo':
            return 0.0                                         # تكلفة الكومبو هي تكلفة أصنافه، ولكل صنف سطر
        return self.product_id._price_compute(
            'standard_price', uom=uom, currency=self.currency_id, company=self.company_id,
            date=self._get_order_date())[self.product_id.id]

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
