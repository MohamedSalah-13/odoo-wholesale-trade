from collections import defaultdict
from contextlib import contextmanager

from odoo import api, fields, models
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # الفرع يتبع المخزن الذي تخرج منه البضاعة، فلا يختلف الاثنان أبدًا.
    branch_id = fields.Many2one(related='warehouse_id.branch_id', store=True, index='btree_not_null')
    # القائمة تعرض على البائع المخازن التي يبيع منها فقط. والمنع نفسه في _check_sales_warehouse.
    warehouse_id = fields.Many2one(domain=lambda self: [
        ('company_id', 'in', self.env.companies.ids), *self.env.user._get_sales_warehouse_domain()])

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._check_sales_warehouse(orders.warehouse_id)
        return orders

    def write(self, vals):
        # الشاشة قد ترسل الحقل مع أي حفظ، فنفحص فقط لو تغيّرت قيمته.
        if 'warehouse_id' in vals and any(order.warehouse_id.id != vals['warehouse_id'] for order in self):
            self._check_sales_warehouse(self.env['stock.warehouse'].browse(vals['warehouse_id']))
        return super().write(vals)

    @api.model
    def _check_sales_warehouse(self, warehouses):
        """البائع يبيع من مخازن فرعه. لولا هذا لنقل أمره إلى مخزن بلا فرع، فلا تُفحص كمياته."""
        user = self.env.user
        domain = not self.env.su and user._get_sales_warehouse_domain()
        others = domain and warehouses.sudo() - warehouses.sudo().filtered_domain(domain)
        if others:
            allowed = self.env['stock.warehouse'].sudo().search([('company_id', 'in', self.env.companies.ids), *domain])
            raise UserError('لا يمكنك البيع من: %s.\nالمخازن التي تبيع منها: %s.' % (
                '، '.join(others.mapped('name')), '، '.join(allowed.mapped('name')) or 'لا يوجد'))

    @api.depends('user_id', 'company_id')
    def _compute_warehouse_id(self):
        """الأمر يبدأ في فرع من يكتبه. أودو يأخذ مخزن البائع المسجّل على العميل، وقد يكون من فرع آخر،
        فلا يستطيع من يكتب الأمر أن يحفظه. وقبل اختيار العميل يأخذ أول مخزن في الشركة.
        """
        super()._compute_warehouse_id()
        user = self.env.user
        branches = user.sudo().branch_ids
        if not branches or user._sees_all_branches():
            return
        for order in self:
            if order.state in ('draft', 'sent') and order.warehouse_id.branch_id not in branches:
                order.warehouse_id = user.with_company(order.company_id.id)._get_default_warehouse_id()

    def _prepare_invoice(self):
        return {**super()._prepare_invoice(), 'branch_id': self.branch_id.id}

    def _get_invoice_grouping_keys(self):
        # أودو يجمع أوامر العميل في فاتورة واحدة. أوامر فرعين تصدر في فاتورتين، فلكل فاتورة فرع واحد.
        return [*super()._get_invoice_grouping_keys(), 'branch_id']

    # --- بيع ما ليس في الفرع يحتاج المدير

    def _get_confirm_problems(self):
        problems = super()._get_confirm_problems()
        # عند تأكيد عدة أوامر معًا، ما يأخذه الأول لا يجده الثاني.
        taken = defaultdict(float)
        for order in self:
            problems[order].append(order._get_stock_problem(order.sudo()._get_goods_to_deliver(), taken))
        return problems

    @contextmanager
    def _check_changes(self):
        """من يزيد كمية أمر مؤكد يبيع بضاعة جديدة. وما وافق عليه المدير من قبل لا يُفحص مرة ثانية."""
        with super()._check_changes() as context:
            orders = self.sudo() if context else self.browse()   # فارغ: لا فحص، أو داخل فحص أكبر منه
            before = {order: order._get_goods_to_deliver() for order in orders if order.state == 'sale'}
            yield context
            for order in orders.filtered(lambda order: order.state == 'sale'):
                old = before.get(order, {})
                more = {
                    product: qty for product, qty in order._get_goods_to_deliver().items()
                    if product.uom_id.compare(qty, old.get(product, 0.0)) > 0}
                order._refuse_or_log('تعديل', [order._get_stock_problem(more)])

    def _get_goods_to_deliver(self):
        """{الصنف: الكمية التي ستخرج للعميل، بوحدة الصنف}. ما يُشترى لكل أمر وحده ليس له مخزون أصلًا."""
        self.ensure_one()
        goods = defaultdict(float)
        for line in self._get_goods_lines():
            product = line.product_id
            # الشراء عند الطلب إعداد على الصنف نفسه. أما لو اختاره البائع في السطر فيحتاج المدير.
            bought_to_order = line.is_mto and not line.route_ids
            qty = line.product_uom_qty - line.qty_delivered
            if product.is_storable and not bought_to_order and line.product_uom_qty > 0 and qty > 0:
                goods[product] += line.product_uom_id._compute_quantity(qty, product.uom_id)
        return goods

    def _get_stock_problem(self, goods, taken=None):
        """نص ما لا يكفي من goods في مخازن فرع الأمر كلها، وأين يوجد غيره. taken: ما أخذته أوامر تُؤكد معه."""
        self.ensure_one()
        # sudo: كميات المخزون يراها كل الفروع، لكن البائع قد لا يملك صلاحية المخزن. والنتيجة رسالة فقط.
        order = self.sudo()
        branch = order.branch_id
        if not branch:
            return False
        taken = defaultdict(float) if taken is None else taken
        missing = []
        for product, qty in goods.items():
            in_branch = max(
                branch._get_free_qty(product) + order._get_held_qty(product) - taken[branch, product], 0.0)
            taken[branch, product] += qty
            if product.uom_id.compare(qty, in_branch) > 0:
                missing.append((product, qty, in_branch))
        if not missing:
            return False
        others = self.env['wholesale.branch'].sudo().search([
            ('company_id', '=', order.company_id.id), ('id', '!=', branch.id)])
        return 'أصناف لا تكفي في فرع %s: %s' % (
            branch.name, '، '.join(self._describe_missing(*goods, others) for goods in missing))

    @api.model
    def _describe_missing(self, product, needed, in_branch, others):
        """مثال: زيت 1 لتر (المطلوب 10 قطعة، والموجود 4، وفي القاهرة 20)"""
        unit = product.uom_id
        parts = ['المطلوب %.12g %s' % (unit.round(needed), unit.name), 'والموجود %.12g' % unit.round(in_branch)]
        for branch in others:
            qty = unit.round(branch._get_free_qty(product))
            if qty > 0:
                parts.append('وفي %s %.12g' % (branch.name, qty))
        return '%s (%s)' % (product.display_name, '، '.join(parts))

    def _get_held_qty(self, product):
        """ما حجزه المخزن لهذا الأمر نفسه في فرعه. ليس متاحًا لغيره، لكنه موجود له."""
        moves = self.picking_ids.move_ids.filtered(
            lambda move: move.product_id == product and move.state not in ('draft', 'done', 'cancel')
            and move.location_id.warehouse_id.branch_id == self.branch_id)
        return sum(move.uom_id._compute_quantity(move.quantity, product.uom_id) for move in moves)
