from odoo import fields, models


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    # الفرع يتبع المخزن الذي تخرج منه البضاعة، فلا يختلف الاثنان أبدًا.
    branch_id = fields.Many2one(related='warehouse_id.branch_id', store=True, index='btree_not_null')

    def _prepare_invoice(self):
        return {**super()._prepare_invoice(), 'branch_id': self.branch_id.id}

    def _get_invoice_grouping_keys(self):
        # أودو يجمع أوامر العميل في فاتورة واحدة. أوامر فرعين تصدر في فاتورتين، فلكل فاتورة فرع واحد.
        return [*super()._get_invoice_grouping_keys(), 'branch_id']
