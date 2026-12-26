from odoo import fields, models


class SaleReport(models.Model):
    _inherit = 'sale.report'

    # بيع الكاشير في نفس التقرير، وليس له فرع بعد.
    branch_id = fields.Many2one('wholesale.branch', 'الفرع', readonly=True)

    def _select_dict(self, table):
        return super()._select_dict(table) | {'branch_id': table.order_id.branch_id}
