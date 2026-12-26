from odoo import models
from odoo.exceptions import AccessError

# أين الفرع في كل مستند له قاعدة في security/ir.access.csv. وفي غيرها هو branch_id.
BRANCH_FIELDS = {
    'sale.order.line': 'order_id.branch_id', 'account.move.line': 'move_id.branch_id',
    'wholesale.branch.transfer.line': 'transfer_id.branch_id'}


class IrAccess(models.Model):
    _inherit = 'ir.access'

    def _make_record_access_error(self, records, operation):
        """رسالة أودو لا تذكر السبب، والمستخدم يحتاج أن يعرف أنه الفرع وممن يطلب."""
        error = super()._make_record_access_error(records, operation)
        if self.env.user._is_internal() and any(
                '_branch_domain' in (access.domain or '')
                for access in self._get_failed_accesses(records, operation)):
            branches = records.sudo().mapped(BRANCH_FIELDS.get(records._name, 'branch_id'))
            others = branches - self.env.user.sudo().branch_ids
            return AccessError(
                'هذا المستند يتبع فرع: %s، وأنت لست من مستخدميه.\n'
                'لو تعمل في هذا الفرع، اطلب من مدير الإعدادات أن يضيفك إليه.' % '، '.join(others.mapped('name')))
        return error
