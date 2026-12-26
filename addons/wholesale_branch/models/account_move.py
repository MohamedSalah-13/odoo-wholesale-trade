from odoo import api, fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    # copy: الإشعار الدائن ونسخة الفاتورة يأخذان فرعها، حتى لو كُتب بيد المحاسب.
    branch_id = fields.Many2one(
        'wholesale.branch', 'الفرع', compute='_compute_branch_id', store=True, readonly=False,
        copy=True, check_company=True, index='btree_not_null')

    @api.depends('line_ids.sale_line_ids.order_id.branch_id')
    def _compute_branch_id(self):
        for move in self:
            branch = move.line_ids.sale_line_ids.order_id.branch_id
            if len(branch) == 1:
                move.branch_id = branch
            # غير ذلك: فاتورة بلا أمر بيع، أو فاتورة قديمة جمعت أوامر فرعين. يبقى ما كتبه المحاسب.
