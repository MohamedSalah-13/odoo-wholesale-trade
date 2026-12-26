from odoo import api, fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # الفرع يتبع المخزن الذي تخرج منه البضاعة، فلا يختلف الاثنان أبدًا.
    branch_id = fields.Many2one(related='warehouse_id.branch_id', store=True, index='btree_not_null')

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
