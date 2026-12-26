from odoo import fields, models


class AccountInvoiceReport(models.Model):
    _inherit = 'account.invoice.report'

    branch_id = fields.Many2one('wholesale.branch', 'الفرع', readonly=True)

    def _select_list(self, table):
        return super()._select_list(table) + [table.move_id.branch_id]
